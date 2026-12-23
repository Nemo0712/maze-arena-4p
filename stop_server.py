"""一键停止器：双击「停止游戏.bat」后，仅按 data/server.pid 安全关闭本项目服务端。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
PID_FILE = os.path.join(ROOT, "data", "server.pid")


def message_box(title: str, text: str) -> None:
    if os.name == "nt":
        # 3 秒后自动关闭提示，避免残留后台进程
        ctypes.windll.user32.MessageBoxTimeoutW(0, text, title, 0x40 | 0x10, 0, 3000)
    else:
        print(f"[{title}] {text}")


def command_line_of(pid: int) -> str:
    if os.name != "nt":
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                return f.read().decode("utf-8", "ignore")
        except OSError:
            return ""
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
            stderr=subprocess.DEVNULL, timeout=8)
        return out.decode("utf-8", "ignore")
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return ""


def main() -> None:
    if not os.path.exists(PID_FILE):
        message_box("停止游戏", "当前没有通过「启动游戏.bat」运行的服务端。")
        return
    try:
        with open(PID_FILE, "r", encoding="ascii") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        try:
            os.remove(PID_FILE)
        except OSError:
            pass
        message_box("停止游戏", "PID 文件无效，已清理。")
        return

    cmd = command_line_of(pid)
    if "server.py" not in cmd.lower():
        try:
            os.remove(PID_FILE)
        except OSError:
            pass
        message_box("停止游戏", "服务端已经不在运行，已清理状态文件。")
        return

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=flags, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        message_box("停止失败", f"无法结束进程 {pid}：{exc}")
        return
    try:
        os.remove(PID_FILE)
    except OSError:
        pass
    message_box("停止游戏", "游戏服务端已关闭，玩家战绩已保存。")


if __name__ == "__main__":
    main()
