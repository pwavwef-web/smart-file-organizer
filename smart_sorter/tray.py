"""A notification-area (system tray) icon, drawn with the Win32 shell API.

The icon lives on its own thread with its own hidden window and message
loop, so it never touches Tk. Menu choices and clicks are handed over as
command names through a queue that the app polls on its own thread.
"""
from __future__ import annotations

import os
import queue
import threading
from dataclasses import dataclass
from pathlib import Path

WM_USER = 0x0400
WM_TRAY = WM_USER + 20
WM_REFRESH = WM_USER + 21
WM_CLOSE = 0x0010
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_DESTROY = 0x0002
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
NIN_BALLOONUSERCLICK = WM_USER + 5
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
MF_STRING, MF_GRAYED, MF_CHECKED, MF_SEPARATOR, MF_DEFAULT = 0x0, 0x1, 0x8, 0x800, 0x1000
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY, TPM_BOTTOMALIGN = 0x2, 0x100, 0x80, 0x20
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x10, 0x40
SM_CXSMICON, SM_CYSMICON = 49, 50
IDI_APPLICATION = 32512


@dataclass(frozen=True)
class MenuItem:
    """One line of the tray menu. An empty ``command`` draws a separator."""
    label: str = ""
    command: str = ""
    enabled: bool = True
    checked: bool = False
    default: bool = False


SEPARATOR = MenuItem()


SESSION_END = "session-end"


