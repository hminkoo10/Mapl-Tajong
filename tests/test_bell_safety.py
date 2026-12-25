"""종이 조용히 안 울리는 일을 막는 시험.

기록을 못 적음, 잠들었다 깸, 시계를 뒤로 맞춤, 종소리 파일이 없음, 울리기 요청이 늦게 닿음, 시간표 파일이 깨짐.
"""
import json
import shutil
import sqlite3
import sys
import traceback
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from tests import test_cloud_sync as fixtures
from app import main as entry
from app.core import backup, cloud_sync, paths, scheduler
from app.core.scheduler import NO_SOUND_FILE, NextEvent
from app.data import repo
from app.ui import main_window
from app.ui.context import AppContext
from app.ui.main_window import MainWindow

_app = QApplication.instance() or QApplication([])
TODAY = "2026-11-03"


class BellBase(fixtures.Base):
    """2026-11-03(화) 의 시간표: 7 = 1교시 09:00, 9 = 2교시 09:50, 11 = 3교시 10:00"""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(scheduler, "datetime", wraps=datetime)
        self.clock = patcher.start()
        self.addCleanup(patcher.stop)
        self.at("08:59:58")
        self.conn = fixtures.new_db()
        self.addCleanup(self.conn.close)
        fixtures.fill_sample(self.conn)
        self.conn.execute("UPDATE schedules SET time_hhmm='09:00' WHERE id=7")
        self.conn.execute("UPDATE schedules SET time_hhmm='09:50' WHERE id=9")
        repo.insert_schedule(self.conn, 3, "3교시", 127, "10:00", 5, None, 1)
        self.conn.execute("UPDATE schedules SET id=11 WHERE name='3교시'")
        self.conn.commit()
        for name in ("bell1.wav", "rest.wav"):
            shutil.copyfile(paths.asset_path("sounds", "bell2.wav"), paths.sounds_dir() / name)
        self.player = fixtures.FakePlayer()
        self.player.idle_tick = lambda next_bell_in=None: None
        self.sch = scheduler.Scheduler(self.conn, self.player)
        self.events = []
        self.sch.on_event = lambda kind, ev: self.events.append((kind, ev.schedule_id))
        self.sch.start()

    def at(self, hms, day=3):
        self.clock.now.return_value = datetime(2026, 11, day, *map(int, hms.split(":")))

    def tick(self, hms, day=3):
        self.at(hms, day)
        self.sch.tick()

    def logs(self):
        return [(r["schedule_id"], r["result"], r["detail"])
                for r in self.conn.execute("SELECT * FROM logs ORDER BY id")]


