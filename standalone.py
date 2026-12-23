"""独立运行版入口（打包为 MazeArena.exe）。

- 默认：后台无窗口启动内置权威服务端并打开浏览器，无需目标机安装 Python。
- --run-server：内部模式，运行服务端主循环。
- --uninstall：卸载程序（删除快捷方式、注册表项与安装目录）。

打包命令见 GAME_PROJECT.md。
"""

from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import time
import webbrowser

PORT = 8765
APP_TITLE = "四人在线迷宫竞技"
DATA_DIR_NAME = "MazeArenaData"


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def resource_path(rel: str) -> str:
    if is_frozen():
        return os.path.join(sys._MEIPASS, rel)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), rel)


def data_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, DATA_DIR_NAME)


def message_box(title: str, text: str, style: int = 0x40) -> int:
    if os.name == "nt":
        return int(ctypes.windll.user32.MessageBoxW(0, text, title, style))
    print(f"[{title}] {text}")
    return 1


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def run_server() -> None:
    import game  # PyInstaller 会一并打包 game/maze/scoring/protocol
    import shutil
    import web_asset
    d = data_dir()
    web_dir = os.path.join(d, "web")
    os.makedirs(web_dir, exist_ok=True)
    html_path = os.path.join(web_dir, "index.html")
    bundled = resource_path("web/index.html")
    if os.path.isfile(bundled):
        shutil.copy2(bundled, html_path)
    else:
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(web_asset.WEB_HTML)
    sys.argv = [
        "server.py", "--host", "0.0.0.0", "--port", str(PORT),
        "--data-dir", d, "--web-dir", web_dir,
        "--pid-file", os.path.join(d, "server.pid"),
    ]
    game.main()


def launch() -> None:
    if not port_open(PORT):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            subprocess.Popen(
                [sys.executable, "--run-server"],
                creationflags=flags,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError as exc:
            message_box("启动失败", f"无法启动游戏服务：{exc}", 0x10)
            return
        for _ in range(120):
            if port_open(PORT):
                break
            time.sleep(0.1)
        else:
            message_box("启动失败", f"游戏服务在 {PORT} 端口未能就绪，请检查端口占用。", 0x10)
            return
    webbrowser.open(f"http://{lan_ip()}:{PORT}/")


def _shortcut_paths() -> list[str]:
    desktop = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop")
    programs = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows",
                            "Start Menu", "Programs")
    return [
        os.path.join(desktop, f"{APP_TITLE}.lnk"),
        os.path.join(programs, f"{APP_TITLE}.lnk"),
        os.path.join(programs, f"卸载{APP_TITLE}.lnk"),
    ]


def uninstall() -> None:
    if message_box("卸载游戏", f"确定要卸载《{APP_TITLE}》吗？\n快捷方式、程序文件将被删除，玩家战绩会保留在 {data_dir()}。",
                   0x11) != 6:  # MB_YESNO | MB_ICONWARNING -> IDYES=6
        return
    pid_file = os.path.join(data_dir(), "server.pid")
    if os.path.exists(pid_file):
        try:
            pid = int(open(pid_file, encoding="ascii").read().strip())
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=flags, check=False)
        except (OSError, ValueError):
            pass
    for path in _shortcut_paths():
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        import winreg
        key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MazeArena"
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except OSError:
        pass
    # 延迟删除自身 exe（运行中的 exe 无法自删）；仅当安装目录为空时移除目录，绝不递归删用户文件
    exe_path = sys.executable if is_frozen() else ""
    install_dir = os.path.dirname(exe_path) if exe_path else ""
    if exe_path and os.path.isfile(exe_path):
        cmd = f'cmd /c "ping -n 3 127.0.0.1 >nul & del /F /Q "{exe_path}" & rmdir /Q "{install_dir}" 2>nul"'
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        subprocess.Popen(cmd, shell=False, creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    message_box("卸载完成", f"《{APP_TITLE}》已卸载。玩家战绩保留在：\n{data_dir()}", 0x40)


def main() -> None:
    if "--run-server" in sys.argv:
        run_server()
    elif "--uninstall" in sys.argv:
        uninstall()
    else:
        launch()


if __name__ == "__main__":
    main()
