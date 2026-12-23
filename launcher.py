"""一键启动器：双击「启动游戏.bat」后由本脚本在后台无窗口拉起服务端并打开网页。

- 若服务端已在运行则直接打开网页，不会重复启动。
- 使用 pythonw.exe + CREATE_NO_WINDOW，不弹出命令行黑窗口。
- 服务端 PID 写入 data/server.pid，供「停止游戏.bat」安全关闭。
"""

from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import time
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = 8765
PID_FILE = os.path.join(ROOT, "data", "server.pid")
INFO_FILE = os.path.join(ROOT, "data", "launcher_info.txt")


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def lan_ip() -> str:
    """获取本机局域网 IP（不发实际数据包）；失败则返回 127.0.0.1。"""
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


def message_box(title: str, text: str) -> None:
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x40 | 0x10)  # MB_ICONINFO | MB_TOPMOST
    else:
        print(f"[{title}] {text}")


def main() -> None:
    started = False
    if not port_open(PORT):
        pyw = sys.executable
        if os.name == "nt" and pyw.lower().endswith("python.exe"):
            candidate = pyw[:-10] + "pythonw.exe"
            if os.path.exists(candidate):
                pyw = candidate
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            subprocess.Popen(
                [pyw, os.path.join(ROOT, "server.py"),
                 "--host", "0.0.0.0", "--port", str(PORT),
                 "--pid-file", PID_FILE],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
                close_fds=True,
            )
            started = True
        except OSError as exc:
            message_box("启动失败", f"无法启动服务端：{exc}\n请确认已安装 Python 3。")
            return
        for _ in range(100):
            if port_open(PORT):
                break
            time.sleep(0.1)
        else:
            message_box("启动失败", f"服务端在 {PORT} 端口未能就绪。\n可能端口被占用，请检查其他程序。")
            return

    url = f"http://{lan_ip()}:{PORT}/"
    os.makedirs(os.path.dirname(INFO_FILE), exist_ok=True)
    with open(INFO_FILE, "w", encoding="utf-8") as f:
        f.write(f"游戏地址：{url}\n本机地址：http://127.0.0.1:{PORT}/\n"
                f"服务端状态：{'新启动' if started else '已在运行'}\n"
                f"停止服务：双击「停止游戏.bat」\n")
    webbrowser.open(url)


if __name__ == "__main__":
    main()