class KeepRingingTests(BellBase):
    def test_bells_keep_ringing_when_nothing_can_be_written(self):
        self.conn.execute("PRAGMA query_only = 1")   # 디스크가 꽉 찬 것처럼 쓰기가 모두 실패
        self.tick("09:00:00")
        self.assertEqual(len(self.player.played), 1)
        for s in range(1, 8):
            self.tick(f"09:00:0{s}")
        self.assertEqual(len(self.player.played), 1)   # 되풀이해서 울리지 않음
        self.assertEqual(self.events, [])              # 울렸으니 '못 울림'이 아님
        self.assertEqual(self.sch.next_event.schedule_id, 9)
        self.conn.execute("PRAGMA query_only = 0")
        self.tick("09:50:00")
        self.assertEqual(len(self.player.played), 2)
        self.assertEqual(self.logs(), [(9, "PLAYED", "")])

    def test_timer_is_restarted_even_if_a_tick_fails(self):
        window = SimpleNamespace(on_tick=mock.Mock(side_effect=sqlite3.OperationalError("disk I/O error")),
                                 timer=mock.Mock())
        with self.assertRaises(sqlite3.OperationalError):
            MainWindow._on_timer(window)
        window.timer.start.assert_called_once()

    def test_clock_set_back_finds_todays_bells_again(self):
        self.at("21:00:00")
        self.sch.recompute_next()
        self.tick("21:00:01")
        self.assertEqual(self.sch.next_event.run_at, datetime(2026, 11, 4, 9, 0))
        self.tick("08:59:30")
        self.assertEqual(self.sch.next_event.run_at, datetime(2026, 11, 3, 9, 0))
        self.tick("09:00:00")
        self.assertEqual(len(self.player.played), 1)
        self.tick("08:59:55")                          # 조금 뒤로 가도 이미 울린 종은 다시 울리지 않음
        self.tick("09:00:00")
        self.assertEqual(len(self.player.played), 1)

    def test_data_change_at_bell_time_does_not_drop_the_bell(self):
        ctx = AppContext(self.conn, self.player, self.sch)
        self.at("09:00:01")                            # 화면이 잠깐 멈춰 tick 보다 먼저 불림
        ctx.changed("all")
        self.assertEqual(len(self.player.played), 1)
        self.at("09:50:01")
        ctx.remote_changed("all")
        self.assertEqual(len(self.player.played), 2)
        self.assertEqual(self.sch.next_event.schedule_id, 11)

    def test_bells_passed_while_paused_are_not_missed_after_resuming(self):
        ctx = AppContext(self.conn, self.player, self.sch)
        self.sch.pause()
        ctx.changed("state")
        self.tick("09:00:00")
        self.tick("10:30:00")
        self.sch.resume()
        ctx.changed("state")
        self.assertEqual((self.logs(), self.sch.missed, self.player.played), ([], [], []))
        self.assertEqual(self.sch.next_event.run_at, datetime(2026, 11, 4, 9, 0))

    def test_data_change_exactly_one_minute_after_last_tick(self):
        ctx = AppContext(self.conn, self.player, self.sch)
        self.tick("08:59:02")
        self.at("09:00:02")
        ctx.changed("all")
        self.assertEqual(len(self.player.played), 1)


class MissedTests(BellBase):
    def test_every_bell_missed_while_asleep_is_logged_once(self):
        repo.add_override(self.conn, TODAY, 9, "SKIP_ONCE", "admin")
        self.tick("10:30:00")
        self.assertEqual(self.logs(), [(7, "MISSED", "late=5400s"), (11, "MISSED", "late=1800s")])
        self.assertEqual([ev.schedule_id for ev in self.sch.missed], [7, 11])
        self.assertEqual(self.events, [("missed", 7)])
        self.assertEqual(self.player.played, [])
        self.tick("10:30:01")
        self.assertEqual(len(self.logs()), 2)

    def test_bell_due_right_after_waking_still_rings(self):
        self.tick("10:00:02")
        self.assertEqual([r[:2] for r in self.logs()], [(7, "MISSED"), (9, "MISSED"), (11, "PLAYED")])
        self.assertEqual(len(self.player.played), 1)
        self.tick("10:00:03")
        self.assertEqual(len(self.player.played), 1)
        self.assertEqual(self.sch.next_event.run_at, datetime(2026, 11, 4, 9, 0))


class TodayResultTests(BellBase):
    def results(self, mine, others):
        for hms, result in mine:
            repo.insert_log(self.conn, f"{TODAY} {hms}", 7, "1교시", "bell1", result, "")
        self.sch.remote_logs = lambda _d: [{"occurred_at": f"{TODAY} {hms}", "schedule_id": 7, "schedule_name": "1교시",
                                            "result": result, "device_name": "교실 PC"} for hms, result in others]
        return self.sch.today_results(TODAY)[7]

    def test_missed_after_waking_does_not_hide_the_other_devices_ring(self):
        self.assertEqual(self.results([("18:00:00", "MISSED")], [("13:00:00", "PLAYED")]), ("PLAYED", "교실 PC"))

    def test_yesterdays_missed_bell_does_not_hide_todays_ring(self):
        self.assertEqual(self.results([("09:00:00", "MISSED"), ("19:00:00", "MISSED")], [("18:30:00", "PLAYED")]),
                         ("PLAYED", "교실 PC"))

    def test_missed_everywhere_stays_missed(self):
        self.assertEqual(self.results([("18:00:00", "MISSED")], []), ("MISSED", None))


