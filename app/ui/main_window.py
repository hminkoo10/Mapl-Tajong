import re
import sys
from datetime import datetime

from PyQt6.QtCore import QDateTime, Qt, QTimer, QUrl
from PyQt6.QtGui import QAction, QCursor, QDesktopServices, QIcon
from PyQt6.QtWidgets import QHBoxLayout, QMainWindow, QSystemTrayIcon, QWidget

from app.core import cloud_sync
from app.core import magoedu_cloud as cloud
from app.core.paths import asset_path, sync_dir
from app.core.player import SoundPlayer
from app.core.scheduler import Scheduler
from app.core.timeutil import ampm
from app.core.version import APP_SHORT, APP_TITLE, APP_VERSION
from app.data import repo
from app.ui import icons
from app.ui.cloud_update import RestartWatch
from app.ui.context import AppContext
from app.ui.dialogs import confirm
from app.ui.fullscreen_clock import FullscreenClock
from app.ui.nav import NavSidebar
from app.ui.select import Menu
from app.ui.pages.dashboard import DashboardPage
from app.ui.pages.logs import LogsPage
from app.ui.pages.schedules import SchedulesPage
from app.ui.pages.settings import SettingsPage
from app.ui.pages.sounds import SoundsPage
from app.ui.theme import C
from app.ui.widgets import AnimatedStack, Button, ToastManager

NAV = [("dashboard", "홈"), ("calendar", "시간표"), ("bell", "종소리"), ("logs", "기록"), ("settings", "설정")]


