"""알림 영역 아이콘 앱: 시작할 때와 정해진 간격마다 메일을 가져온다."""
import ctypes
import logging
import logging.handlers
import os
import queue
import sys
import threading
import time
import tkinter as tk
import winreg
from tkinter import font as tkfont
from tkinter import messagebox

import pystray

from . import APP_ID, APP_NAME, VERSION, mail, storage, updater
from .engine import SyncEngine
from .icon import make_icon
from .settings_ui import SettingsWindow

log = logging.getLogger("mailfetcher")

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def is_packaged():
    """마이크로소프트 스토어(MSIX) 판으로 실행 중인지.
    스토어 판은 레지스트리 자동 실행이 듣지 않고(앱 안에서만 보이는 레지스트리에 써진다),
    제거할 때 --cleanup 을 실행해 줄 설치 프로그램도 없다."""
    try:
        n = ctypes.c_uint32(0)
        rc = ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(n), None)
    except (AttributeError, OSError):
        return False
    return rc != 15700  # APPMODEL_ERROR_NO_PACKAGE: 패키지 밖에서 실행 중


PACKAGED = is_packaged()
STARTUP_SETTINGS = "ms-settings:startupapps"  # 스토어 판 자동 실행은 MSIX 시작 작업 + 이 설정 화면에서 켜고 끈다


# ---------------------------------------------------------------- 자동 실행

def _autostart_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    main = os.path.join(storage.app_dir(), "main.pyw")
    return f'"{pyw if os.path.exists(pyw) else exe}" "{main}"'


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_ID)
            return True
    except OSError:
        return False


def set_autostart(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP_ID, 0, winreg.REG_SZ, _autostart_command())
        else:
            try:
                winreg.DeleteValue(k, APP_ID)
            except OSError:
                pass


def _registered_exe_dir():
    """자동 실행에 등록된 실행 파일의 폴더 (예전 설정 위치를 찾는 데 쓴다)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            value, _ = winreg.QueryValueEx(k, APP_ID)
    except OSError:
        return None
    value = value.strip()
    exe = value[1:].split('"', 1)[0] if value.startswith('"') else value.split(" ", 1)[0]
    return os.path.dirname(exe) if exe.lower().endswith(".exe") else None


def is_installed():
    """설치 프로그램으로 설치된 경우(제거 프로그램이 옆에 있음). 자동 실행은 설치 프로그램이 정한다."""
    return getattr(sys, "frozen", False) and os.path.exists(os.path.join(storage.app_dir(), "unins000.exe"))


def can_self_update():
    """설치 파일로 설치한 경우에만 스스로 업데이트한다. 스토어 판은 스토어가 업데이트한다."""
    return not PACKAGED and is_installed()


def refresh_autostart():
    """자동 실행이 켜져 있는데 예전 위치·이름의 실행 파일을 가리키면 지금 실행 파일로 고친다.
    (프로그램 폴더를 옮기거나 이름이 바뀐 뒤 한 번 실행하면 자동으로 맞춰진다.)"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            current, _ = winreg.QueryValueEx(k, APP_ID)
    except OSError:
        return False  # 자동 실행이 꺼져 있으면 건드리지 않는다
    want = _autostart_command()
    if current.strip().lower() == want.lower():
        return False
    set_autostart(True)
    log.info("자동 실행 경로를 새 위치로 고쳤습니다: %s", want)
    return True


# ---------------------------------------------------------------- 아이콘 그림

UPDATE_INTERVAL = 86400  # 새 버전 확인 간격(초)
TRAY_SIZE = 32  # 알림 영역은 16~24px로 보이므로 작은 크기용 그림을 쓴다

def set_window_icon(root):
    """모든 창(설정 창, 계정 창, 알림 창)의 제목 표시줄 아이콘을 모아메일 아이콘으로 정한다.
    정하지 않으면 tkinter 기본 아이콘(깃털 펜)이 나온다."""
    from PIL import ImageTk
    root._moamail_icons = [ImageTk.PhotoImage(make_icon("ok", s), master=root) for s in (64, 32, 16)]
    root.iconphoto(True, *root._moamail_icons)