class TrayIcon:
    """``commands`` receives names such as "open" or "quit" when the person
    clicks the icon (``click_command``) or picks a menu item, and
    ``SESSION_END`` when Windows (sign-out, or setup upgrading the app) asks
    the app to close."""

    def __init__(self, icon_path: Path | None, tooltip: str, *, click_command: str = "open") -> None:
        self.icon_path = icon_path
        self.click_command = click_command
        self.commands: queue.Queue[str] = queue.Queue()
        self._tooltip = tooltip[:127]
        self._menu: list[MenuItem] = []
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd = 0
        self._stopping = False
        self.available = False

    # ---------------------------------------------------------------- public
    def start(self, timeout: float = 3.0) -> bool:
        """Show the icon. Returns False where there is no notification area."""
        if os.name != "nt":
            return False
        self._thread = threading.Thread(target=self._run, name="tray-icon", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self.available

    def stop(self, timeout: float = 2.0) -> None:
        """Remove the icon and end its thread."""
        self._stopping = True
        if self._hwnd:
            import ctypes

            ctypes.windll.user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        self.available = False

    def set_menu(self, items: list[MenuItem]) -> None:
        with self._lock:
            self._menu = list(items)

    def set_tooltip(self, text: str) -> None:
        text = text[:127]
        with self._lock:
            if text == self._tooltip:
                return
            self._tooltip = text
        if self._hwnd:
            import ctypes

            ctypes.windll.user32.PostMessageW(self._hwnd, WM_REFRESH, 0, 0)

    # --------------------------------------------------------------- thread
    def _run(self) -> None:
        try:
            self._loop()
        except Exception:
            self.available = False
        finally:
            self._hwnd = 0
            self._ready.set()

    def _loop(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32, shell32, kernel32 = ctypes.windll.user32, ctypes.windll.shell32, ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                        ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
                        ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                        ("lpszClassName", wintypes.LPCWSTR)]

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                        ("Data4", ctypes.c_ubyte * 8)]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT),
                        ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
                        ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                        ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
                        ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                        ("guidItem", GUID), ("hBalloonIcon", wintypes.HICON)]

        class MSG(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT), ("wParam", wintypes.WPARAM),
                        ("lParam", wintypes.LPARAM), ("time", wintypes.DWORD), ("pt", wintypes.POINT)]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                           wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int,
                                      ctypes.c_int, wintypes.UINT]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPVOID]
        user32.LoadIconW.restype = wintypes.HICON
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          wintypes.HWND, wintypes.LPVOID]
        user32.TrackPopupMenu.restype = ctypes.c_int
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        instance = kernel32.GetModuleHandleW(None)
        taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        icon = 0
        if self.icon_path is not None and self.icon_path.exists():
            icon = user32.LoadImageW(None, str(self.icon_path), IMAGE_ICON, user32.GetSystemMetrics(SM_CXSMICON),
                                     user32.GetSystemMetrics(SM_CYSMICON), LR_LOADFROMFILE)
        owns_icon = bool(icon)
        if not icon:
            icon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

        def notify_data(flags: int) -> NOTIFYICONDATAW:
            data = NOTIFYICONDATAW()
            data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            data.hWnd = self._hwnd
            data.uID = 1
            data.uFlags = flags
            data.uCallbackMessage = WM_TRAY
            data.hIcon = icon
            with self._lock:
                data.szTip = self._tooltip
            return data

        def add_icon() -> bool:
            data = notify_data(NIF_MESSAGE | NIF_ICON | NIF_TIP)
            return bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)))

        def show_menu(hwnd: int) -> None:
            with self._lock:
                items = list(self._menu)
            if not items:
                return
            menu = user32.CreatePopupMenu()
            commands: dict[int, str] = {}
            for number, item in enumerate(items, start=1):
                if not item.command:
                    user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                    continue
                flags = MF_STRING | (0 if item.enabled else MF_GRAYED) | (MF_CHECKED if item.checked else 0)
                user32.AppendMenuW(menu, flags, number, item.label)
                if item.default:
                    user32.SetMenuDefaultItem(menu, number, 0)
                commands[number] = item.command
            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            user32.SetForegroundWindow(hwnd)  # so the menu closes when you click elsewhere
            chosen = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY | TPM_BOTTOMALIGN,
                                           point.x, point.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            user32.DestroyMenu(menu)
            if chosen in commands:
                self.commands.put(commands[chosen])

        def window_proc(hwnd: int, message: int, wparam: int, lparam: int) -> int:
            if message == WM_TRAY:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, NIN_BALLOONUSERCLICK):
                    self.commands.put(self.click_command)
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    show_menu(hwnd)
                return 0
            if message == WM_REFRESH:
                data = notify_data(NIF_TIP)
                shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))
                return 0
            if message == taskbar_created and taskbar_created:
                add_icon()  # Explorer restarted; put the icon back
                return 0
            if message == WM_QUERYENDSESSION:
                self.commands.put(SESSION_END)
                return 1
            if message == WM_ENDSESSION:
                if wparam:
                    self.commands.put(SESSION_END)
                return 0
            if message == WM_CLOSE:
                if not self._stopping:
                    self.commands.put(SESSION_END)  # someone else (an installer) is closing us
                user32.DestroyWindow(hwnd)
                return 0
            if message == WM_DESTROY:
                data = notify_data(0)
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, message, wparam, lparam)

        procedure = WNDPROC(window_proc)  # keep a reference for the window's lifetime
        class_name = f"SmartFileOrganizerTray{os.getpid()}"
        window_class = WNDCLASSW()
        window_class.lpfnWndProc = procedure
        window_class.hInstance = instance
        window_class.lpszClassName = class_name
        if not user32.RegisterClassW(ctypes.byref(window_class)):
            return
        # A real (hidden) top-level window, not message-only, so it hears TaskbarCreated.
        self._hwnd = user32.CreateWindowExW(0, class_name, "Smart File Organizer tray", 0, 0, 0, 0, 0,
                                            None, None, instance, None) or 0
        if not self._hwnd:
            return
        self.available = add_icon()
        self._ready.set()
        if not self.available:
            user32.DestroyWindow(self._hwnd)
        message = MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        if owns_icon:
            user32.DestroyIcon(icon)
        user32.UnregisterClassW(class_name, instance)
        del procedure