def _version_tuple(v):
    nums = [int(x) for x in re.findall(r"\d+", str(v))[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


class MainWindow(QMainWindow):
    def __init__(self, conn, app, session=None, prefer_local=False):
        super().__init__()
        self.conn = conn
        self.app = app
        self.player = SoundPlayer()
        self.scheduler = Scheduler(self.conn, self.player)
        self.ctx = AppContext(conn, self.player, self.scheduler, self)
        self.ctx.session = session
        self._fullscreen = None
        self._really_quit = False
        self._awake = False
        self._told_no_file = set()   # 기본 종으로 울렸다고 알린 (날짜, 파일 이름)

        self.setWindowTitle(f"{APP_TITLE} {APP_VERSION}")

        central = QWidget()
        self.setCentralWidget(central)
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.nav = NavSidebar(NAV)
        lay.addWidget(self.nav)
        self.stack = AnimatedStack()
        lay.addWidget(self.stack, 1)

        self.scheduler.start()
        self.sync = None
        if session is not None:
            # 통합 클라우드 동기화: 클라우드 파일을 먼저 적용하거나(있으면) 이 기기 것을 내보낸다
            dev_id, dev_name = cloud_sync.device_identity(conn, session)
            self.sync = cloud_sync.CloudSync(conn, sync_dir(), dev_id, dev_name, self.scheduler, self)
            self.sync.remote_applied.connect(self.ctx.remote_changed)
            self.sync.notice.connect(lambda text, kind: self.ctx.toast(text, kind, 4000))
            self.scheduler.on_log = self.sync.log_added
            self.scheduler.remote_logs = self.sync.remote_logs_on
            self.ctx.sync = self.sync
            self.sync.start(prefer_local)
        self.restart_watch = None
        if session is not None and not session.dev:
            self.restart_watch = RestartWatch(self.ctx, self.restart_for_update)
        self.dashboard = DashboardPage(self.ctx)
        self.pages = [self.dashboard, SchedulesPage(self.ctx), SoundsPage(self.ctx), LogsPage(self.ctx),
                      SettingsPage(self.ctx)]
        for p in self.pages:
            self.stack.addWidget(p)
        self.nav.currentChanged.connect(lambda i: self.stack.switch_to(i))
        self.dashboard.openFullscreen.connect(self.open_fullscreen)

        btn_full = Button("전체화면 시계", variant="secondary")
        btn_full.clicked.connect(self.open_fullscreen)
        btn_help = Button("도움말", variant="secondary")
        btn_help.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(cloud.help_url(self.ctx.session))))
        btn_exit = Button("프로그램 끄기", variant="subtle")
        btn_exit.clicked.connect(self.on_exit_app)
        self.nav.footer.addWidget(btn_full)
        self.nav.footer.addWidget(btn_help)
        self.nav.footer.addWidget(btn_exit)

        self.ctx.toasts = ToastManager(central)
        self._init_tray()
        self._init_window_icon()
        self.ctx.scheduler_event.connect(self._on_bell_event)

        # 초가 바뀌는 순간에 맞춰 1초에 한 번 (종 시각에 더 정확하고, 불필요하게 깨어나지 않음)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._on_timer)
        self._tooltip = ""
        self._on_timer()

        self.setMinimumSize(1060, 620)
        self._revealed = False

    def showEvent(self, e):
        super().showEvent(e)
        if not self._revealed:
            self._revealed = True
            QTimer.singleShot(30, lambda: self.stack.reveal())
            QTimer.singleShot(900, self._show_whats_new)

    def _show_whats_new(self):
        """새 버전으로 다시 켜졌으면 바뀐 점을 보여 준다."""
        seen = repo.get_setting(self.conn, "seen_version", "")
        if seen != APP_VERSION:
            repo.set_setting(self.conn, "seen_version", APP_VERSION)
        if not seen or _version_tuple(seen) >= _version_tuple(APP_VERSION):
            return
        from app.ui.changelog_dialog import ChangelogDialog, notes_for
        if notes_for(APP_VERSION):
            ChangelogDialog(self, only_version=APP_VERSION, title=f"{APP_VERSION} 버전으로 업데이트했어요").exec()

    # ---------------- 트레이 ----------------
    def _app_icon(self):
        p = asset_path("ui", "app.ico")
        return QIcon(str(p)) if p.exists() else icons.icon("bell", C.accent, 32)

    def _init_window_icon(self):
        self.setWindowIcon(self._app_icon())

    def _init_tray(self):
        self.tray = QSystemTrayIcon(self._app_icon(), self)
        self.tray.setToolTip(APP_SHORT)
        menu = Menu()
        for text, ic, fn in (("열기", "dashboard", self._tray_show), ("숨기기", "x", self.hide),
                             ("전체화면 시계", "fullscreen", self.open_fullscreen)):
            a = QAction(icons.icon(ic, C.text), text, self)
            a.triggered.connect(fn)
            menu.addAction(a)
        menu.addSeparator()
        a = QAction(icons.icon("power", C.danger), "프로그램 끄기", self)
        a.triggered.connect(self.on_exit_app)
        menu.addAction(a)
        self._tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()

    def _tray_show(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.isVisible():
                self.hide()
            else:
                self._tray_show()

    def closeEvent(self, event):
        if self._really_quit:
            event.accept()
            return
        self.hide()
        try:
            self.tray.showMessage(APP_TITLE, "창을 닫아도 종은 울려요. 종료는 ‘프로그램 끄기’에서 하세요.",
                                  QSystemTrayIcon.MessageIcon.Information, 1500)
        except Exception:
            pass
        event.ignore()

    # ---------------- 종을 못 울렸을 때 ----------------
    def _on_bell_event(self, kind, ev):
        """종을 못 울렸거나 놓쳤으면 알린다. 시간표 없이 직접 울린 소리는 부른 쪽에서 알린다."""
        if ev.schedule_id is None:
            return
        if kind == "failed":
            self._alert(f"{ampm(ev.run_at)} {ev.name} 종을 울리지 못했어요. 스피커 연결과 종소리 파일을 확인하세요.")
        elif kind == "default_sound":
            key = (datetime.now().date(), ev.sound_file_name)
            if key not in self._told_no_file:   # 같은 파일은 하루에 한 번만
                self._told_no_file.add(key)
                self._alert("종소리 파일이 없어서 기본 종으로 울렸어요. 종소리 화면을 확인하세요.")
        elif kind == "missed":
            missed = list(self.scheduler.missed)
            if self.sync is not None and self.sync.remote_rows():
                # 잠든 사이 다른 기기가 울린 기록은 깨어나고 조금 뒤에 들어온다
                QTimer.singleShot(120_000, lambda: self._alert_missed(missed))
            else:
                self._alert_missed(missed)

    def _alert_missed(self, missed):
        now = datetime.now()
        if self.sync is not None:   # 다른 기기가 울린 종은 빼고 (종마다 그 날짜의 기록으로)
            days = {ev.run_at.strftime("%Y-%m-%d") for ev in missed}
            played = {(r["schedule_id"], d) for d in days for r in self.sync.remote_logs_on(d) if r["result"] == "PLAYED"}
            missed = [ev for ev in missed if (ev.schedule_id, ev.run_at.strftime("%Y-%m-%d")) not in played]
        if not missed:
            return
        first = f"{ampm(missed[0].run_at)} {missed[0].name}"
        text = "이 컴퓨터가 잠들었거나 잠깐 멈춰서 "
        if missed[0].run_at.date() != now.date():
            text += f"{missed[0].run_at.month}월 {missed[0].run_at.day}일 {first}부터 종을 놓쳤어요."
        elif len(missed) == 1:
            text += f"{first} 종을 놓쳤어요."
        else:
            text += f"종 {len(missed)}개를 놓쳤어요. ({first}부터)"
        self._alert(text)

    def _alert(self, text):
        """창을 보고 있으면 화면에, 숨어 있거나 다른 창에 가려졌으면 트레이에 알린다."""
        if self.isActiveWindow():
            self.ctx.toast(text, "warning", 6000)
            return
        try:
            self.tray.showMessage(APP_TITLE, text, QSystemTrayIcon.MessageIcon.Warning, 10000)
        except Exception:
            pass

    # ---------------- 주기 작업 ----------------
    def _on_timer(self):
        try:
            self.on_tick()
        finally:   # 한 번 오류가 나도 다음 종은 울리게 타이머는 꼭 다시 건다
            self.timer.start(1000 - QDateTime.currentDateTime().time().msec() + 10)

    def on_tick(self):
        self.scheduler.tick()
        ev = self.scheduler.next_event
        nxt = (ev.run_at - datetime.now()).total_seconds() if ev else None
        self.player.idle_tick(nxt)
        tip = f"{APP_SHORT}\n다음: {ampm(ev.run_at)} {ev.name}" if ev else f"{APP_SHORT}\n예정된 종 없음"
        if tip != self._tooltip:
            self._tooltip = tip
            self.tray.setToolTip(tip)
        self._keep_awake(self.scheduler.ring_enabled and ev is not None)

    def _keep_awake(self, on):
        """울릴 종이 있는 동안 컴퓨터가 저절로 잠들지 않게 한다 (화면은 평소처럼 꺼진다). 화면 스레드에서만 부를 것."""
        if sys.platform != "win32" or on == self._awake:
            return
        self._awake = on
        try:
            import ctypes
            # ES_CONTINUOUS (| ES_SYSTEM_REQUIRED)
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
        except Exception:
            pass

    def open_fullscreen(self):
        screens = self.app.screens()
        if len(screens) > 1:
            m = Menu(self)
            for i, s in enumerate(screens):
                g = s.geometry()
                act = m.addAction(icons.icon("fullscreen", C.text), f"화면 {i + 1}  ({g.width()}×{g.height()})")
                act.setData(i)
            chosen = m.exec(QCursor.pos())
            if not chosen:
                return
            screen = screens[int(chosen.data())]
        else:
            screen = self.screen()
        if self._fullscreen is not None:
            try:
                self._fullscreen.close()
            except RuntimeError:
                pass
        w = FullscreenClock(self.ctx, screen)
        w.setGeometry(screen.geometry())
        w.showFullScreen()
        w.activateWindow()
        self._fullscreen = w

    def _shutdown(self, code=0):
        try:
            self.conn.commit()
        except Exception:
            if code == cloud.RESTART_EXIT_CODE:
                return False
        if self.sync is not None:
            try:
                saved = self.sync.flush()
                if code == cloud.RESTART_EXIT_CODE and saved is False:
                    return False
            except Exception:
                if code == cloud.RESTART_EXIT_CODE:
                    return False
        # 내보내는 동안 다른 기기 시간표나 울리기 요청을 받아 적용했을 수도 있다.
        if code == cloud.RESTART_EXIT_CODE and self.restart_watch is not None:
            if not self.restart_watch.is_safe_now():
                return False
        try:
            self.scheduler.stop()
            self.player.stop()
            self._keep_awake(False)
        except Exception:
            pass
        try:
            self.tray.hide()
        except Exception:
            pass
        if self._fullscreen is not None:
            try:
                self._fullscreen.close()
            except RuntimeError:
                pass
        self._really_quit = True
        self.app.exit(code)
        return True

    def restart_for_update(self):
        """통합 클라우드가 받아 둔 새 버전으로 다시 켜지도록 종료 코드 75 로 끝낸다."""
        return self._shutdown(cloud.RESTART_EXIT_CODE)

    def on_exit_app(self):
        if self.isHidden():
            self._tray_show()
        if not confirm(self, "프로그램을 끌까요?", "끄면 정해진 시간에 종이 울리지 않아요.\n"
                       "창만 숨기려면 오른쪽 위 X를 누르세요.",
                       "끄기", danger=True):
            return
        self._shutdown()