# ---------------------------------------------------------------- 앱

class TrayApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self._set_font()
        set_window_icon(self.root)
        self.ui_queue = queue.Queue()
        self.engine = SyncEngine()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.force = False
        self.paused = False
        self.busy = False
        self.status = "시작하는 중…"
        self.last_errors = []
        self.results = {}  # 계정 id → 마지막 확인 결과 (설정 창의 '상태' 칸)
        self.settings_win = None
        self.release = None  # 찾아 둔 새 버전
        self.next_update_check = 0.0
        self.want_update = False  # 메뉴에서 업데이트를 눌렀는지
        self.icon = pystray.Icon(APP_ID, make_icon("ok", TRAY_SIZE), APP_NAME, menu=self._menu())

    def _set_font(self):
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name).configure(family="Malgun Gothic", size=10)
            except tk.TclError:
                pass

    # ---- 메뉴
    def _menu(self):
        I = pystray.MenuItem
        return pystray.Menu(
            I(lambda _: self.status, None, enabled=False),
            pystray.Menu.SEPARATOR,
            I("지금 가져오기", self._on_sync_now, default=True),
            I("일시정지", self._on_pause, checked=lambda _: self.paused),
            I("설정…", lambda *_: self.ui_queue.put("settings")),
            I("기록 보기", self._on_open_log),
            I("사용 설명서", self._on_open_guide, visible=lambda _: storage.guide_path() is not None),
            I(lambda _: f"새 버전 {self.release.version} 설치" if self.release else "새 버전 확인",
              self._on_update, visible=lambda _: can_self_update()),
            I("Windows 시작 시 자동 실행", self._on_autostart, checked=lambda _: autostart_enabled(),
              visible=lambda _: not PACKAGED),
            I("Windows 시작 시 자동 실행 설정…", lambda *_: os.startfile(STARTUP_SETTINGS),
              visible=lambda _: PACKAGED),
            I("저장된 계정 정보 모두 지우기…", lambda *_: self.ui_queue.put("forget")),
            pystray.Menu.SEPARATOR,
            I(f"종료 (버전 {VERSION})", lambda *_: self.ui_queue.put("quit")),
        )

    def _on_sync_now(self, *_):
        self.force = True
        self.wake.set()

    def _on_pause(self, *_):
        self.paused = not self.paused
        if not self.paused:
            self.wake.set()
        self._update_icon()

    def _on_autostart(self, *_):
        try:
            set_autostart(not autostart_enabled())
        except OSError as exc:
            log.error("자동 실행 설정 실패: %s", exc)
        self.icon.update_menu()

    def _on_update(self, *_):
        self.want_update = True
        self.wake.set()

    def _on_open_guide(self, *_):
        storage.open_guide()

    def _on_open_log(self, *_):
        path = os.path.join(storage.data_dir(), "mailfetcher.log")
        if not os.path.exists(path):
            open(path, "a", encoding="utf-8").close()
        os.startfile(path)

    # ---- 상태 표시
    def _update_icon(self):
        if self.busy:
            state = "busy"
        elif self.paused:
            state = "paused"
        elif self.last_errors:
            state = "error"
        else:
            state = "ok"
        self.icon.icon = make_icon(state, TRAY_SIZE)
        tip = f"{APP_NAME}\n{self.status}"
        if self.paused:
            tip += "\n(일시정지됨)"
        self.icon.title = tip[:127]
        self.icon.update_menu()

    # ---- 동기화 스레드
    def _worker(self):
        time.sleep(2)  # 시작 직후 네트워크가 준비될 시간을 조금 준다
        if can_self_update() and updater.finish():
            log.info("버전 %s(으)로 업데이트했습니다.", VERSION)
            self._notify(APP_NAME, f"버전 {VERSION}으로 업데이트했습니다.")
        while not self.stop.is_set():
            if self.want_update:
                self._update(asked=True)
            elif not self.paused or self.force:
                self.force = False
                self._sync()
                self._update()
            cfg = storage.load_config()
            self.wake.wait(max(1, int(cfg.get("interval_minutes", 10))) * 60)
            self.wake.clear()

    def _sync(self):
        cfg = storage.load_config()
        if not any(s.get("enabled", True) for s in cfg.get("sources", [])):
            self.status = "설정에서 메일 계정을 추가하세요"
            self._update_icon()
            return
        self.busy = True
        self.status = "메일 확인 중…"
        self._update_icon()
        try:
            report = self.engine.run_once(cfg, self.stop)
        except Exception as exc:
            log.exception("동기화 중 예기치 않은 오류")
            report, errors = None, [str(exc)]
        else:
            errors = report.errors
            self.results.update({r.id: r for r in report.results})
        self.busy = False
        now = time.strftime("%H:%M")
        copied = report.copied if report else 0
        if errors:
            self.status = f"{now} 확인 · 오류 {len(errors)}건 (기록 보기)"
            if errors != self.last_errors:  # 같은 오류로 10분마다 알림을 띄우지 않는다
                self._notify("메일을 가져오지 못했습니다", "\n".join(errors)[:250])
        else:
            self.status = f"{now} 확인 · 새 메일 {copied}통" if copied else f"{now} 확인 · 새 메일 없음"
        self.last_errors = errors
        if copied and cfg.get("notify", True):
            self._notify(APP_NAME, f"새 메일 {copied}통을 Gmail로 가져왔습니다.")
        self._update_icon()

    # ---- 업데이트 (설치 파일판만). 동기화와 같은 스레드에서 하므로 메일을 넣는 도중에 꺼지지 않는다
    def _update(self, asked=False):
        """하루에 한 번 새 버전을 확인하고, 자동 업데이트가 켜져 있으면 설치한다. asked: 메뉴에서 직접 눌렀을 때."""
        self.want_update = False
        if not can_self_update() or self.stop.is_set():
            return
        auto = storage.load_config().get("auto_update", True)
        if not asked and (not auto or time.time() < self.next_update_check):
            return
        self.next_update_check = time.time() + UPDATE_INTERVAL
        try:
            self.release = updater.check()
            self.icon.update_menu()
            if self.release is None:
                if asked:
                    self._notify(APP_NAME, f"지금 쓰는 {VERSION}이 최신 버전입니다.")
                return
            if not asked and updater.recently_tried(self.release):
                return
            if self.settings_win is not None:  # 설정을 고치는 중이면 입력한 내용이 사라지지 않게 미룬다
                self.next_update_check = 0.0
                if asked:
                    self._notify(APP_NAME, "설정 창을 닫은 뒤 다시 눌러 주세요.")
                return
            log.info("새 버전 %s을(를) 받습니다.", self.release.version)
            self._notify(APP_NAME, f"새 버전 {self.release.version}을 설치합니다. 끝나면 자동으로 다시 켜집니다.")
            path = updater.download(self.release, self.stop)
            updater.install(path, self.release, autostart_enabled())
        except Exception as exc:
            log.warning("업데이트 실패: %s", mail.friendly_error(exc))
            if asked:
                self._notify("업데이트하지 못했습니다", mail.friendly_error(exc)[:250])
        else:
            self.ui_queue.put("quit")
            self.stop.set()

    def _notify(self, title, msg):
        try:
            self.icon.notify(msg, title)
        except Exception:
            pass

    # ---- 화면 스레드
    def _poll_ui(self):
        try:
            while True:
                cmd = self.ui_queue.get_nowait()
                if cmd == "settings":
                    self._open_settings()
                elif cmd == "forget":
                    self._forget_all()
                elif cmd == "quit":
                    self._quit()
                    return
        except queue.Empty:
            pass
        self.root.after(200, self._poll_ui)

    def _forget_all(self):
        """자격 증명 관리자의 비밀번호·로그인 정보와 계정 설정을 모두 지운다.
        스토어 판은 제거할 때 이것을 대신 해 줄 설치 프로그램이 없어서 메뉴로 둔다."""
        if not messagebox.askyesno(
                APP_NAME, "저장된 모든 계정의 비밀번호와 로그인 정보, 계정 설정을 지웁니다.\n"
                          "지운 뒤에는 계정을 다시 추가해야 합니다. 계속할까요?", icon="warning"):
            return
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.destroy()
        n = forget_all()
        log.info("저장된 계정 정보 %d개를 지웠습니다.", n)
        messagebox.showinfo(APP_NAME, "저장된 계정 정보를 모두 지웠습니다.")
        self._open_settings()

    def _open_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.deiconify()
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        self.settings_win = SettingsWindow(self.root, on_saved=self._on_settings_saved,
                                           self_update=can_self_update(), results=self.results)
        self.settings_win.bind("<Destroy>", self._on_settings_closed)

    def _on_settings_closed(self, event):
        if event.widget is self.settings_win:
            self.settings_win = None

    def _on_settings_saved(self):
        self.force = True
        self.wake.set()

    def _quit(self):
        self.stop.set()
        self.wake.set()
        self.icon.stop()
        self.root.after(100, self.root.destroy)

    def run(self, first_run=False):
        self.icon.run_detached()
        threading.Thread(target=self._worker, daemon=True).start()
        if not first_run and not PACKAGED:
            try:
                refresh_autostart()
            except OSError as exc:
                log.error("자동 실행 경로 갱신 실패: %s", exc)
        if first_run:
            if not is_installed() and not PACKAGED:
                try:
                    set_autostart(True)
                except OSError as exc:
                    log.error("자동 실행 등록 실패: %s", exc)
            self.ui_queue.put("settings")
        self.root.after(200, self._poll_ui)
        self.root.mainloop()


