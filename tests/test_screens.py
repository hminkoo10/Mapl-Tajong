"""화면에서 누르는 일이 종과 파일을 망치지 않는지 시험 (두 번 클릭, 저장 위치, 낮은 화면, 울리는 종 끊기 등).

    python -m unittest tests.test_screens
"""
import shutil
import sqlite3
import sys
import tempfile
import threading
import traceback
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QStandardPaths, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QSystemTrayIcon

from app.core import backup, paths, youtube
from app.core import magoedu_cloud as cloud
from app.core.player import SoundPlayer
from app.data import repo
from app.data.db import init_schema
from app.ui import cloud_update
from app.ui.dialogs import SHADOW, BatchEditDialog, ScheduleDialog
from app.ui.main_window import MainWindow
from app.ui.pages import settings as settings_page
from app.ui.pages.dashboard import DashboardPage
from app.ui.pages.logs import LogsPage
from app.ui.pages.schedules import SchedulesPage
from app.ui.pages.settings import SettingsPage
from app.ui.sound_editor import SoundEditorDialog
from app.ui.theme import app_font, build_stylesheet, load_fonts, reset_font_cache
from app.ui.youtube_dialog import YoutubeDialog

ROOT = Path(__file__).resolve().parents[1]
BELL = ROOT / "app" / "assets" / "sounds" / "bell1.wav"
_app = QApplication.instance() or QApplication([])
load_fonts(ROOT / "app/assets/fonts")
_app.setFont(app_font())
reset_font_cache()


