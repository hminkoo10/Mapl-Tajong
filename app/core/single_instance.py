import hashlib
import json
import os
import sys
from pathlib import Path
from PyQt6.QtCore import QLockFile, QDir

_lock = None

def acquire(app_name, lock_dir):
    global _lock
    p = Path(lock_dir) / f"{app_name}.lock"
    QDir(str(p.parent)).mkpath(".")
    lock = QLockFile(str(p))
    lock.setStaleLockTime(0)

    if not lock.tryLock(0):
        return False

    _lock = lock
    return True


def mark_running(lock_dir, clean):
    """켜져 있는지, 스스로 끝냈는지 적어 둔다.

    통합 클라우드가 업데이트로 다시 켜진 뒤에는 이 프로그램의 종료 코드를 알 수 없다.
    clean 이 거짓인 채로 사라지면 갑자기 꺼진 것으로 보고 다시 켜 준다.
    """
    file = Path(lock_dir) / "run.json"
    temp = file.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps({"pid": os.getpid(), "clean": clean}), encoding="utf-8")
        os.replace(temp, file)
    except OSError:
        pass   # 못 적어도 종은 울린다. 통합 클라우드는 알리기만 한다


def _server_name(app_name):
    # 계정 폴더를 알기 전에 쓰므로 Windows 사용자 폴더로 구분한다
    home = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return f"{app_name}-{hashlib.sha1(home.encode('utf-8')).hexdigest()[:12]}"


def show_running(app_name):
    """이미 켜진 프로그램이 있으면 창을 열어 달라고 하고 True (두 번째 실행은 조용히 끝냄)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(-1)   # 켜진 쪽이 창을 앞으로 가져올 수 있게
    except Exception:
        pass
    try:
        # 연결 자체가 '창 열기' 요청 (QLocalServer 는 Windows 에서 이름 있는 파이프)
        with open("\\\\.\\pipe\\" + _server_name(app_name), "wb", buffering=0):
            pass
        return True
    except OSError:
        return False


def request_quit(app_name):
    """켜진 프로그램에 정상 종료를 부탁한다. 창 열기 파이프와는 따로 쓴다."""
    if sys.platform != "win32":
        return False
    try:
        with open("\\\\.\\pipe\\" + _server_name(app_name) + "-quit", "wb", buffering=0):
            pass
        return True
    except OSError:
        return False


def listen(app_name, on_show):
    """두 번째 실행의 '창 열기' 요청을 받는다. 서버는 프로그램이 끝날 때까지 들고 있어야 함."""
    return _listen(_server_name(app_name), on_show)


def listen_quit(app_name, on_quit):
    """끄기 요청을 GUI 스레드에서 받는다. 기존 창 열기 프로토콜은 바꾸지 않는다."""
    return _listen(_server_name(app_name) + "-quit", on_quit)


def _listen(name, on_request):
    try:
        from PyQt6.QtNetwork import QLocalServer
    except ImportError:   # 묶음에 QtNetwork 가 없어도 프로그램은 켜져야 한다
        return None
    server = QLocalServer()
    if not server.listen(name):
        return None

    def accept():
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            sock.disconnected.connect(sock.deleteLater)
            sock.disconnectFromServer()
            on_request()
    server.newConnection.connect(accept)
    return server
