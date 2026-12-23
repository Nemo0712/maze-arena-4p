"""自动寻路机器人客户端：用于并发测试与异常注入。

用法： python bot.py --count 4 --host 127.0.0.1 --port 8765
      python bot.py --count 4 --flaky       # 随机注入断线重连，测试恢复能力

每个机器人都是独立 TCP 连接，只向服务端发送「方向意图」，
由服务端做权威碰撞裁决；最短路径由客户端 BFS 计算。
"""

from __future__ import annotations

import argparse
import json
import random
import socket
import threading
import time
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

DIRS = (("up", -1, 0), ("down", 1, 0), ("left", 0, -1), ("right", 0, 1))


def bfs_path(grid: List[str], start: Tuple[int, int], goal: Tuple[int, int]) -> List[str]:
    h, w = len(grid), len(grid[0])
    prev: Dict[Tuple[int, int], Tuple[Tuple[int, int], str]] = {}
    q = deque([start])
    seen = {start}
    while q:
        r, c = q.popleft()
        if (r, c) == goal:
            path = []
            cur = goal
            while cur != start:
                cur, d = prev[cur]
                path.append(d)
            return list(reversed(path))
        for d, dr, dc in DIRS:
            nr, nc = r + dr, c + dc
            if 0 <= nr < h and 0 <= nc < w and grid[nr][nc] == "1" and (nr, nc) not in seen:
                seen.add((nr, nc))
                prev[(nr, nc)] = ((r, c), d)
                q.append((nr, nc))
    return []


class BotClient:
    def __init__(self, host: str, port: int, name: str, room_id: Optional[str],
                 interval: float, flaky: bool, seed: int,
                 code: Optional[str] = None, create_code: Optional[str] = None) -> None:
        self.host, self.port, self.name = host, port, name
        self.room_id, self.interval, self.flaky = room_id, interval, flaky
        self.code, self.create_code = code, create_code
        self.rng = random.Random(seed)
        self.sock: Optional[socket.socket] = None
        self.token = ""
        self.room_state: Dict[str, Any] = {}
        self.state: Dict[str, Any] = {}
        self.result: Optional[Dict[str, Any]] = None
        self.path: List[str] = []
        self.player_id = ""
        self.running = True
        self.buf = b""
        self.send_lock = threading.Lock()

    def connect(self) -> None:
        self.sock = socket.create_connection((self.host, self.port), timeout=5)
        self.sock.settimeout(0.2)
        self.buf = b""
        if self.token:
            self.send({"type": "reconnect", "token": self.token})
        else:
            self.send({"type": "login", "name": self.name})
            if self.create_code is not None:
                self.send({"type": "create_room", "code": self.create_code})
            else:
                self.send({"type": "join", "room_id": self.room_id, "code": self.code})

    def send(self, obj: Dict[str, Any]) -> None:
        if not self.sock:
            return
        with self.send_lock:
            try:
                self.sock.sendall((json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
            except OSError:
                pass

    def on_msg(self, msg: Dict[str, Any]) -> None:
        t = msg.get("type")
        if t == "welcome":
            self.token = msg.get("token", "")
            self.player_id = msg.get("player_id", "")
        elif t == "room_state":
            first = not self.room_state
            self.room_state = msg
            if first:
                self.room_id = msg.get("room_id")
                self.send({"type": "ready", "ready": True})
                maze = msg.get("maze", {})
                seat = next((p["seat"] for p in msg.get("players", [])
                             if p["player_id"] == self.player_id), 0)
                self.path = bfs_path(maze["grid"], tuple(maze["starts"][seat]), tuple(maze["goal"]))
                print(f"[{self.name}] 加入房间 {self.room_id}, BFS 最短路径={len(self.path)} 步", flush=True)
        elif t == "state":
            self.state = msg
        elif t == "result":
            self.result = msg
            mine = next((s for s in msg["scores"] if s["player_id"] == self.player_id), None)
            if mine:
                print(f"[{self.name}] 结算: 第{mine['rank']}名 总分={mine['total_score']} "
                      f"Elo {mine['elo_before']}->{mine['elo_after']} "
                      f"步数={mine['steps']} 无效={mine['invalid']}", flush=True)

    def pump(self) -> None:
        """读取一次 socket 缓冲区中的全部完整消息。"""
        assert self.sock is not None
        try:
            chunk = self.sock.recv(8192)
            if not chunk:
                raise OSError("closed")
            self.buf += chunk
            while b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                if line.strip():
                    self.on_msg(json.loads(line.decode("utf-8")))
        except socket.timeout:
            pass
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise OSError(str(exc))

    def wait_room(self, timeout: float = 5.0) -> None:
        t0 = time.time()
        while not self.room_id and time.time() - t0 < timeout:
            self.pump()
            time.sleep(0.02)

    def run(self) -> Dict[str, Any]:
        last_move = 0.0
        next_flaky = time.time() + self.rng.uniform(4, 12) if self.flaky else float("inf")
        disconnect_until = 0.0
        while self.running and not self.result:
            if disconnect_until and time.time() < disconnect_until:
                time.sleep(0.1)
                continue
            if disconnect_until and time.time() >= disconnect_until:
                disconnect_until = 0.0
                try:
                    self.connect()
                    print(f"[{self.name}] 模拟断线后重连成功", flush=True)
                except OSError:
                    time.sleep(1)
                    continue
            try:
                self.pump()
            except OSError:
                if not self.result and self.token:
                    time.sleep(1.0)
                    try:
                        self.connect()
                    except OSError:
                        pass
                continue

            if self.flaky and time.time() >= next_flaky:
                next_flaky = time.time() + self.rng.uniform(8, 16)
                disconnect_until = time.time() + 1.5
                print(f"[{self.name}] 注入断线 1.5s", flush=True)
                if self.sock:
                    self.sock.close()
                continue

            if (self.state.get("phase") == "playing" and self.path
                    and time.time() - last_move >= self.interval):
                mine = next((p for p in self.state.get("players", [])
                             if p["player_id"] == self.player_id), None)
                if mine and not mine["finished"] and not mine["frozen"]:
                    if self.path:
                        d = self.path.pop(0)
                        self.send({"type": "move", "dir": d})
                        last_move = time.time()
                else:
                    self.path = []
            time.sleep(0.01)
        return self.result or {}


def main() -> None:
    p = argparse.ArgumentParser(description="四人在线迷宫竞技 - 自动寻路机器人测试客户端")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--count", type=int, default=4)
    p.add_argument("--interval", type=float, default=0.10, help="每步间隔秒数")
    p.add_argument("--flaky", action="store_true", help="注入断线重连异常测试")
    p.add_argument("--code", default=None, help="指定房间码：第 1 个机器人建房，其余凭码加入")
    a = p.parse_args()
    bots: List[BotClient] = []
    room_id: Optional[str] = None
    for i in range(a.count):
        bot = BotClient(a.host, a.port, f"Bot-{i + 1}", room_id,
                        a.interval * (1 + 0.3 * i), a.flaky and i == 1, 100 + i,
                        code=None if i == 0 else a.code,
                        create_code=a.code if i == 0 else None)
        bots.append(bot)
        bot.connect()
        bot.wait_room()
        room_id = bot.room_id
    threads = [threading.Thread(target=b.run, daemon=True) for b in bots]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print("全部机器人测试完成。")


if __name__ == "__main__":
    main()