def double_click(w):
    """실제로 두 번 클릭할 때처럼: 누름·뗌·두 번째 누름(DblClick)·뗌"""
    left, pos = Qt.MouseButton.LeftButton, QPointF(w.rect().center())
    QTest.mouseClick(w, left)
    QApplication.sendEvent(w, QMouseEvent(QEvent.Type.MouseButtonDblClick, pos, w.mapToGlobal(pos), left, left,
                                          Qt.KeyboardModifier.NoModifier))
    QTest.mouseRelease(w, left)


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tajong_screen_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patch = mock.patch.multiple(paths, _sync_dir=self.tmp / "sync", _local_dir=self.tmp / "local")
        patch.start()
        self.addCleanup(patch.stop)
        self.errors = []
        old_hook = sys.excepthook
        sys.excepthook = lambda *args: self.errors.append("".join(traceback.format_exception(*args)))
        self.addCleanup(lambda: (setattr(sys, "excepthook", old_hook), self.assertEqual(self.errors, [])))

        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        init_schema(self.conn, (ROOT / "app/data/schema.sql").read_text(encoding="utf-8"))
        shutil.copy2(BELL, paths.sounds_dir() / "bell1.wav")
        self.conn.execute("INSERT INTO sounds(id, name, file_name) VALUES(1, '종', 'bell1.wav')")
        self.set_id = repo.active_set_id(self.conn)
        for sid, name, t in ((1, "1교시", "23:57"), (2, "쉬는 시간", "23:58"), (3, "2교시", "23:59")):
            self.conn.execute("""INSERT INTO schedules(id, set_id, name, weekday_mask, time_hhmm, sound_id, enabled)
                                 VALUES(?, ?, ?, 127, ?, 1, 1)""", (sid, self.set_id, name, t))
        self.conn.commit()
        with mock.patch.object(QSystemTrayIcon, "show"):
            self.window = MainWindow(self.conn, _app)
        self.addCleanup(self.close_window)
        self.player = self.window.player
        self.player.play = mock.Mock()
        self.toasts = []
        self.window.ctx.toast = lambda text, kind="info", *a: self.toasts.append((text, kind))

    def close_window(self):
        self.window.timer.stop()
        self.window.scheduler.stop()
        self.window._really_quit = True
        self.window.close()
        self.window.deleteLater()
        QTest.qWait(30)

    def page(self, kind):
        return next(p for p in self.window.pages if isinstance(p, kind))

    def count(self, action):
        return self.conn.execute("SELECT COUNT(*) FROM overrides WHERE action=?", (action,)).fetchone()[0]

    def show_window(self, w, h):
        self.window.setStyleSheet(build_stylesheet(paths.ui_cache_dir()))
        self.window.resize(w, h)
        self.window.show()
        QTest.qWait(60)

    def show_dialog(self, dlg, height):
        """작업 표시줄을 뺀 높이가 height 인 화면에서 띄운다."""
        screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 1280, height))
        with mock.patch("app.ui.dialogs.QGuiApplication", SimpleNamespace(screenAt=lambda _p: screen)):
            dlg.show()
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(dlg.close)
        QTest.qWait(300)
        return dlg

    # ---------------- 홈 ----------------
    def test_double_click_handles_only_one_bell(self):
        self.show_window(1240, 800)
        double_click(self.window.dashboard.t_ring)
        self.assertEqual(self.count("FIRED_ONCE"), 1)
        self.assertEqual(self.player.play.call_count, 1)
        double_click(self.window.dashboard.t_skip)
        self.assertEqual(self.count("SKIP_ONCE"), 1)
        double_click(self.window.dashboard.t_pause)
        self.assertTrue(self.window.scheduler.paused)
        QTest.mouseClick(self.window.dashboard.t_skip, Qt.MouseButton.LeftButton)   # 따로 누르면 그대로 된다
        self.assertEqual(self.count("SKIP_ONCE"), 2)

    def test_deleted_home_does_not_scroll_later(self):
        page = DashboardPage(self.window.ctx)
        page.deleteLater()
        QTest.qWait(120)
        self.assertEqual(self.errors, [])

    # ---------------- 저장 위치 ----------------
    def test_save_dialogs_open_in_documents(self):
        docs = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation))
        self.assertTrue(docs.is_absolute())
        s, logs = self.page(SettingsPage), self.page(LogsPage)
        for module, button, name in (("settings", s.on_backup, "마고타종_백업_"), ("settings", s.on_sched_csv, "시간표_"),
                                     ("logs", logs.on_export, "타종기록_")):
            with self.subTest(name=name), mock.patch(f"app.ui.pages.{module}.QFileDialog.getSaveFileName",
                                                     return_value=("", "")) as dlg:
                button()
                start = Path(dlg.call_args.args[2])
                self.assertEqual(start.parent, docs)
                self.assertTrue(start.name.startswith(name))
        with mock.patch("app.ui.pages.settings.QFileDialog.getOpenFileName", return_value=("", "")) as dlg:
            s.on_restore()
        self.assertEqual(Path(dlg.call_args.args[2]), docs)

    def make_install_folder(self):
        root, docs = self.tmp / "apps" / "tajong", self.tmp / "문서"
        for name, data in (("2.2.14/마고타종_백업_20261201_0905.zip", b"backup"), ("2.2.15/시간표_20261202.csv", b"new"),
                           ("2.2.15/타종기록_20261202.csv", b"log"), ("2.2.15/내 자료.zip", b"mine"),
                           ("2.2.15/마고타종.exe", b"exe")):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(data)
        docs.mkdir()
        (docs / "시간표_20261202.csv").write_bytes(b"old")
        return root, docs

    def check_rescued(self, root, docs):
        self.assertEqual({p.name: p.read_bytes() for p in docs.iterdir()},
                         {"마고타종_백업_20261201_0905.zip": b"backup", "시간표_20261202.csv": b"old",
                          "시간표_20261202 (2).csv": b"new", "타종기록_20261202.csv": b"log"})
        self.assertEqual(sorted(p.name for p in root.glob("*/*")), ["내 자료.zip", "마고타종.exe"])

    def test_files_saved_in_install_folder_move_to_documents(self):
        root, docs = self.make_install_folder()
        self.assertEqual(settings_page.rescue_saved_files(root, docs), 3)
        self.check_rescued(root, docs)
        self.assertEqual(settings_page.rescue_saved_files(root, docs), 0)
        self.assertEqual(settings_page.rescue_saved_files(self.tmp / "없는 폴더", docs), 0)

    def test_failed_move_keeps_the_file(self):
        root, docs = self.make_install_folder()
        with mock.patch.object(settings_page.sound_files, "copy_atomic", side_effect=OSError("disk full")):
            self.assertEqual(settings_page.rescue_saved_files(root, docs), 0)
        self.assertTrue((root / "2.2.14/마고타종_백업_20261201_0905.zip").exists())

    def test_install_folder_is_checked_when_started_from_cloud(self):
        root, docs = self.make_install_folder()
        self.window.ctx.session = SimpleNamespace(server="", user=None, dev=False)
        with mock.patch.object(settings_page, "installed_version_file", return_value=root / "installed.json"), \
                mock.patch.object(settings_page, "_doc_path", return_value=docs):
            page = SettingsPage(self.window.ctx)
        self.addCleanup(page.deleteLater)
        for _ in range(100):
            if self.toasts:
                break
            QTest.qWait(20)
        self.assertEqual(self.toasts, [("설치 폴더에 있던 백업·엑셀 파일 3개를 문서 폴더로 옮겼어요", "info")])
        self.check_rescued(root, docs)

    def test_backup_stores_sounds_without_compressing(self):
        out = self.tmp / "백업.zip"
        backup.export_backup(self.conn, out)
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.getinfo("sounds/bell1.wav").compress_type, zipfile.ZIP_STORED)
            self.assertEqual(z.read("sounds/bell1.wav"), BELL.read_bytes())

    # ---------------- 낮은 화면 (FHD 150% 는 쓸 수 있는 높이가 약 672) ----------------
    def left_cards(self):
        d = self.window.dashboard
        return [d.next_card, d.t_ring, d.t_pause, d.manual]

    def test_home_does_not_overlap_in_low_window(self):
        self.assertLessEqual(self.window.minimumHeight(), 632)
        self.show_window(1060, 632)
        d = self.window.dashboard
        self.assertEqual(self.window.height(), 632)
        for w in self.left_cards():
            self.assertGreaterEqual(w.height(), w.minimumSizeHint().height())
        for a, b in zip(self.left_cards(), self.left_cards()[1:]):
            self.assertLess(a.geometry().bottom(), b.geometry().top())
        self.assertGreater(d.left.verticalScrollBar().maximum(), 0)            # 아래쪽은 스크롤해서 보인다
        self.assertLessEqual(d.left.widget().width(), d.left.viewport().width())   # 옆으로는 잘리지 않는다
        exit_btn = self.window.nav.footer.itemAt(2).widget()
        self.assertLessEqual(exit_btn.mapTo(self.window, QPoint(0, exit_btn.height())).y(), 632)

    def test_home_does_not_scroll_in_normal_window(self):
        self.show_window(1240, 800)
        left = self.window.dashboard.left
        self.assertEqual(left.verticalScrollBar().maximum(), 0)
        self.assertEqual(left.widget().size(), left.size())

    def test_long_sound_name_is_not_cut_on_the_side(self):
        self.show_window(1060, 700)
        left = self.window.dashboard.left
        self.window.dashboard.next_when.setText("오늘 오후 11:59  ·  " + "아주 긴 종소리 이름 " * 3)
        QTest.qWait(60)
        self.assertLessEqual(left.widget().width(), left.viewport().width())
        for w in self.left_cards():
            self.assertLessEqual(w.geometry().right(), left.viewport().width())

    def test_dialogs_fit_in_low_screen(self):
        ctx = self.window.ctx
        sounds, sets = repo.list_sounds(self.conn), repo.list_schedule_sets(self.conn)
        rows = repo.list_schedules(self.conn, self.set_id)
        self.show_window(1240, 632)
        for name, make in (
                ("한꺼번에", lambda: BatchEditDialog(ctx, rows, sounds, sets, self.set_id, self.window)),
                ("찾기", lambda: YoutubeDialog(ctx, self.window)),
                ("일정", lambda: ScheduleDialog(ctx, sounds, None, self.window)),
                ("다듬기", lambda: SoundEditorDialog(ctx, paths.sounds_dir() / "bell1.wav", "종", "existing",
                                                   sounds[0], self.window))):
            with self.subTest(name=name):
                dlg = self.show_dialog(make(), 672)
                print(f"[높이] {name}: {dlg.height()} (가장 작게 {dlg.minimumSizeHint().height()})")
                self.assertGreaterEqual(dlg.y() + SHADOW, 0)
                self.assertLessEqual(dlg.btn_ok.mapTo(dlg, QPoint(0, dlg.btn_ok.height())).y() + dlg.y(), 672)
                dlg.close()

    def test_dialogs_keep_their_size_in_big_screen(self):
        sounds, sets = repo.list_sounds(self.conn), repo.list_schedule_sets(self.conn)
        rows = repo.list_schedules(self.conn, self.set_id)
        self.show_window(1240, 800)
        for want, dlg in ((760, BatchEditDialog(self.window.ctx, rows, sounds, sets, self.set_id, self.window)),
                          (811, YoutubeDialog(self.window.ctx, self.window))):
            self.assertEqual(self.show_dialog(dlg, 1032).height(), want)
            dlg.close()

    # ---------------- 시간표 ----------------
    def save_schedule(self, value, edit_id=None):
        self.toasts.clear()
        page = self.page(SchedulesPage)
        with mock.patch("app.ui.pages.schedules.ScheduleDialog") as dlg:
            dlg.return_value.exec.return_value = QDialog.DialogCode.Accepted
            dlg.return_value.get_value.return_value = value
            if edit_id is None:
                page.on_add()
            else:
                page.table.select_ids([edit_id])
                page.on_edit()
        self.assertEqual(len(self.toasts), 1)
        return self.toasts[0]

    def test_same_time_is_told_when_saving(self):
        self.conn.execute("UPDATE schedules SET weekday_mask=31 WHERE id=1")   # 1교시 23:57 평일
        self.conn.commit()
        self.assertEqual(self.save_schedule(("중등 시작", 1, "23:57", 1, None, 1)),
                         ("중등 시작 일정을 추가했어요. 같은 시각에 ‘1교시’ 종이 있어 하나만 울려요", "warning"))
        self.assertEqual(self.save_schedule(("2교시", 127, "23:58", 1, None, 1), 3),
                         ("저장했어요. 같은 시각에 ‘쉬는 시간’ 종이 있어 하나만 울려요", "warning"))
        for value in (("주말", 96, "23:57", 1, None, 1),       # 요일이 다름
                      ("꺼 둔 것", 31, "23:57", 1, None, 0),    # 꺼 둔 일정
                      ("다른 시각", 31, "23:50", 1, None, 1)):
            with self.subTest(value=value):
                self.assertEqual(self.save_schedule(value), (f"{value[0]} 일정을 추가했어요", "success"))
        self.assertEqual(self.save_schedule(("토요일 종", 32, "23:57", 1, None, 1), 1),
                         ("저장했어요. 같은 시각에 ‘주말’ 종이 있어 하나만 울려요", "warning"))

    # ---------------- 울리는 종은 끊지 않기 ----------------
    def test_release_stops_only_the_same_file(self):
        a, b = str(self.tmp / "a.wav"), str(self.tmp / "b.wav")
        for current, busy, path, stops in ((a, True, b, False), (a, True, a, True), (a, False, b, True),
                                           (a, True, None, True)):
            with self.subTest(current=current, busy=busy, path=path):
                player = SoundPlayer()
                player.current_path = current
                player.is_playing = lambda busy=busy: busy
                player.stop = mock.Mock()
                player.release(path)
                self.assertEqual(player.stop.called, stops)

    def editor(self):
        with mock.patch("app.ui.sound_editor.run_async"):
            dlg = SoundEditorDialog(self.window.ctx, paths.sounds_dir() / "bell1.wav", "종", "new", None, self.window)
        self.addCleanup(dlg.deleteLater)
        self.player.stop = mock.Mock()
        return dlg

    def test_closing_editor_keeps_ringing_bell(self):
        dlg = self.editor()
        dlg._preview_path = str(self.tmp / "preview_1.wav")
        self.player.current_path = str(paths.sounds_dir() / "bell1.wav")   # 그 사이 울리기 시작한 종
        dlg.reject()
        self.player.stop.assert_not_called()

    def test_closing_editor_stops_its_preview(self):
        dlg = self.editor()
        dlg._preview_path = self.player.current_path = str(self.tmp / "preview_1.wav")
        dlg.reject()
        self.player.stop.assert_called_once_with()

    def test_preview_prepared_after_closing_is_not_played(self):
        dlg = self.editor()
        dlg._loading = False
        with mock.patch("app.ui.sound_editor.run_async") as run:
            dlg._render_and_play(mock.Mock(), 0)
        dlg.reject()
        run.call_args.kwargs["on_done"](str(self.tmp / "preview_1.wav"))
        self.player.play.assert_not_called()

    # ---------------- 인터넷에서 찾기 ----------------
    def test_download_cancelled_while_converting_is_thrown_away(self):
        dlg = YoutubeDialog(self.window.ctx, self.window)
        self.addCleanup(dlg.deleteLater)
        cancel = threading.Event()
        cancel.set()
        for edit in (True, False):
            with self.subTest(edit=edit):
                got = self.tmp / "abc.mp3"
                got.write_bytes(b"mp3")
                dlg._dl, dlg._dl_edit = SimpleNamespace(cancel_event=cancel), edit
                with mock.patch("app.ui.youtube_dialog.SoundEditorDialog") as ed, \
                        mock.patch("app.ui.youtube_dialog.sound_files.add_sound_from_file") as add:
                    dlg._dl_done(str(got), "제목")
                ed.assert_not_called()
                add.assert_not_called()
                self.assertFalse(got.exists())
                self.assertIsNone(dlg._dl)
                self.assertEqual(dlg.state_label.text(), "받기를 취소했어요")

    def test_youtube_reason_is_shown_as_it_is(self):
        dlg = YoutubeDialog(self.window.ctx, self.window)
        self.addCleanup(dlg.deleteLater)
        age = "연령 제한이 있는 영상이라 받을 수 없어요."
        dlg._dl_edit = True
        for fail in (lambda m: dlg._search_failed(dlg._search_seq, m), dlg._dl_failed,
                     lambda m: dlg._preview_failed(dlg._pv_seq, mock.Mock(), m)):
            fail(age)
            self.assertEqual(dlg.state_label.text(), age)
            self.assertTrue(dlg.btn_login.isHidden())
        blocked = f"{youtube.BLOCKED_MSG} {youtube.BLOCKED_HINT}"
        dlg._dl_failed(blocked)
        self.assertEqual(dlg.state_label.text(), blocked)
        self.assertFalse(dlg.btn_login.isHidden())
        card = mock.Mock()
        dlg._pv_card = card
        self.player.play.side_effect = RuntimeError("장치 없음")
        dlg._preview_ready(dlg._pv_seq, card, "a.wav")
        self.assertTrue(dlg.state_label.text().startswith("스피커 연결을 확인한 뒤 다시 들어 보세요."))

    def test_certificate_error_is_tried_once_more_with_windows_certificates(self):
        seen = []

        class FakeYdl:
            error = "SSLError(SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed'))"

            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download):
                seen.append(self.opts.get("compat_opts"))
                if not self.opts.get("compat_opts"):
                    raise RuntimeError(self.error)
                return {"entries": [{"id": "abc", "title": "종"}]}

        with mock.patch.object(youtube, "_yt_dlp", return_value=SimpleNamespace(YoutubeDL=FakeYdl)):
            self.assertEqual([r["title"] for r in youtube.search("학교 종")], ["종"])
            self.assertEqual(seen, [None, {"no-certifi"}])
            seen.clear()
            FakeYdl.error = "getaddrinfo failed"
            with self.assertRaises(youtube.YoutubeError):
                youtube.search("학교 종")
            self.assertEqual(seen, [None])      # 다른 오류는 다시 하지 않는다

    # ---------------- 지금 다시 켜기 ----------------
    def test_restart_button_works_while_window_is_in_use(self):
        restart = mock.Mock()
        ctx = SimpleNamespace(player=SimpleNamespace(is_playing=lambda: False), window=None, sync=None,
                              scheduler=SimpleNamespace(next_event=None), toast=mock.Mock())
        with mock.patch.object(cloud, "installed_version_file", return_value=self.tmp / "apps" / "installed.json"), \
                mock.patch.object(cloud, "newer_version_installed", return_value="999.0.0"), \
                mock.patch.object(cloud_update, "idle_seconds", return_value=0.0), \
                mock.patch.object(QApplication, "activeWindow", return_value=self.window):
            watch = cloud_update.RestartWatch(ctx, restart)
            self.addCleanup(watch._timer.stop)
            restart.side_effect = lambda: self.assertTrue(watch.is_safe_now())   # 끝내기 전에 한 번 더 볼 때도
            watch._do_restart()                  # 저절로 다시 켤 때는 창을 쓰는 중이면 미룬다
            restart.assert_not_called()
            watch.restart_now()                  # 사람이 누르면 바로
            restart.assert_called_once_with()
            self.assertFalse(watch.is_safe_now())


if __name__ == "__main__":
    unittest.main()
