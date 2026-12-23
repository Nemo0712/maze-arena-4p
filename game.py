"""服务端权威状态、房间状态机、碰撞裁决、心跳与断线重连。

状态机：waiting -> countdown -> playing -> finished
- 客户端只上报「方向意图」(move)，服务端裁决是否合法，从根上防止瞬移作弊。
- 房间共享状态由一把 RLock 保护；移动、计时、结算均在同一把锁内完成。
- 断线后保留座位 60 秒，凭 reconnect token 可恢复权威状态继续比赛。
"""

from __future__ import annotations

import json
import random
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from maze import Maze, dir_delta
from protocol import Connection, ConnectionClosed, handle_new_connection
from scoring import INITIAL_RATING, SeatScore, StatsStore, settle_match

DIRECTIONS = ("up", "down", "left", "right")
RECONNECT_WINDOW = 60.0
HEARTBEAT_TIMEOUT = 9.0
BOT_NAMES = ("AI·北极星", "AI·织路者", "AI·疾风")


def detect_lan_ip() -> str:
    """探测本机当前局域网 IP（不发实际数据包），供网页生成可分享地址。"""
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


@dataclass
class Player:
    player_id: str
    name: str
    token: str
    seat: int = -1
    is_bot: bool = False
    conn: Optional[Connection] = None
    ready: bool = False
    pos: tuple = (1, 1)
    steps: int = 0
    invalid: int = 0
    progress: float = 0.0
    finished: bool = False
    frozen: bool = False
    finish_time: Optional[float] = None
    arrival_order: int = 0
    last_seen: float = field(default_factory=time.time)
    disconnected_at: Optional[float] = None
    bot_next_move: float = 0.0
    bot_skill: float = 0.9

    def public(self, include_ready: bool = True) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "player_id": self.player_id, "name": self.name, "seat": self.seat,
            "pos": list(self.pos), "steps": self.steps, "invalid": self.invalid,
            "progress": round(self.progress, 4), "finished": self.finished,
            "frozen": self.frozen, "finish_time": self.finish_time,
            "is_bot": self.is_bot, "online": self.is_bot or self.conn is not None,
        }
        if include_ready:
            d["ready"] = self.ready
        return d


@dataclass
class Room:
    room_id: str
    maze: Maze
    phase: str = "waiting"          # waiting | countdown | playing | finished
    players: List[Player] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    start_at: Optional[float] = None
    match_start: Optional[float] = None
    arrive_counter: int = 0
    time_limit: float = 120.0
    step_limit: int = 160
    finish_reason: str = ""
    finished_at: Optional[float] = None
    last_result: Optional[Dict[str, Any]] = None
    code: str = ""
    host_id: str = ""
    is_private: bool = False

    def to_state(self, server: "GameServer") -> Dict[str, Any]:
        return {
            "type": "room_state",
            "room_id": self.room_id,
            "code": self.code,
            "host_id": self.host_id,
            "is_private": self.is_private,
            "phase": self.phase,
            "maze": self.maze.to_dict(),
            "players": [p.public() | {"rating": round(server.stats.get_stats(p.player_id, p.name).rating, 2)}
                        for p in self.players],
            "time_limit": self.time_limit,
            "step_limit": self.step_limit,
            "min_players": server.min_players,
            "start_at": self.start_at,
            "finish_reason": self.finish_reason,
        }

    def to_tick(self) -> Dict[str, Any]:
        elapsed = time.time() - self.match_start if self.match_start else 0.0
        return {
            "type": "state",
            "room_id": self.room_id,
            "phase": self.phase,
            "elapsed": round(elapsed, 3),
            "remaining": round(max(0.0, self.time_limit - elapsed), 3),
            "players": [p.public(include_ready=False) for p in self.players],
        }


class GameServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 8765, rooms: int = 13,
                 min_players: int = 4, time_limit: float = 120.0,
                 data_dir: str = "data", web_dir: str = "web") -> None:
        self.host = host
        self.port = port
        self.rooms = rooms
        self.min_players = min_players
        self.time_limit = time_limit
        self.data_dir = data_dir
        self.web_dir = web_dir
        self.stats = StatsStore(data_dir)
        self.lock = threading.RLock()
        self.rooms_map: Dict[str, Room] = {}
        self.sessions: Dict[str, Player] = {}
        self.connections: Dict[Connection, Player] = {}
        self.running = False
        self.server_sock: Optional[socket.socket] = None
        self.accept_thread: Optional[threading.Thread] = None
        self.tick_thread: Optional[threading.Thread] = None
        self.rng = random.Random()

    # ---------- 生命周期 ----------
    def start(self) -> None:
        self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_sock.bind((self.host, self.port))
        self.server_sock.listen(64)
        self.server_sock.settimeout(0.5)
        self.running = True
        self.accept_thread = threading.Thread(target=self._accept_loop, name="accept", daemon=True)
        self.tick_thread = threading.Thread(target=self._tick_loop, name="tick", daemon=True)
        self.accept_thread.start()
        self.tick_thread.start()
        print(f"[Server] 监听 {self.host}:{self.port} | 浏览器 http://{self.host}:{self.port}/ "
              f"| 终端协议 TCP {self.host}:{self.port}", flush=True)

    def stop(self) -> None:
        self.running = False
        if self.server_sock:
            try:
                self.server_sock.close()
            except OSError:
                pass
        with self.lock:
            for conn in list(self.connections):
                conn.close()
            self.connections.clear()

    def _accept_loop(self) -> None:
        while self.running and self.server_sock:
            try:
                client, _ = self.server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._client_thread, args=(client,), daemon=True).start()

    def _client_thread(self, sock: socket.socket) -> None:
        try:
            conn = handle_new_connection(sock, self.web_dir)
        except (OSError, ConnectionClosed, ValueError):
            try:
                sock.close()
            except OSError:
                pass
            return
        if conn is None:
            return
        conn.sock.settimeout(0.5)
        try:
            while self.running and not conn.closed:
                try:
                    msg = conn.recv_json()
                except socket.timeout:
                    now = time.time()
                    if conn.last_seen and now - conn.last_seen > HEARTBEAT_TIMEOUT:
                        self._handle_disconnect(conn, "heartbeat_timeout")
                        break
                    continue
                except (ConnectionClosed, OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
                    self._handle_disconnect(conn, "socket_closed")
                    break
                if not isinstance(msg, dict) or not msg.get("type"):
                    continue
                conn.last_seen = time.time()
                with self.player_for_conn(conn) as player:
                    if player:
                        player.last_seen = conn.last_seen
                try:
                    self._dispatch(conn, msg)
                except Exception as exc:  # 不让单条异常消息打挂服务
                    conn.send_json({"type": "error", "message": f"处理失败: {exc}"})
        finally:
            self._handle_disconnect(conn, "socket_closed")

    def player_for_conn(self, conn: Connection):
        """返回上下文管理器，在锁内取出该连接对应的 Player。"""
        class _Ctx:
            def __enter__(self_inner):
                with self.lock:
                    return self.connections.get(conn)
            def __exit__(self_inner, *args):
                return False
        return _Ctx()

    # ---------- 消息分发 ----------
    def _dispatch(self, conn: Connection, msg: Dict[str, Any]) -> None:
        mtype = msg.get("type")
        with self.lock:
            if mtype == "login":
                self._login(conn, msg)
            elif mtype == "reconnect":
                self._reconnect(conn, msg)
            elif mtype == "create_room":
                self._create_room(conn, msg)
            elif mtype == "join":
                self._join(conn, msg)
            elif mtype == "ready":
                self._ready(conn, msg)
            elif mtype == "start":
                self._start(conn, msg)
            elif mtype == "move":
                self._move(conn, msg)
            elif mtype == "heartbeat":
                conn.send_json({"type": "heartbeat_ack", "ts": time.time()})
            elif mtype == "leave":
                self._leave(conn)
            elif mtype == "shutdown":
                self._shutdown(conn)
            elif mtype == "get_leaderboard":
                conn.send_json({"type": "leaderboard", "leaderboard": self.stats.leaderboard()})
            else:
                conn.send_json({"type": "error", "message": f"未知消息类型: {mtype}"})

    def _welcome(self, conn: Connection, player: Player) -> None:
        st = self.stats.get_stats(player.player_id, player.name)
        conn.send_json({
            "type": "welcome", "player_id": player.player_id, "token": player.token,
            "name": player.name, "rating": round(st.rating, 2), "stats": st.to_dict(),
            "leaderboard": self.stats.leaderboard(10),
            "lan_ip": detect_lan_ip(),
            "config": {"rooms": self.rooms, "time_limit": self.time_limit,
                       "min_players": self.min_players},
        })

    def _login(self, conn: Connection, msg: Dict[str, Any]) -> None:
        if conn.player_id:
            conn.send_json({"type": "error", "message": "已登录，请勿重复登录"})
            return
        name = str(msg.get("name", "玩家")).strip()[:16] or "玩家"
        pid = "p_" + uuid.uuid4().hex[:10]
        token = uuid.uuid4().hex
        player = Player(player_id=pid, name=name, token=token, conn=conn)
        self.sessions[pid] = player
        self.connections[conn] = player
        conn.player_id = pid
        self._welcome(conn, player)

    def _reconnect(self, conn: Connection, msg: Dict[str, Any]) -> None:
        token = str(msg.get("token", ""))
        player = next((p for p in self.sessions.values() if p.token == token), None)
        if not player:
            conn.send_json({"type": "error", "message": "重连令牌无效，请重新登录"})
            return
        if player.conn and not player.conn.closed:
            old = player.conn
            self.connections.pop(old, None)
            old.close()
        player.conn = conn
        player.disconnected_at = None
        player.last_seen = time.time()
        conn.player_id = player.player_id
        self.connections[conn] = player
        conn.send_json({"type": "reconnected", "message": "已恢复对局状态"})
        self._welcome(conn, player)
        for room in self.rooms_map.values():
            if player in room.players:
                conn.send_json(room.to_state(self))
                conn.send_json(room.to_tick())
                if room.phase == "finished" and room.last_result:
                    conn.send_json(room.last_result)
                return

    CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 去掉易混淆的 0/O/1/I
    CODE_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"

    @classmethod
    def _normalize_code(cls, raw: Any) -> str:
        return "".join(ch for ch in str(raw or "").upper() if ch.isalnum())[:12]

    def _code_available(self, code: str) -> bool:
        if not (4 <= len(code) <= 12) or any(ch not in self.CODE_CHARS for ch in code):
            return False
        return not any(r.code == code and r.phase != "finished" for r in self.rooms_map.values())

    def _generate_code(self) -> str:
        rng = random.SystemRandom()
        for _ in range(200):
            code = "".join(rng.choice(self.CODE_ALPHABET) for _ in range(6))
            if self._code_available(code):
                return code
        return "".join(rng.choice(self.CODE_ALPHABET) for _ in range(8))

    def _new_room(self, code: str, host_id: str, is_private: bool) -> Room:
        seed = random.SystemRandom().randrange(1, 1 << 30)
        maze = Maze(seed, self.rooms)
        step_limit = max(120, maze.l_min * 4)
        room = Room(room_id="R" + uuid.uuid4().hex[:6], maze=maze,
                    time_limit=self.time_limit, step_limit=step_limit,
                    code=code, host_id=host_id, is_private=is_private)
        self.rooms_map[room.room_id] = room
        return room

    def _find_or_create_room(self, room_id: Optional[str]) -> Room:
        if room_id and room_id in self.rooms_map:
            r = self.rooms_map[room_id]
            if not r.is_private and r.phase == "waiting" and len(r.players) < 4:
                return r
        for r in self.rooms_map.values():
            if not r.is_private and r.phase == "waiting" and len(r.players) < 4:
                return r
        return self._new_room(self._generate_code(), "", False)

    def _detach_room(self, player: Player) -> None:
        for rid, room in list(self.rooms_map.items()):
            if player in room.players:
                room.players.remove(player)
                if not room.players or (room.phase == "finished" and room.finished_at
                                        and time.time() - room.finished_at > 10):
                    del self.rooms_map[rid]
                else:
                    self._broadcast_room(room)
                break

    def _seat_player(self, room: Room, player: Player) -> bool:
        free = [i for i in range(4) if all(p.seat != i for p in room.players)]
        if not free:
            return False
        player.seat = free[0]
        player.pos = room.maze.starts[player.seat]
        player.ready = False
        player.steps = 0
        player.invalid = 0
        player.progress = 0.0
        player.finished = False
        player.frozen = False
        player.finish_time = None
        player.arrival_order = 0
        player.disconnected_at = None
        player.bot_next_move = 0.0
        room.players.append(player)
        self._broadcast_room(room)
        return True

    def _create_room(self, conn: Connection, msg: Dict[str, Any]) -> None:
        """房主创建房间：code 为空则随机生成 6 位房间码，否则使用自定义房间码。"""
        player = self.connections.get(conn)
        if not player:
            conn.send_json({"type": "error", "message": "请先 login"})
            return
        raw = str(msg.get("code", "")).strip()
        if raw:
            code = self._normalize_code(raw)
            if not self._code_available(code):
                conn.send_json({"type": "error", "message": "房间码需为 4~12 位字母/数字，且不能与进行中的房间重复"})
                return
        else:
            code = self._generate_code()
        self._detach_room(player)
        room = self._new_room(code, player.player_id, True)
        self._seat_player(room, player)
        player.ready = True   # 房主默认已准备，其余玩家准备齐后自动开局
        self._broadcast_room(room)
        if msg.get("vs_bots"):
            for _ in range(4 - len(room.players)):
                self._add_bot(room)
            self._begin_countdown(room, delay=1.0)

    def _join(self, conn: Connection, msg: Dict[str, Any]) -> None:
        player = self.connections.get(conn)
        if not player:
            conn.send_json({"type": "error", "message": "请先 login"})
            return
        code = self._normalize_code(msg.get("code"))
        if code:
            room = next((r for r in self.rooms_map.values()
                         if r.code == code and r.phase == "waiting"), None)
            if not room:
                conn.send_json({"type": "error", "message": f"房间码 {code} 不存在或已开局"})
                return
            self._detach_room(player)
            if not self._seat_player(room, player):
                conn.send_json({"type": "error", "message": "房间已满（最多 4 人）"})
            return
        self._detach_room(player)
        room = self._find_or_create_room(msg.get("room_id"))
        if not self._seat_player(room, player):
            conn.send_json({"type": "error", "message": "房间已满"})
            return
        if msg.get("vs_bots"):
            for _ in range(4 - len(room.players)):
                self._add_bot(room)
            room.players[0].ready = True
            self._begin_countdown(room, delay=1.0)

    def _add_bot(self, room: Room) -> None:
        free = [i for i in range(4) if all(p.seat != i for p in room.players)]
        if not free:
            return
        seat = free[0]
        idx = len([p for p in room.players if p.is_bot]) % len(BOT_NAMES)
        name = BOT_NAMES[idx]
        pid = "bot_" + uuid.uuid4().hex[:8]
        bot = Player(player_id=pid, name=name, token="", seat=seat, is_bot=True,
                     pos=room.maze.starts[seat], ready=True,
                     bot_skill=self.rng.uniform(0.72, 0.96))
        self.sessions[pid] = bot
        room.players.append(bot)

    def _broadcast_room(self, room: Room) -> None:
        payload = room.to_state(self)
        for p in room.players:
            if p.conn and not p.conn.closed:
                p.conn.send_json(payload)

    def _broadcast_state(self, room: Room) -> None:
        payload = room.to_tick()
        for p in room.players:
            if p.conn and not p.conn.closed:
                p.conn.send_json(payload)

    def _ready(self, conn: Connection, msg: Dict[str, Any]) -> None:
        player = self.connections.get(conn)
        if not player:
            return
        room = self._room_of(player)
        if not room or room.phase != "waiting":
            conn.send_json({"type": "error", "message": "当前阶段不可准备"})
            return
        player.ready = bool(msg.get("ready", True))
        self._broadcast_room(room)
        if len(room.players) == 4 and all(p.ready for p in room.players):
            self._begin_countdown(room, delay=3.0)

    def _start(self, conn: Connection, msg: Dict[str, Any]) -> None:
        player = self.connections.get(conn)
        room = self._room_of(player) if player else None
        if not room or room.phase != "waiting":
            conn.send_json({"type": "error", "message": "当前阶段不可开始"})
            return
        if not room.host_id or player.player_id != room.host_id:
            conn.send_json({"type": "error", "message": "只有房主可以开始对局"})
            return
        humans = [p for p in room.players if not p.is_bot]
        if len(room.players) < 2:
            conn.send_json({"type": "error", "message": "至少需要 2 名玩家才能开始"})
            return
        if not all(p.ready for p in humans):
            conn.send_json({"type": "error", "message": "请等待所有玩家准备"})
            return
        self._begin_countdown(room, delay=3.0)

    def _begin_countdown(self, room: Room, delay: float = 3.0) -> None:
        if room.phase != "waiting":
            return
        room.phase = "countdown"
        room.start_at = time.time() + delay
        self._broadcast_room(room)

    def _room_of(self, player: Player) -> Optional[Room]:
        for room in self.rooms_map.values():
            if player in room.players:
                return room
        return None

    def _move(self, conn: Connection, msg: Dict[str, Any]) -> None:
        player = self.connections.get(conn)
        if not player:
            return
        room = self._room_of(player)
        if not room or room.phase != "playing":
            return
        direction = msg.get("dir")
        if direction not in DIRECTIONS:
            player.invalid += 1
            self._broadcast_state(room)
            return
        self._apply_move(room, player, direction)

    def _apply_move(self, room: Room, player: Player, direction: str) -> bool:
        """权威裁决一次移动；终端、浏览器、机器人共用同一函数。"""
        if room.phase != "playing" or player.finished or player.frozen:
            return False
        delta = dir_delta(direction)
        if delta is None:
            player.invalid += 1
            return False
        target = (player.pos[0] + delta[0], player.pos[1] + delta[1])
        if not room.maze.passable(target):
            player.invalid += 1   # 撞墙计入无效移动惩罚
            self._broadcast_state(room)
            return False
        player.pos = target
        player.steps += 1
        d = room.maze.dist[target[0]][target[1]]
        progress = max(0.0, min(1.0, (room.maze.l_min - d) / room.maze.l_min))
        player.progress = max(player.progress, progress)
        if target == room.maze.goal:
            player.finished = True
            player.finish_time = round(time.time() - (room.match_start or time.time()), 3)
            room.arrive_counter += 1
            player.arrival_order = room.arrive_counter
        elif player.steps >= room.step_limit:
            player.frozen = True
        self._broadcast_state(room)
        if all(p.finished or p.frozen for p in room.players):
            self._finish_room(room, "all_done")
        return True

    def _finish_room(self, room: Room, reason: str) -> None:
        if room.phase == "finished":
            return
        room.phase = "finished"
        room.finish_reason = reason
        room.finished_at = time.time()
        entries = []
        for p in room.players:
            entries.append({
                "player_id": p.player_id, "name": p.name, "seat": p.seat,
                "finished": p.finished, "time": p.finish_time,
                "steps": p.steps, "invalid": p.invalid,
                "progress": 1.0 if p.finished else p.progress,
                "arrival_order": p.arrival_order,
            })
        ratings = self.stats.ratings()
        results = settle_match(entries, room.maze.l_min, ratings)
        self.stats.apply_match(results, room.room_id, room.maze.seed, room.maze.l_min)
        scores = [r.to_dict() for r in results]
        scores.sort(key=lambda x: x["rank"])
        payload = {
            "type": "result", "room_id": room.room_id, "code": room.code, "reason": reason,
            "seed": room.maze.seed, "l_min": room.maze.l_min,
            "scores": scores, "leaderboard": self.stats.leaderboard(10),
        }
        room.last_result = payload
        for p in room.players:
            if p.conn and not p.conn.closed:
                p.conn.send_json(payload)
        self._broadcast_room(room)
        print(f"[Server] 房间 {room.room_id} 结算完成 ({reason}) 冠军={scores[0]['name']} "
              f"得分={scores[0]['total_score']}", flush=True)

    def _leave(self, conn: Connection) -> None:
        """玩家主动退出房间（不影响服务端与其他玩家）。"""
        player = self.connections.pop(conn, None)
        if not player:
            return
        if player.conn is conn:
            player.conn = None
        room = self._room_of(player)
        conn.send_json({"type": "left", "message": "已退出房间"})
        conn.close()
        if room:
            room.players.remove(player)
            if room.players:
                self._broadcast_room(room)
            else:
                self.rooms_map.pop(room.room_id, None)

    def _shutdown(self, conn: Connection) -> None:
        """房主主动关闭服务端：广播通知后优雅退出，PID 文件由 main() 清理。"""
        player = self.connections.get(conn)
        room = self._room_of(player) if player else None
        if not room or not room.host_id or player.player_id != room.host_id:
            conn.send_json({"type": "error", "message": "只有房主可以关闭游戏服务"})
            return
        notice = {"type": "server_shutdown", "message": "房主已退出游戏，服务端已关闭"}
        for c in list(self.connections):
            c.send_json(notice)
        print("[Server] 房主请求退出游戏，正在关闭服务...", flush=True)
        # 延迟到当前锁释放后再停止，避免持锁关闭连接造成死锁
        threading.Timer(0.25, self.stop).start()

    def _handle_disconnect(self, conn: Connection, reason: str) -> None:
        with self.lock:
            player = self.connections.pop(conn, None)
            if not player:
                return
            if player.conn is conn:
                player.conn = None
            player.disconnected_at = time.time()
            room = self._room_of(player)
            if room:
                self._broadcast_room(room)
                humans = [p for p in room.players if not p.is_bot]
                if humans and not any(p.conn and not p.conn.closed for p in humans) \
                        and room.phase in ("countdown", "playing"):
                    self._finish_room(room, "all_disconnected")

    # ---------- 定时驱动 ----------
    def _tick_loop(self) -> None:
        while self.running:
            time.sleep(0.1)
            with self.lock:
                now = time.time()
                for rid, room in list(self.rooms_map.items()):
                    if room.phase == "countdown" and room.start_at and now >= room.start_at:
                        room.phase = "playing"
                        room.match_start = now
                        for p in room.players:
                            p.bot_next_move = now + 0.4
                        self._broadcast_room(room)
                        self._broadcast_state(room)
                    elif room.phase == "playing":
                        elapsed = now - (room.match_start or now)
                        if elapsed >= room.time_limit:
                            self._finish_room(room, "timeout")
                            continue
                        for p in room.players:
                            if p.is_bot and not p.finished and not p.frozen and now >= p.bot_next_move:
                                self._bot_move(room, p, now)
                        self._broadcast_state(room)
                    elif room.phase == "finished" and room.finished_at and now - room.finished_at > 15:
                        del self.rooms_map[rid]

    def _bot_move(self, room: Room, bot: Player, now: float) -> None:
        """机器人按 BFS 最短路决策，偶尔随机犹豫/走错，模拟真实对手。"""
        bot.bot_next_move = now + self.rng.uniform(0.13, 0.28)
        if self.rng.random() > bot.bot_skill:
            valid = [d for d in DIRECTIONS
                     if room.maze.passable((bot.pos[0] + dir_delta(d)[0], bot.pos[1] + dir_delta(d)[1]))]
            if valid:
                self._apply_move(room, bot, self.rng.choice(valid))
                return
        nxt = room.maze.next_step_toward_goal(bot.pos)
        if nxt:
            dr, dc = nxt[0] - bot.pos[0], nxt[1] - bot.pos[1]
            direction = {(-1, 0): "up", (1, 0): "down", (0, -1): "left", (0, 1): "right"}[(dr, dc)]
            self._apply_move(room, bot, direction)


def main() -> None:
    import argparse
    import os
    parser = argparse.ArgumentParser(description="四人在线迷宫竞技与排名系统 - 权威服务端")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--rooms", type=int, default=13, help="房间网格边长 (奇数)")
    parser.add_argument("--min-players", type=int, default=4)
    parser.add_argument("--time-limit", type=float, default=120.0)
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--web-dir", default="web")
    parser.add_argument("--pid-file", default=None, help="写入服务端 PID，供一键停止脚本使用")
    args = parser.parse_args()
    server = GameServer(args.host, args.port, args.rooms, args.min_players,
                        args.time_limit, args.data_dir, args.web_dir)
    pid_written = False
    try:
        server.start()
        if args.pid_file:
            os.makedirs(os.path.dirname(os.path.abspath(args.pid_file)), exist_ok=True)
            with open(args.pid_file, "w", encoding="ascii") as f:
                f.write(str(os.getpid()))
            pid_written = True
        while server.running:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[Server] 正在关闭...", flush=True)
    finally:
        server.stop()
        if pid_written:
            try:
                os.remove(args.pid_file)
            except OSError:
                pass


if __name__ == "__main__":
    main()