class DefaultSoundTests(BellBase):
    def test_missing_or_empty_file_rings_default_bell(self):
        (paths.sounds_dir() / "rest.wav").unlink()
        self.at("09:49:59")
        self.sch.recompute_next()
        self.tick("09:50:00")
        self.assertEqual(self.player.played, [("bell1.wav", 1.5, "쉬는 종")])
        (paths.sounds_dir() / "bell1.wav").write_bytes(b"")
        self.tick("10:00:00")
        self.assertEqual(self.logs(), [(9, "PLAYED", NO_SOUND_FILE), (11, "PLAYED", NO_SOUND_FILE)])
        self.assertEqual(self.events, [("default_sound", 9), ("default_sound", 11)])

    def test_requested_bell_keeps_who_asked(self):
        (paths.sounds_dir() / "bell1.wav").unlink()
        ev = NextEvent(7, "1교시", datetime(2026, 11, 3, 9, 0), "bell1", "bell1.wav", 1.0)
        self.assertTrue(self.sch.ring_event(ev, "forced · 교무실 폰"))
        self.assertEqual(self.logs(), [(7, "PLAYED", f"forced · 교무실 폰 · {NO_SOUND_FILE}")])

    def test_sound_picked_by_hand_is_not_replaced(self):
        (paths.sounds_dir() / "rest.wav").unlink()
        self.sch.ring_sound(repo.get_sound(self.conn, 8))
        self.assertEqual(self.player.played[0][0], "rest.wav")
        self.assertEqual(self.events, [])