def _setup_logging():
    path = os.path.join(storage.data_dir(), "mailfetcher.log")
    h = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s  %(levelname)s  %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


def cleanup_secrets():
    """제거할 때 호출: 이 앱이 자격 증명 관리자에 저장한 비밀번호·로그인 정보를 모두 지운다."""
    cfg = storage.load_config()
    n = 0
    for d in cfg.get("destinations", []):
        storage.delete_secret("dst", d["id"])
        storage.delete_secret("token", d["id"])
        n += 1
    for s in cfg.get("sources", []):
        storage.delete_secret("src", s["id"])
        n += 1
    return n


def forget_all():
    """비밀번호·로그인 정보를 지우고 계정 목록과 진행 상황도 비운다(확인 간격·알림 설정은 둔다)."""
    n = cleanup_secrets()
    cfg = storage.load_config()
    cfg["destinations"], cfg["sources"] = [], []
    storage.save_config(cfg)
    storage.save_state({})
    return n


def main():
    if "--cleanup" in sys.argv:
        cleanup_secrets()
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, f"Local\\{APP_ID}Singleton")
    if ctypes.windll.kernel32.GetLastError() == 183:  # 이미 실행 중
        r = tk.Tk()
        r.withdraw()
        set_window_icon(r)
        messagebox.showinfo(APP_NAME, "이미 실행 중입니다.\n화면 오른쪽 아래 알림 영역의 아이콘을 확인하세요.")
        r.destroy()
        return
    moved = None
    try:
        old_dirs = [storage.app_dir()] if PACKAGED else [storage.app_dir(), _registered_exe_dir()]
        moved = storage.migrate_legacy_data([os.path.join(d, "data") for d in old_dirs if d])
    except OSError:
        pass
    _setup_logging()
    first_run = not storage.config_exists()
    log.info("시작 (버전 %s)", VERSION)
    if moved:
        log.info("예전 설정을 옮겨 왔습니다: %s → %s", moved, storage.data_dir())
    try:
        TrayApp().run(first_run=first_run)
    except Exception:
        log.exception("앱 오류로 종료")
        raise
    finally:
        log.info("종료")
        del mutex
