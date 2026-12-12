"""Check the installed Explorer menu without clicking: build the real right-click menu for some files
(the same shell code Explorer uses) and run one entry.

    python packaging/check_explorer_menu.py - FILE [FILE...]            # list the menu
    python packaging/check_explorer_menu.py "Sort now" FILE [FILE...]   # run an entry (moves files!)

All files must be in one folder. Prints the menu tree it found and the result of the entry.
"""
import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from smart_sorter.explorer import _com, _guid, _method  # noqa: E402

sys.stdout.reconfigure(errors="replace")  # menu text can hold characters the console lacks
com = _com()
ole32, shell32 = com["ole32"], com["shell32"]
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
user32.GetMenuStringW.argtypes = [wintypes.HMENU, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint]
user32.GetSubMenu.argtypes = [wintypes.HMENU, ctypes.c_int]
user32.GetSubMenu.restype = wintypes.HMENU
user32.GetMenuItemID.argtypes = [wintypes.HMENU, ctypes.c_int]
user32.GetMenuItemID.restype = ctypes.c_uint
user32.DestroyMenu.argtypes = [wintypes.HMENU]
shell32.SHBindToParent.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                                   ctypes.POINTER(ctypes.c_void_p)]
shell32.SHBindToParent.restype = ctypes.c_long

QUERY = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HMENU, ctypes.c_uint, ctypes.c_uint,
                           ctypes.c_uint, ctypes.c_uint)
UIOBJ = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.c_uint,
                           ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_void_p))
MSG2 = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM,
                          ctypes.POINTER(wintypes.LPARAM))


class CMINVOKECOMMANDINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.DWORD), ("hwnd", wintypes.HWND),
                ("lpVerb", ctypes.c_void_p), ("lpParameters", ctypes.c_char_p), ("lpDirectory", ctypes.c_char_p),
                ("nShow", ctypes.c_int), ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE)]


INVOKE = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(CMINVOKECOMMANDINFO))


def vt(pointer, index, prototype):
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return prototype(table[index])


def items(menu, menu3, depth=0, found=None):
    found = found if found is not None else {}
    for position in range(user32.GetMenuItemCount(menu)):
        buffer = ctypes.create_unicode_buffer(256)
        user32.GetMenuStringW(menu, position, buffer, 256, 0x400)
        text = buffer.value.replace("&", "")
        sub = user32.GetSubMenu(menu, position)
        if sub and menu3:
            result = wintypes.LPARAM()
            vt(menu3, 7, MSG2)(menu3, 0x117, sub, position, ctypes.byref(result))  # WM_INITMENUPOPUP
        if text:
            print("  " * depth + text + (" >" if sub else ""))
        if sub:
            items(sub, menu3, depth + 1, found)
        elif text:
            found.setdefault(text, user32.GetMenuItemID(menu, position))
    return found


def main() -> int:
    entry, files = sys.argv[1], [Path(arg).resolve() for arg in sys.argv[2:]]
    ole32.CoInitializeEx(None, 2)
    pidls = []
    for path in files:
        pidl = ctypes.c_void_p()
        assert shell32.SHParseDisplayName(str(path), None, ctypes.byref(pidl), 0, None) == 0, path
        pidls.append(pidl)
    folder, last = ctypes.c_void_p(), ctypes.c_void_p()
    assert shell32.SHBindToParent(pidls[0], ctypes.byref(_guid("{000214E6-0000-0000-C000-000000000046}")),
                                  ctypes.byref(folder), ctypes.byref(last)) == 0
    children = (ctypes.c_void_p * len(pidls))(*[shell32.ILFindLastID(pidl) for pidl in pidls])
    menu_object = ctypes.c_void_p()
    assert vt(folder.value, 10, UIOBJ)(folder.value, None, len(pidls), children,
                                       ctypes.byref(_guid("{000214E4-0000-0000-C000-000000000046}")), None,
                                       ctypes.byref(menu_object)) == 0
    menu3 = ctypes.c_void_p()
    _method(menu_object.value, 0, "qi")(menu_object.value, ctypes.byref(_guid("{BCFCE0A0-EC17-11D0-8D10-00A0C90F2719}")),
                                       ctypes.byref(menu3))
    menu = user32.CreatePopupMenu()
    result = vt(menu_object.value, 3, QUERY)(menu_object.value, menu, 0, 1, 0x7FFF, 0)
    print(f"QueryContextMenu -> 0x{result & 0xFFFFFFFF:08X}")
    found = items(menu, menu3.value)
    if entry == "-":
        return 0
    if entry not in found:
        print(f"NOT FOUND: {entry!r}")
        return 2
    info = CMINVOKECOMMANDINFO()
    info.cbSize = ctypes.sizeof(info)
    info.lpVerb = found[entry] - 1  # MAKEINTRESOURCE(offset)
    info.nShow = 1
    result = vt(menu_object.value, 4, INVOKE)(menu_object.value, ctypes.byref(info))
    print(f"InvokeCommand({entry!r}) -> 0x{result & 0xFFFFFFFF:08X}")
    user32.DestroyMenu(menu)
    return 0 if result == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