class LateRequestTests(BellBase):
    """08:59:58 에 누른 '1교시 지금 울리기'가 09:00:02 에 닿음"""

    def receive(self):
        def utc(hms):
            return datetime(2026, 11, 3, *map(int, hms.split(":"))).astimezone(timezone.utc)
        self.at("09:00:02")
        sync = cloud_sync.CloudSync(self.conn, self.data, "devB", "강의실 PC", self.sch)
        sync._requests = [{"id": "r1", "schedule_id": 7, "sound_id": None, "at": cloud_sync.utc_iso(utc("08:59:58")),
                           "ring_at": cloud_sync.utc_iso_ms(utc("09:00:01")), "by": "devA", "by_name": "원장님 PC"}]
        with mock.patch.object(cloud_sync, "utc_now", return_value=utc("09:00:02")):
            sync.handle_requests()

    def test_bell_already_rung_is_not_rung_again_nor_tomorrow_skipped(self):
        self.tick("09:00:00")
        self.receive()
        self.assertEqual(len(self.player.played), 1)
        self.assertEqual(fixtures.overrides(self.conn), [(TODAY, 7, "FIRED_ONCE")])
        self.tick("23:00:00")
        self.tick("09:00:00", day=4)
        self.assertEqual(self.logs()[-1][:2], (7, "PLAYED"))

    def test_bell_not_rung_yet_rings_once_and_marks_today(self):
        self.receive()
        self.assertEqual(len(self.player.played), 1)
        self.assertEqual(fixtures.overrides(self.conn), [(TODAY, 7, "FIRED_ONCE")])
        self.tick("09:00:03")
        self.assertEqual(len(self.player.played), 1)

    def test_same_bell_asked_twice_leaves_tomorrows_bell(self):
        for hms in ("08:55:00", "08:56:00"):           # 되돌린 뒤 다시 누름, 두 사람이 따로 누름
            self.at(hms)
            ev = self.sch.mark_schedule_fired(7, datetime(2026, 11, 3, *map(int, hms.split(":"))))
            self.assertEqual(ev.run_at, datetime(2026, 11, 3, 9, 0))
            self.assertTrue(self.sch.ring_event(ev, "forced · 원장님 폰"))
            self.assertEqual(fixtures.overrides(self.conn), [(TODAY, 7, "FIRED_ONCE")])
        self.tick("09:00:00")
        self.assertEqual(len(self.player.played), 2)   # 제시각에는 또 울리지 않음
        self.tick("23:00:00")
        self.tick("09:00:00", day=4)
        self.assertEqual(self.logs()[-1], (7, "PLAYED", ""))

    def test_bell_that_failed_early_rings_at_its_time(self):
        play = self.player.play
        self.player.play = mock.Mock(side_effect=RuntimeError("스피커 없음"))
        ev = self.sch.ring_next_now(ring=False)        # 홈의 '다음 종 지금 울리기'처럼
        self.assertFalse(self.sch.ring_event(ev))
        self.assertEqual(fixtures.overrides(self.conn), [])
        self.assertEqual(self.sch.next_event.run_at, datetime(2026, 11, 3, 9, 0))
        self.player.play = play
        for hms in ("09:00:00", "09:00:01"):
            self.tick(hms)
        self.assertEqual(self.logs(), [(7, "FAILED", "forced · 스피커 없음"), (7, "PLAYED", "")])

    def test_failed_request_does_not_say_it_rang(self):
        notices = []
        sync = cloud_sync.CloudSync(self.conn, self.data, "devB", "강의실 PC", self.sch)
        sync.notice.connect(lambda text, kind: notices.append(text))
        self.player.play = mock.Mock(side_effect=RuntimeError("스피커 없음"))
        sync._ring_schedule(self.sch.next_event, "원장님 PC")
        self.assertEqual(notices, [])
        self.assertEqual(self.events, [("failed", 7)])


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.nine = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)

    def event(self, sid=7, name="1교시", minutes=0):
        return NextEvent(sid, name, self.nine + timedelta(minutes=minutes), "bell1", "bell1.wav", 1.0)

    def window(self, active=False, missed=(), remote=()):
        w = SimpleNamespace(isActiveWindow=lambda: active, tray=mock.Mock(), ctx=mock.Mock(),
                            _told_no_file=set(), scheduler=SimpleNamespace(missed=list(missed)),
                            sync=SimpleNamespace(remote_rows=lambda: list(remote), remote_logs_on=lambda d: [
                                r for r in remote if r["occurred_at"].startswith(d)]))
        w._alert = lambda text: MainWindow._alert(w, text)
        w._alert_missed = lambda missed: MainWindow._alert_missed(w, missed)
        return w

    def tray_texts(self, w):
        return [c.args[1] for c in w.tray.showMessage.call_args_list]

    def test_failure_goes_to_toast_or_tray(self):
        text = "오전 9:00 1교시 종을 울리지 못했어요. 스피커 연결과 종소리 파일을 확인하세요."
        for active in (True, False):
            with self.subTest(active=active):
                w = self.window(active)
                MainWindow._on_bell_event(w, "failed", self.event())
                self.assertEqual([c.args[0] for c in w.ctx.toast.call_args_list], [text] if active else [])
                self.assertEqual(self.tray_texts(w), [] if active else [text])

    def test_sound_rung_by_hand_is_left_to_the_caller(self):
        w = self.window()
        MainWindow._on_bell_event(w, "failed", self.event(sid=None, name=""))
        w.tray.showMessage.assert_not_called()

    def test_default_sound_is_told_once_a_day_per_file(self):
        w = self.window()
        for _ in range(3):
            MainWindow._on_bell_event(w, "default_sound", self.event())
        self.assertEqual(self.tray_texts(w), ["종소리 파일이 없어서 기본 종으로 울렸어요. 종소리 화면을 확인하세요."])

    def test_missed_text(self):
        one = [self.event()]
        three = [self.event(), self.event(9, "2교시", 50), self.event(11, "3교시", 60)]
        old = self.event()
        old.run_at = datetime(2026, 1, 5, 9, 0)
        head = "이 컴퓨터가 잠들었거나 잠깐 멈춰서 "
        for missed, text in ((one, "오전 9:00 1교시 종을 놓쳤어요."),
                             (three, "종 3개를 놓쳤어요. (오전 9:00 1교시부터)"),
                             ([old] + three[1:], "1월 5일 오전 9:00 1교시부터 종을 놓쳤어요.")):
            with self.subTest(text=text):
                w = self.window(missed=missed)
                MainWindow._on_bell_event(w, "missed", missed[0])
                self.assertEqual(self.tray_texts(w), [head + text])

    def test_bells_rung_by_another_device_are_not_told(self):
        for days in (0, 1):                            # 오늘 종도, 어제 저녁에 덮고 오늘 연 때도
            with self.subTest(days=days):
                missed = [self.event(minutes=-1440 * days), self.event(9, "2교시", 50)]
                rang = [{"schedule_id": ev.schedule_id, "result": result, "occurred_at": f"{ev.run_at:%Y-%m-%d %H:%M:%S}"}
                        for ev, result in zip(missed, ("PLAYED", "FAILED"))]
                w = self.window(remote=rang)
                MainWindow._alert_missed(w, missed)
                self.assertEqual(self.tray_texts(w), ["이 컴퓨터가 잠들었거나 잠깐 멈춰서 오전 9:50 2교시 종을 놓쳤어요."])
                w = self.window(remote=rang)
                MainWindow._alert_missed(w, missed[:1])
                w.tray.showMessage.assert_not_called()

    def test_other_devices_logs_are_waited_for_after_waking(self):
        missed = [self.event()]
        remote = [{"schedule_id": 9, "result": "PLAYED", "occurred_at": "2026-01-05 09:50:00"}]
        w = self.window(missed=missed, remote=remote)
        with mock.patch.object(main_window, "QTimer") as timer:
            MainWindow._on_bell_event(w, "missed", missed[0])
        w.tray.showMessage.assert_not_called()
        ms, tell = timer.singleShot.call_args.args
        self.assertEqual(ms, 120000)
        w.scheduler.missed = []
        tell()                                         # 그사이 온 기록이 없으면 알린다
        self.assertEqual(self.tray_texts(w), ["이 컴퓨터가 잠들었거나 잠깐 멈춰서 오전 9:00 1교시 종을 놓쳤어요."])
        remote.append({"schedule_id": 7, "result": "PLAYED", "occurred_at": f"{self.nine:%Y-%m-%d %H:%M:%S}"})
        w = self.window(missed=missed, remote=remote)
        MainWindow._alert_missed(w, missed)            # 그사이 다른 기기의 '울림'이 왔으면 알리지 않는다
        w.tray.showMessage.assert_not_called()

    def test_keep_awake_only_when_it_changes(self):
        w = SimpleNamespace(_awake=False)
        with mock.patch.object(main_window, "sys", SimpleNamespace(platform="win32")), \
             mock.patch("ctypes.windll", create=True) as windll:
            for on in (False, True, True, False, False):
                MainWindow._keep_awake(w, on)
        self.assertEqual(windll.kernel32.SetThreadExecutionState.mock_calls,
                         [mock.call(0x80000001), mock.call(0x80000000)])


