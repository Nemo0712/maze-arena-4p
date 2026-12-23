"""终端客户端：ANSI 渲染 + 跨平台单键输入 + 心跳与断线重连。

运行： python client.py --name 玩家A --create-code        # 房主随机房间码开房
      python client.py --name 玩家B --code K7M2QP         # 队友凭房间码加入（--host 填房主 IP）
      python client.py --name 我 --vs-bots                # 单人 + 3 个服务端 AI 对手（快速体验）
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
from typing import Any, Dict, List, Optional

COLORS = ("\033[91m", "\033[92m", "\033[94m", "\033[93m")
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
KEY_DIR = {"w": "up", "W": "up", "s": "down", "S": "down",
           "a": "left", "A": "left", "d": "right", "D": "right"}


def _is_windows() -> bool:
    return os.name == "nt"


def getch() -> str:
    if _is_windows():
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            ch2 = msvcrt.getwch()
            return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(ch2, "")
        return ch
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = sys.stdin.read(1)
        if ch == "\x1b":
            import select
            if select.select([sys.stdin], [], [], 0.02)[0]:
                sys.stdin.read(1)
                ch2 = sys.stdin.read(1)
                return {"A": "up", "B": "down", "C": "right", "D": "left"}.get(ch2, "")
            return ""
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


class TerminalClient:
    def __init__(self, host: str, port: int, name: str,
                 room: Optional[str] = None, vs_bots: bool = False,
                 code: Optional[str] = None, create_code: Optional[str] = None) -> None:
        self.host, self.port, self.name = host, port, name
        self.room, self.vs_bots = room, vs_bots
        self.code, self.create_code = code, create_code
        self.sock: Optional[socket.socket] = None
        self.token = ""
        self.player_id = ""
        self.state: Dict[str, Any] = {}
        self.room_state: Dict[str, Any] = {}
        self.result: Optional[Dict[str, Any]] = None
        self.running = True
        self.lock = threading.Lock()

    def connect(self) -> None:
        self.sock = socket.create_connection((self.host, self.port), timeout=5)
        self.sock.settimeout(None)
        if self.token:
            self.send({"type": "reconnect", "token": self.token})
        else:
            self.send({"type": "login", "name": self.name})
            if self.create_code is not None:
                self.send({"type": "create_room", "code": self.create_code})
            else:
                self.send({"type": "join", "room_id": self.room,
                           "code": self.code, "vs_bots": self.vs_bots})

    def send(self, obj: Dict[str, Any]) -> None:
        if not self.sock:
            return
        try:
            self.sock.sendall((json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        except OSError:
            pass

    def _recv_loop(self) -> None:
        buf = b""
        while self.running and self.sock:
            try:
                chunk = self.sock.recv(4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                self._on_message(msg)
        # 断线自动重连
        if self.running and self.token:
            for _ in range(20):
                time.sleep(2)
                try:
                    self.connect()
                    print(f"\n{DIM}连接已恢复，重新加入对局...{RESET}")
                    threading.Thread(target=self._recv_loop, daemon=True).start()
                    return
                except OSError:
                    continue
            print("\n重连失败，服务端不可用。")

    def _on_message(self, msg: Dict[str, Any]) -> None:
        with self.lock:
            t = msg.get("type")
            if t == "welcome":
                self.token = msg.get("token", "")
                self.player_id = msg.get("player_id", "")
            elif t == "room_state":
                self.room_state = msg
                self.result = None
            elif t == "state":
                self.state = msg
            elif t == "result":
                self.result = msg
                self.render()
            elif t == "error":
                print(f"\n{DIM}[服务端] {msg.get('message')}{RESET}")

    def _heartbeat_loop(self) -> None:
        while self.running:
            time.sleep(3)
            self.send({"type": "heartbeat"})

    def _input_loop(self) -> None:
        while self.running:
            ch = getch()
            if not ch:
                continue
            if ch in ("q", "Q", "\x03"):
                self.send({"type": "leave"})
                self.running = False
                os._exit(0)
            if ch in ("r", "R"):
                self.send({"type": "ready", "ready": True})
                continue
            if ch in ("n", "N") and self.result:
                if self.room_state.get("host_id") == self.player_id:
                    self.send({"type": "create_room", "code": ""})
                else:
                    self.send({"type": "join", "code": self.room_state.get("code", "")})
                self.result = None
                continue
            if ch == " ":
                if self.room_state.get("host_id") == self.player_id:
                    self.send({"type": "start"})
                continue
            direction = KEY_DIR.get(ch)
            if direction:
                self.send({"type": "move", "dir": direction})

    # ---------- 渲染 ----------
    def render(self) -> None:
        rs, st = self.room_state, self.state
        if not rs:
            return
        maze = rs.get("maze", {})
        grid = maze.get("grid", [])
        if not grid:
            return
        players = st.get("players") or rs.get("players", [])
        cell_marks: Dict[tuple, List[str]] = {}
        for p in players:
            pos = tuple(p["pos"])
            mark = COLORS[p["seat"] % 4] + "ABCD"[p["seat"] % 4] + RESET
            cell_marks.setdefault(pos, []).append(mark)
        goal = tuple(maze.get("goal", (0, 0)))
        out = []
        out.append("\033[H\033[2J")
        out.append(f"{BOLD}四人在线迷宫竞技 · 房间码 {BOLD}{rs.get('code', '-')}{RESET}{BOLD} | "
                   f"房间 {rs.get('room_id')} | "
                   f"{(maze.get('size', 0))}×{maze.get('size', 0)} | "
                   f"最短步数 L_min={maze.get('l_min')}{RESET}")
        out.append(f"{DIM}WASD/方向键移动 · R准备 · 房主按空格开始 · N新一局 · Q退出{RESET}")
        phase = st.get("phase") or rs.get("phase")
        if phase == "playing":
            out.append(f"状态: {BOLD}对战中{RESET}  剩余 {st.get('remaining', 0):.1f}s  "
                       f"步数上限 {rs.get('step_limit')}")
        elif phase == "countdown":
            left = max(0.0, (rs.get("start_at") or time.time()) - time.time())
            out.append(f"状态: {BOLD}倒计时 {left:.1f}s{RESET}")
        elif phase == "finished":
            out.append(f"状态: {BOLD}已结算{RESET}")
        else:
            out.append(f"状态: 等待中 ({len(rs.get('players', []))}/4 人)  准备按 R")
        out.append("")
        for r, row in enumerate(grid):
            line = []
            for c, ch in enumerate(row):
                pos = (r, c)
                if pos == goal:
                    line.append("\033[96m◎\033[0m" if pos not in cell_marks else "".join(cell_marks[pos]))
                elif pos in cell_marks:
                    line.append("".join(cell_marks[pos]))
                else:
                    line.append("██" if ch == "0" else "  ")
            out.append("".join(line))
        out.append("")
        out.append(f"{BOLD}玩家状态{RESET}  (名次分50 + 效率分30 + 速度分20 - 惩罚分)")
        for p in players:
            color = COLORS[p["seat"] % 4]
            tag = "✓" if p.get("finished") else ("冻" if p.get("frozen") else ("●" if p.get("online", True) else "掉线"))
            out.append(f"  {color}{'ABCD'[p['seat'] % 4]} {p['name']:<12}{RESET} "
                       f"步数={p['steps']:<4} 无效={p['invalid']:<3} "
                       f"进度={p['progress'] * 100:5.1f}%  准备={'是' if p.get('ready') else '否'}  {tag}")
        if self.result:
            out.append("")
            out.append(f"{BOLD}=== 本局结算 (冠军: {self.result['scores'][0]['name']}) ==={RESET}")
            out.append(f"{'名次':<4}{'玩家':<14}{'名次分':>8}{'效率分':>8}{'速度分':>8}{'惩罚':>7}{'总分':>8}{'Elo变化':>9}")
            for s in self.result["scores"]:
                out.append(f"{s['rank']:<4}{s['name']:<14}{s['rank_score']:>8.1f}"
                           f"{s['efficiency_score']:>8.1f}{s['speed_score']:>8.1f}"
                           f"{s['penalty']:>7.1f}{s['total_score']:>8.1f}{s['elo_delta']:>+9.1f}")
            out.append("")
            out.append(f"{BOLD}天梯排行榜{RESET}")
            for i, lb in enumerate(self.result.get("leaderboard", [])[:8], 1):
                out.append(f"  {i}. {lb['name']:<14} Elo={lb['rating']:>7.1f}  "
                           f"胜场={lb['wins']} 均分={lb['avg_score']} 最快={lb['best_time']}")
            out.append(f"\n{BOLD}按 N 开始新一局，按 Q 退出{RESET}")
        sys.stdout.write("\n".join(out) + "\n")
        sys.stdout.flush()

    def run(self) -> None:
        try:
            self.connect()
        except OSError as exc:
            print(f"无法连接服务端 {self.host}:{self.port} ({exc})，请先运行 python server.py")
            return
        threading.Thread(target=self._recv_loop, daemon=True).start()
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()
        threading.Thread(target=self._input_loop, daemon=True).start()
        print(f"已连接 {self.host}:{self.port}，玩家={self.name}")
        try:
            while self.running:
                time.sleep(0.1)
        except KeyboardInterrupt:
            self.send({"type": "leave"})
            self.running = False


def main() -> None:
    p = argparse.ArgumentParser(description="四人在线迷宫竞技 - 终端客户端")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--name", default="玩家")
    p.add_argument("--room", default=None)
    p.add_argument("--code", default=None, help="输入房主房间码加入")
    p.add_argument("--create-code", default=None,
                   nargs="?", const="", help="创建房间（可指定自定义房间码，留空则随机生成）")
    p.add_argument("--vs-bots", action="store_true", help="单人+3个AI对手快速体验")
    a = p.parse_args()
    TerminalClient(a.host, a.port, a.name, a.room, a.vs_bots,
                   a.code, a.create_code).run()


if __name__ == "__main__":
    main()
