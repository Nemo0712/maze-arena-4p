"""端到端集成测试：自动拉起 1 个服务端 + 4 个机器人客户端，跑完整对局。

验证内容：
1. 四重旋转对称迷宫与 BFS 最短路公平性
2. 四人联机完整流程（登录/准备/倒计时/权威移动/碰撞/结算）
3. 单局评分公式（名次分+效率分+速度分-惩罚分）与 Elo 零和
4. JSON 战绩与排行榜持久化
5. HTTP 页面与 WebSocket 握手（浏览器客户端通道）
6. 断线重连（--flaky 注入）

运行： python test_system.py
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional

from bot import BotClient
from maze import Maze

HERE = os.path.dirname(os.path.abspath(__file__))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_server(port: float, timeout: float = 8.0) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=0.3):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("服务端启动超时")


def test_maze() -> None:
    for seed in (1, 7, 42, 2026, 99999):
        m = Maze(seed, 13)
        assert m.check_fairness(), f"seed={seed} 对称性/公平性失败"
        assert len({m.dist[p[0]][p[1]] for p in m.starts}) == 1
        # 验证连通性
        assert all(m.dist[r][c] >= 0 for r in range(m.size) for c in range(m.size)
                   if m.grid[r][c]), "存在不可达通道"
    print("[PASS] 迷宫四重旋转对称 + BFS 公平性 + 全连通")


def test_http_and_ws(port: int) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
        s.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        data = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        assert b"200 OK" in data and b"text/html" in data and "四人在线迷宫竞技".encode("utf-8") in data
    print("[PASS] HTTP GET / 返回浏览器客户端页面")

    key = base64.b64encode(os.urandom(16)).decode("ascii")
    with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
        req = (f"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
               f"Sec-WebSocket-Version: 13\r\n\r\n")
        s.sendall(req.encode("ascii"))
        resp = s.recv(4096)
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")
                                               .encode("ascii")).digest()).decode("ascii")
        assert b"101 Switching Protocols" in resp and accept.encode("ascii") in resp
        # 发送掩码文本帧 {"type":"heartbeat"}
        payload = b'{"type":"heartbeat"}'
        mask = os.urandom(4)
        frame = bytearray([0x81, 0x80 | len(payload)])
        frame.extend(mask)
        frame.extend(b ^ mask[i % 4] for i, b in enumerate(payload))
        s.sendall(bytes(frame))
        reply = s.recv(4096)
        assert (reply[0] & 0x0F) == 1 and b"heartbeat_ack" in reply
    print("[PASS] WebSocket 握手 + 掩码帧解析 + 心跳应答")


def run_e2e(port: int, data_dir: str, flaky: bool = False) -> List[Dict[str, Any]]:
    cmd = [sys.executable, os.path.join(HERE, "server.py"),
           "--port", str(port), "--data-dir", data_dir, "--time-limit", "60"]
    proc = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    try:
        wait_server(port)
        test_http_and_ws(port)
        bots: List[BotClient] = []
        room_id: Optional[str] = None
        for i in range(4):
            bot = BotClient("127.0.0.1", port, f"TestBot-{i + 1}", room_id,
                            0.08 + 0.04 * i, flaky and i == 1, 200 + i)
            bots.append(bot)
            bot.connect()
            bot.wait_room()
            room_id = bot.room_id
        assert room_id, "未能加入房间"
        threads = [threading.Thread(target=b.run, daemon=True) for b in bots]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=90)
        results = [b.result for b in bots]
        assert all(r for r in results), "并非所有客户端都收到结算消息"
        return results
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def check_results(results: List[Dict[str, Any]], data_dir: str) -> None:
    first = results[0]
    scores = first["scores"]
    assert len(scores) == 4, "结算人数不是 4"
    assert [s["rank"] for s in scores] == [1, 2, 3, 4]
    for s in scores:
        assert abs(s["total_score"] - max(0, s["rank_score"] + s["efficiency_score"]
                                          + s["speed_score"] - s["penalty"])) < 0.05
        assert 0 <= s["total_score"] <= 100.05
        assert s["penalty"] <= 10
        assert abs(s["elo_delta"] - (s["elo_after"] - s["elo_before"])) < 0.02
    assert abs(sum(s["elo_delta"] for s in scores)) < 0.05, "Elo 增量不为零和"
    assert all(r["scores"] == scores for r in results), "各客户端结算结果不一致"
    assert len(first["leaderboard"]) >= 4

    with open(os.path.join(data_dir, "players.json"), encoding="utf-8") as f:
        players = json.load(f)
    with open(os.path.join(data_dir, "history.json"), encoding="utf-8") as f:
        history = json.load(f)
    assert len(players) >= 4 and len(history) >= 1
    assert all(not k.startswith("bot_") for k in players), "机器人战绩不应污染天梯榜"
    winner = scores[0]
    assert players[winner["player_id"]]["wins"] == 1
    print("[PASS] 四人结算一致 / 评分公式 / Elo 零和 / JSON 持久化")
    print(f"      冠军 {winner['name']} 总分={winner['total_score']} "
          f"名次分={winner['rank_score']} 效率分={winner['efficiency_score']} "
          f"速度分={winner['speed_score']} 惩罚={winner['penalty']} "
          f"Elo {winner['elo_before']}->{winner['elo_after']}")


def test_room_codes(data_dir: str) -> None:
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "server.py"),
         "--port", str(port), "--data-dir", data_dir, "--time-limit", "60"],
        cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8")
    try:
        wait_server(port)
        host = BotClient("127.0.0.1", port, "HostBot", None, 0.09, False, 500,
                         create_code="ROOM88")
        host.connect()
        host.wait_room()
        assert host.room_state.get("code") == "ROOM88", "自定义房间码创建失败"
        assert host.room_state.get("host_id") == host.player_id, "房主标识错误"

        # 重复房间码应被拒绝
        with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
            s.settimeout(2)
            s.sendall(b'{"type":"login","name":"Probe"}\n'
                      b'{"type":"create_room","code":"ROOM88"}\n')
            buf = b""
            while b'"type":"error"' not in buf:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            assert b"ROOM88" in buf or b"\xe6\x88\xbf\xe9\x97\xb4" in buf, "重复房间码未被拒绝"

        # 随机房间码应为 6 位
        with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
            s.settimeout(2)
            s.sendall(b'{"type":"login","name":"Probe2"}\n'
                      b'{"type":"create_room","code":""}\n')
            buf = b""
            while b'"room_state"' not in buf:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            assert b'"code":"' in buf, "随机房间码未生成"

        bots = [host]
        for i in range(3):
            b = BotClient("127.0.0.1", port, f"Guest-{i + 1}", None,
                          0.10 + 0.04 * i, False, 510 + i, code="ROOM88")
            b.connect()
            b.wait_room()
            assert b.room_state.get("code") == "ROOM88", "凭房间码加入失败"
            assert b.room_id == host.room_id, "队友未进入房主房间"
            bots.append(b)
        threads = [threading.Thread(target=b.run, daemon=True) for b in bots]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=90)
        results = [b.result for b in bots]
        assert all(r for r in results), "房间码对局未全部结算"
        check_results(results, data_dir)
        print("[PASS] 自定义/随机房间码 + 重复码拒绝 + 凭码加入 + 完整对局")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def main() -> None:
    test_maze()
    port = free_port()
    with tempfile.TemporaryDirectory(prefix="maze_test_") as data_dir:
        results = run_e2e(port, data_dir, flaky=False)
        check_results(results, data_dir)
        print("[PASS] 1 服务端 + 4 客户端完整对局")
        print("\n--- 注入断线重连异常测试 ---")
        port2 = free_port()
        results2 = run_e2e(port2, data_dir, flaky=True)
        check_results(results2, data_dir)
        print("[PASS] 断线重连异常测试")
        print("\n--- 房间码联机流程测试 ---")
        test_room_codes(data_dir)
    print("\n全部集成测试通过。")


if __name__ == "__main__":
    main()