class RealWindowTests(BellBase):
    def setUp(self):
        super().setUp()
        self.errors = []
        hook = sys.excepthook
        sys.excepthook = lambda *args: self.errors.append("".join(traceback.format_exception(*args)))
        self.addCleanup(setattr, sys, "excepthook", hook)
        with mock.patch.object(main_window, "SoundPlayer", return_value=self.player):
            self.win = MainWindow(self.conn, _app)
        self.addCleanup(self.close_window)
        self.win.timer.stop()
        self.win.tray.hide()
        self.win.tray = mock.Mock()
        self.win._keep_awake = mock.Mock()

    def close_window(self):
        QTest.qWait(100)
        self.win.timer.stop()
        self.win._really_quit = True
        self.win.close()
        self.win.deleteLater()
        QTest.qWait(30)
        self.assertEqual(self.errors, [])

    def test_hidden_window_tells_and_keeps_the_computer_awake(self):
        self.player.play = mock.Mock(side_effect=RuntimeError("스피커 없음"))
        self.at("09:00:00")
        self.win._on_timer()
        self.assertTrue(self.win.timer.isActive())
        self.win.tray.showMessage.assert_called_once()
        self.assertIn("오전 9:00 1교시 종을 울리지 못했어요.", self.win.tray.showMessage.call_args.args[1])
        self.assertEqual(self.logs(), [(7, "FAILED", "스피커 없음")])
        self.win._keep_awake.assert_called_with(True)
        self.win.scheduler.set_ring_enabled(False)
        self.win.on_tick()
        self.win._keep_awake.assert_called_with(False)

    def test_missed_bells_are_told_once(self):
        self.at("10:30:00")
        self.win.on_tick()
        self.win.on_tick()
        self.win.tray.showMessage.assert_called_once()
        self.assertEqual([r[:2] for r in self.logs()], [(7, "MISSED"), (9, "MISSED"), (11, "MISSED")])


