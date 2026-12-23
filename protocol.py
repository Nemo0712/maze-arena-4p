"""通信协议层：换行分隔 JSON（TCP）+ 最小 RFC6455 WebSocket / HTTP 静态页。

只用标准库 socket / struct / base64 / hashlib / json，实现：
- 终端客户端：TCP 连接，每条消息为一行 JSON（以 \\n 分隔，解决 TCP 粘包/半包）。
- 浏览器客户端：同一端口 HTTP Upgrade 到 WebSocket，传输 JSON 文本帧。
- 浏览器页面：GET / 直接返回 web/index.html，单端口即可同时服务三类客户端。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import threading
from typing import Any, Dict, Optional

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_LINE = 65536
MAX_FRAME = 1 << 20


class ConnectionClosed(Exception):
    pass


class Connection:
    def __init__(self, sock: socket.socket, mode: str = "tcp", first_bytes: bytes = b"") -> None:
        self.sock = sock
        self.mode = mode
        self.buf = bytearray(first_bytes)
        self.send_lock = threading.Lock()
        self.closed = False
        self.last_seen = 0.0
        self.player_id: Optional[str] = None

    def fileno(self) -> int:
        return self.sock.fileno()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def _read_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionClosed()
            self.buf.extend(chunk)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def send_json(self, obj: Dict[str, Any]) -> None:
        if self.closed:
            return
        payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        frame = payload + b"\n" if self.mode == "tcp" else _ws_frame(1, payload)
        with self.send_lock:
            try:
                self.sock.sendall(frame)
            except OSError:
                self.close()

    def recv_json(self) -> Dict[str, Any]:
        """读取一条 JSON 消息；超时抛出 socket.timeout，关闭抛出 ConnectionClosed。"""
        if self.mode == "tcp":
            while True:
                idx = self.buf.find(b"\n")
                if idx >= 0:
                    line = bytes(self.buf[:idx]).strip()
                    del self.buf[:idx + 1]
                    if not line:
                        continue
                    if len(line) > MAX_LINE:
                        return {"type": "error", "message": "消息过长"}
                    return json.loads(line.decode("utf-8"))
                if len(self.buf) > MAX_LINE:
                    self.buf.clear()
                    return {"type": "error", "message": "消息过长"}
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise ConnectionClosed()
                self.buf.extend(chunk)
        else:
            while True:
                b1, b2 = self._read_exact(2)
                opcode = b1 & 0x0F
                masked = bool(b2 & 0x80)
                length = b2 & 0x7F
                if length == 126:
                    length = struct.unpack("!H", self._read_exact(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", self._read_exact(8))[0]
                if length > MAX_FRAME:
                    self.close()
                    raise ConnectionClosed()
                mask = self._read_exact(4) if masked else None
                payload = bytearray(self._read_exact(length))
                if mask:
                    for i in range(length):
                        payload[i] ^= mask[i & 3]
                if opcode == 8:  # close
                    self.close()
                    raise ConnectionClosed()
                if opcode == 9:   # ping -> pong
                    with self.send_lock:
                        self.sock.sendall(_ws_frame(10, bytes(payload)))
                    continue
                if opcode == 10:  # pong
                    continue
                if opcode == 1:   # text
                    return json.loads(payload.decode("utf-8"))
                if opcode == 2:   # binary (也按 JSON 解析)
                    return json.loads(payload.decode("utf-8"))


def _ws_frame(opcode: int, payload: bytes) -> bytes:
    n = len(payload)
    head = bytearray([0x80 | opcode])
    if n < 126:
        head.append(n)
    elif n < 65536:
        head.append(126)
        head.extend(struct.pack("!H", n))
    else:
        head.append(127)
        head.extend(struct.pack("!Q", n))
    return bytes(head) + payload


def _read_http_headers(conn: Connection) -> str:
    while b"\r\n\r\n" not in conn.buf:
        chunk = conn.sock.recv(4096)
        if not chunk:
            raise ConnectionClosed()
        conn.buf.extend(chunk)
    idx = conn.buf.find(b"\r\n\r\n") + 4
    raw = bytes(conn.buf[:idx]).decode("iso-8859-1")
    del conn.buf[:idx]
    return raw


def _http_header_value(headers: str, name: str) -> str:
    for line in headers.split("\r\n"):
        if line.lower().startswith(name.lower() + ":"):
            return line.split(":", 1)[1].strip()
    return ""


def handle_new_connection(sock: socket.socket, web_dir: str) -> Optional[Connection]:
    """首行嗅探：HTTP/WebSocket 走 HTTP 流程，其余按换行分隔 JSON 的 TCP 连接处理。"""
    sock.settimeout(5.0)
    first = b""
    while b"\n" not in first and len(first) < 8192:
        chunk = sock.recv(4096)
        if not chunk:
            sock.close()
            return None
        first += chunk
    line = first.split(b"\n", 1)[0].decode("iso-8859-1").strip()
    parts = line.split(" ")
    is_http = len(parts) >= 3 and parts[0].isalpha() and "HTTP/" in parts[2]
    if is_http:
        conn = Connection(sock, mode="http", first_bytes=first)
        headers = _read_http_headers(conn)
        upgrade = _http_header_value(headers, "Upgrade").lower()
        if upgrade == "websocket":
            key = _http_header_value(headers, "Sec-WebSocket-Key")
            accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
            resp = ("HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n")
            sock.sendall(resp.encode("ascii"))
            sock.settimeout(None)
            conn.mode = "ws"
            conn.last_seen = 0.0
            return conn
        # 普通 HTTP：提供浏览器页面
        try:
            path = line.split(" ")[1] if len(line.split(" ")) > 1 else "/"
            path = path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                body = open(os.path.join(web_dir, "index.html"), "rb").read()
                content_type = "text/html; charset=utf-8"
                status = "200 OK"
            else:
                body = b"Not Found"
                content_type = "text/plain; charset=utf-8"
                status = "404 Not Found"
            resp = (f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n")
            sock.sendall(resp.encode("ascii") + (b"" if parts[0] == "HEAD" else body))
        except OSError:
            pass
        sock.close()
        return None

    sock.settimeout(None)
    return Connection(sock, mode="tcp", first_bytes=first)
