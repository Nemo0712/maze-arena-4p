"""Windows 原生安装包入口（打包为 MazeArena_Setup.exe）。

使用 Windows 自带 API（MessageBoxW / SHBrowseForFolderW / WScript.Shell / winreg），
无需第三方库或管理员权限，目标机也无需安装 Python。
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import winreg
from ctypes import wintypes

APP_TITLE = "四人在线迷宫竞技"
EXE_NAME = "MazeArena.exe"
REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MazeArena"


def message_box(title: str, text: str, style: int = 0x40) -> int:
    return int(ctypes.windll.user32.MessageBoxW(0, text, title, style))


class BROWSEINFOW(ctypes.Structure):
    _fields_ = [
        ("hwndOwner", wintypes.HWND),
        ("pidlRoot", ctypes.c_void_p),
        ("pszDisplayName", ctypes.c_void_p),
        ("lpszTitle", wintypes.LPCWSTR),
        ("ulFlags", wintypes.UINT),
        ("lpfn", ctypes.c_void_p),
        ("lParam", ctypes.c_void_p),
        ("iImage", ctypes.c_int),
    ]


BFF_CALLBACK = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HWND, wintypes.UINT,
                                  ctypes.c_void_p, ctypes.c_void_p)
BFFM_INITIALIZED = 1
BFFM_SETSELECTIONW = 0x0467
BIF_RETURNONLYFSDIRS = 0x0001
BIF_NEWDIALOGSTYLE = 0x0040


def browse_folder(initial: str) -> str | None:
    """调用 Windows 原生文件夹选择对话框，返回所选路径或 None。"""
    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHBrowseForFolderW.argtypes = [ctypes.c_void_p]
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ctypes.windll.user32.SendMessageW.restype = ctypes.c_ssize_t
    ctypes.windll.user32.SendMessageW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p]
    ole32.CoInitialize(None)
    buf_name = ctypes.create_unicode_buffer(260)
    buf_init = ctypes.create_unicode_buffer(initial)

    def callback(hwnd, msg, lparam, lpdata):
        if msg == BFFM_INITIALIZED:
            ctypes.windll.user32.SendMessageW(
                hwnd, BFFM_SETSELECTIONW, 1, ctypes.cast(buf_init, ctypes.c_void_p))
        return 0

    cb = BFF_CALLBACK(callback)
    bi = BROWSEINFOW()
    bi.lpszTitle = "选择《四人在线迷宫竞技》的安装位置"
    bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE
    bi.pszDisplayName = ctypes.cast(buf_name, ctypes.c_void_p)
    bi.lpfn = ctypes.cast(cb, ctypes.c_void_p)
    bi.lParam = ctypes.cast(buf_init, ctypes.c_void_p)
    pidl = shell32.SHBrowseForFolderW(ctypes.byref(bi))
    result = None
    if pidl:
        path_buf = ctypes.create_unicode_buffer(1024)
        if shell32.SHGetPathFromIDListW(pidl, ctypes.cast(path_buf, ctypes.c_wchar_p)):
            result = path_buf.value
        ole32.CoTaskMemFree(pidl)
    ole32.CoUninitialize()
    return result


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def make_shortcut(target: str, args: str, lnk_path: str, workdir: str) -> None:
    ps = (
        "$ws=New-Object -ComObject WScript.Shell; "
        f"$sc=$ws.CreateShortcut({_ps_quote(lnk_path)}); "
        f"$sc.TargetPath={_ps_quote(target)}; "
        f"$sc.Arguments={_ps_quote(args)}; "
        f"$sc.WorkingDirectory={_ps_quote(workdir)}; "
        f"$sc.Description={_ps_quote(APP_TITLE)}; $sc.Save()"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=flags, check=False)


def write_uninstall_registry(exe_path: str, install_dir: str) -> None:
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_KEY) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_TITLE)
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "1.0")
            winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "课程设计第十一组")
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, install_dir)
            winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ,
                              f'"{exe_path}" --uninstall')
            winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
    except OSError:
        pass


def payload_exe() -> str:
    if getattr(sys, "frozen", False):
        return os.path.join(sys._MEIPASS, "payload", EXE_NAME)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "release", EXE_NAME)


def main() -> None:
    if message_box(
        f"安装 {APP_TITLE}",
        "欢迎使用《四人在线迷宫竞技》安装程序。\n\n"
        "本安装包内置 Python 运行时与网页客户端，双击即可启动四人联机迷宫游戏，\n"
        "无需额外安装 Python 或命令行操作。\n\n点击「是」继续安装。",
        0x41,  # MB_YESNO | MB_ICONINFORMATION
    ) != 6:
        return

    default_dir = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "MazeArena")
    chosen = browse_folder(default_dir)
    if not chosen:
        return
    # 用户在文件夹对话框未选择具体子目录时，不要装到用户根目录
    home = os.path.normcase(os.environ.get("USERPROFILE", os.path.expanduser("~")))
    if os.path.normcase(chosen) == home or os.path.normcase(chosen) == os.path.normcase(os.path.splitdrive(chosen)[0] + os.sep):
        chosen = default_dir

    target_exe = os.path.join(chosen, EXE_NAME)
    if os.path.exists(target_exe):
        if message_box("已安装", f"目标位置已存在 {EXE_NAME}，是否覆盖安装？", 0x31) != 6:
            return

    src = payload_exe()
    if not os.path.isfile(src):
        message_box("安装失败", f"未找到安装源文件：{src}", 0x10)
        return

    try:
        os.makedirs(chosen, exist_ok=True)
        shutil.copy2(src, target_exe)
        desktop = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop")
        programs = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows",
                                "Start Menu", "Programs")
        if os.path.isdir(desktop):
            make_shortcut(target_exe, "", os.path.join(desktop, f"{APP_TITLE}.lnk"), chosen)
        if os.path.isdir(programs):
            make_shortcut(target_exe, "", os.path.join(programs, f"{APP_TITLE}.lnk"), chosen)
            make_shortcut(target_exe, "--uninstall",
                          os.path.join(programs, f"卸载{APP_TITLE}.lnk"), chosen)
        write_uninstall_registry(target_exe, chosen)
    except OSError as exc:
        message_box("安装失败", f"复制文件失败：{exc}", 0x10)
        return

    if message_box(
        "安装完成",
        f"《{APP_TITLE}》安装成功！\n\n安装位置：{chosen}\n"
        "已创建桌面快捷方式与开始菜单入口。\n\n是否立即启动游戏？",
        0x41,
    ) == 6:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([target_exe], creationflags=flags, close_fds=True)


if __name__ == "__main__":
    main()