class BackupOrderTests(BellBase):
    def setUp(self):
        super().setUp()
        self.zip = self.tmp / "backup.zip"
        for name in ("bell1.wav", "rest.wav"):
            (paths.sounds_dir() / name).write_bytes(b"old " + name.encode())
        backup.export_backup(self.conn, self.zip)
        for name in ("bell1.wav", "rest.wav"):
            (paths.sounds_dir() / name).write_bytes(b"now " + name.encode())

    def sounds(self):
        return {p.name: p.read_bytes() for p in paths.sounds_dir().iterdir()}

    def test_failure_while_unpacking_changes_nothing(self):
        before = self.sounds()
        real = backup._extract

        def extract(z, member, path):
            if member.endswith("rest.wav"):
                Path(path).write_bytes(b"half")
                raise OSError("디스크가 꽉 참")
            real(z, member, path)
        stop = mock.Mock()
        with mock.patch.object(backup, "_extract", extract), self.assertRaises(OSError):
            backup.import_backup(self.conn, self.zip, before_replace_files=stop)
        self.assertEqual(self.sounds(), before)
        stop.assert_not_called()

    def test_two_sounds_sharing_one_file(self):
        self.conn.execute("UPDATE sounds SET file_name='bell1.wav' WHERE id=8")
        self.conn.commit()
        backup.export_backup(self.conn, self.zip)
        (paths.sounds_dir() / "bell1.wav").write_bytes(b"later")
        stop = mock.Mock()
        self.assertEqual(backup.import_backup(self.conn, self.zip, before_replace_files=stop)["sounds"], 2)
        self.assertEqual(self.sounds(), {"bell1.wav": b"now bell1.wav", "rest.wav": b"now rest.wav"})
        stop.assert_called_once_with()


class BrokenDatabaseTests(fixtures.Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(shutil.rmtree, self.tmp, True)   # DB 를 닫은 뒤에 (Windows 는 열린 파일을 못 지움)

    def make_db(self):
        conn = fixtures.new_db(paths.db_path())
        fixtures.fill_sample(conn)
        repo.insert_log(conn, f"{fixtures.today()} 00:00:10", 7, "1교시", "bell1", "PLAYED", "")
        fixtures.Device(self.data, "devA", "A", conn=conn).start()
        conn.close()
        self.assertEqual(len(self.read("logs/devA.json")["logs"]), 1)

    def reopen(self):
        told = []
        conn, prefer_local = cloud_sync.open_database(
            fixtures.SCHEMA, ask_choice=lambda: self.fail("묻지 않아야 함"), on_broken=told.append)
        self.addCleanup(conn.close)
        self.assertFalse(prefer_local)
        return conn, told

    def check_restored(self):
        conn, told = self.reopen()
        self.assertEqual(told, [True])
        fixtures.Device(self.data, "devA", "A", conn=conn).start()
        self.assertEqual([int(r["id"]) for r in repo.list_schedules(conn, 3)], [7, 9])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0], 1)
        self.assertEqual(len(self.read("logs/devA.json")["logs"]), 1)   # 다른 기기에서 보던 기록도 그대로

    def test_zero_filled_file_is_set_aside_and_restored_from_cloud(self):
        self.make_db()
        db = paths.db_path()
        size = db.stat().st_size
        db.write_bytes(b"\0" * size)
        db.with_name("tajong.db-journal").write_bytes(b"\0" * 512)
        self.check_restored()
        kept = sorted(p.name for p in self.local.glob("tajong.db.broken-*"))
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[1], kept[0] + "-journal")
        self.assertEqual((self.local / kept[0]).stat().st_size, size)

    def test_partly_broken_file(self):
        self.make_db()
        db = paths.db_path()
        raw = db.read_bytes()
        db.write_bytes(raw[:4096] + b"\0" * (len(raw) - 4096))
        self.check_restored()

    def test_without_cloud_file_starts_with_default_sounds(self):
        paths.db_path().write_bytes(b"\0" * 8192)
        conn, told = self.reopen()
        self.assertEqual(told, [False])
        self.assertGreater(conn.execute("SELECT COUNT(*) FROM sounds").fetchone()[0], 0)

    def test_locked_or_full_disk_is_not_treated_as_broken(self):
        self.make_db()
        with mock.patch("app.data.db.init_schema", side_effect=sqlite3.OperationalError("database is locked")), \
             self.assertRaises(sqlite3.OperationalError):
            self.reopen()
        self.assertEqual(list(self.local.glob("tajong.db.broken-*")), [])
        conn, told = self.reopen()
        self.assertEqual(told, [])

    def test_main_tells_once_the_window_is_open(self):
        app, win, timer = mock.Mock(), mock.Mock(), mock.Mock()
        app.exec.return_value = 0
        app.primaryScreen.return_value = None

        def open_database(_schema, ask_choice=None, on_broken=None):
            on_broken(True)
            return mock.Mock(), False
        session = SimpleNamespace(dev=True, data_dir=self.data, local_dir=self.local)
        with mock.patch.object(sys, "argv", ["Mataf.exe"]), \
             mock.patch.multiple(entry, QApplication=mock.Mock(return_value=app), QGuiApplication=mock.Mock(),
                                 QIcon=mock.Mock(), QTimer=timer, MainWindow=mock.Mock(return_value=win),
                                 show_running=mock.Mock(return_value=False), acquire=mock.Mock(return_value=True),
                                 listen=mock.Mock(), listen_quit=mock.Mock(), HangWatch=mock.Mock(),
                                 _set_app_id=mock.Mock(), _install_excepthook=mock.Mock(), enable_crash_log=mock.Mock(),
                                 load_fonts=mock.Mock(), app_font=mock.Mock(), reset_font_cache=mock.Mock(),
                                 build_stylesheet=mock.Mock(return_value=""), legacy_app_running=mock.Mock(return_value=False)), \
             mock.patch.object(entry.cloud, "check", return_value=session), \
             mock.patch.object(entry.cloud_sync, "open_database", open_database), \
             mock.patch("app.ui.dialogs.notify") as notify:
            with self.assertRaises(SystemExit):
                entry.main()
            win.show.assert_called_once_with()
            timer.singleShot.assert_called_once()
            timer.singleShot.call_args.args[1]()
        self.assertTrue(json.loads((self.local / "run.json").read_text(encoding="utf-8"))["clean"])
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[2], "클라우드에 있는 시간표로 되살렸어요.\n"
                                                   "설정에서 ‘이 기기에서 종 울리기’를 확인하세요.")


if __name__ == "__main__":
    unittest.main()
