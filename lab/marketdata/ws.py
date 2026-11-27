"""A small stdlib websocket client (RFC 6455) for keyless public market-data streams, read-only.

The web service is stdlib-only, so this is the whole client the liquidation recorder (``lab.marketdata.liquidations``)
needs: one TLS connection (``wss://`` only, certificates verified), the HTTP upgrade with its ``Sec-WebSocket-Accept``
check, masked text frames out, unmasked frames in (text, ping answered with pong, pong, close, fragmented messages
joined). No extension (no permessage-deflate), no subprotocol, no header beyond the handshake's: nothing here
authenticates, signs or sends an order.

Memory is bounded: a frame or a joined message over ``max_message`` bytes ends the connection (``WsError``), and the
receive buffer never holds more than one such message plus a frame header and one read. ``recv(timeout)`` returns one
text message, or None when none completed within ``timeout`` (a partial frame stays buffered for the next call), so
the caller can send its pings on time.
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct
import time
from urllib.parse import urlsplit

GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'  # RFC 6455 section 1.3
MAX_MESSAGE = 1 << 20  # bytes: the largest frame or joined message accepted (liquidation pushes are well under 10 kB)
MAX_HEADER = 16384     # bytes: the largest handshake response accepted
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class WsError(Exception):
    """The websocket failed: a refused or malformed handshake, a protocol violation, an oversized message, the
    server's close or the socket's end. The recorder writes its text as the session's ``down`` reason."""


def accept_for(key: str) -> str:
    """The ``Sec-WebSocket-Accept`` a server must answer to ``key``."""
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def frame(opcode: int, payload: bytes, mask: bytes | None = None) -> bytes:
    """One final frame, masked as a client's must be (RFC 6455 5.3); ``mask=b''`` builds an unmasked server frame
    (tests only)."""
    mask = os.urandom(4) if mask is None else mask
    bit = 0x80 if mask else 0
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([bit | n])
    elif n < 1 << 16:
        head += bytes([bit | 126]) + struct.pack('!H', n)
    else:
        head += bytes([bit | 127]) + struct.pack('!Q', n)
    body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload)) if mask else payload
    return head + mask + body


def parse_frame(buf: bytearray, max_message: int = MAX_MESSAGE):
    """``(fin, opcode, payload, used)`` for the first complete frame in ``buf``, or None while it is incomplete.
    A masked frame (a server must not mask), reserved bits or a frame over ``max_message`` raise ``WsError``."""
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    if b0 & 0x70:
        raise WsError('WsError: reserved bits set (no extension was negotiated)')
    if b1 & 0x80:
        raise WsError('WsError: the server sent a masked frame')
    n, at = b1 & 0x7F, 2
    if n == 126:
        if len(buf) < 4:
            return None
        n, at = struct.unpack('!H', bytes(buf[2:4]))[0], 4
    elif n == 127:
        if len(buf) < 10:
            return None
        n, at = struct.unpack('!Q', bytes(buf[2:10]))[0], 10
    if n > max_message:
        raise WsError(f'WsError: a frame of {n} bytes is over the {max_message}-byte limit')
    if len(buf) < at + n:
        return None
    return bool(b0 & 0x80), b0 & 0x0F, bytes(buf[at:at + n]), at + n


class Conn:
    """One client connection over a connected socket. ``last_rx``: ``time.monotonic()`` of the last frame received
    (any kind, pongs included), the caller's liveness basis."""

    def __init__(self, sock, max_message: int = MAX_MESSAGE):
        self.sock, self.max_message = sock, max_message
        self.buf = bytearray()
        self.parts: list[bytes] = []  # a fragmented message's frames so far
        self.parts_len = 0
        self.last_rx = time.monotonic()
        self.closed = False

    def send_text(self, text: str) -> None:
        self._send(OP_TEXT, text.encode())

    def _send(self, opcode: int, payload: bytes) -> None:
        try:
            self.sock.sendall(frame(opcode, payload))
        except OSError as e:
            raise WsError(f'WsError: send failed: {type(e).__name__}: {e}') from e

    def recv(self, timeout: float) -> str | None:
        """The next text message, or None when none completed within ``timeout`` seconds."""
        deadline = time.monotonic() + timeout
        while True:
            got = self._message()
            if got is not None:
                return got
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            try:
                self.sock.settimeout(left)
                chunk = self.sock.recv(65536)
            except (socket.timeout, TimeoutError):
                return None
            except ssl.SSLWantReadError:
                continue
            except OSError as e:
                raise WsError(f'WsError: receive failed: {type(e).__name__}: {e}') from e
            if not chunk:
                raise WsError('WsError: the server closed the socket')
            self.buf += chunk

    def _message(self) -> str | None:
        """Consume whole frames from the buffer: answer pings, return the first complete text message."""
        while True:
            got = parse_frame(self.buf, self.max_message)
            if got is None:
                return None
            fin, op, payload, used = got
            del self.buf[:used]
            self.last_rx = time.monotonic()
            if op == OP_PING:
                self._send(OP_PONG, payload)
            elif op == OP_PONG:
                continue
            elif op == OP_CLOSE:
                code = struct.unpack('!H', payload[:2])[0] if len(payload) >= 2 else None
                reason = payload[2:].decode('utf-8', 'replace')[:120]
                self.close()
                raise WsError(f'WsError: the server closed the connection (code {code}{": " + reason if reason else ""})')
            elif op in (OP_TEXT, OP_BINARY, OP_CONT):
                if op != OP_CONT and self.parts:
                    raise WsError('WsError: a new message began inside a fragmented one')
                if op == OP_CONT and not self.parts:
                    raise WsError('WsError: a continuation frame with no message to continue')
                self.parts.append(payload)
                self.parts_len += len(payload)
                if self.parts_len > self.max_message:
                    raise WsError(f'WsError: a message over the {self.max_message}-byte limit')
                if fin:
                    data, self.parts, self.parts_len = b''.join(self.parts), [], 0
                    return data.decode('utf-8', 'replace')
            else:
                raise WsError(f'WsError: unknown opcode {op}')

    def close(self) -> None:
        """Send a normal close (1000) and close the socket; never raises, a second call does nothing."""
        if self.closed:
            return
        self.closed = True
        try:
            self.sock.sendall(frame(OP_CLOSE, struct.pack('!H', 1000)))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def handshake(sock, host: str, path: str, key: str | None = None) -> bytes:
    """Send the upgrade request on ``sock`` and check the server's 101 and ``Sec-WebSocket-Accept``. Returns the
    bytes the server sent after its headers (the start of the first frame, if any)."""
    key = key or base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f'GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                  f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n'
                  'User-Agent: research-desk-marketdata\r\n\r\n').encode())
    raw = b''
    while b'\r\n\r\n' not in raw:
        chunk = sock.recv(4096)
        if not chunk:
            raise WsError('WsError: the server closed the socket during the handshake')
        raw += chunk
        if len(raw) > MAX_HEADER:
            raise WsError('WsError: handshake response over the header limit')
    head, rest = raw.split(b'\r\n\r\n', 1)
    lines = head.decode('latin-1').split('\r\n')
    status = lines[0].split(' ', 2)
    if len(status) < 2 or status[1] != '101':
        raise WsError(f'WsError: handshake refused: {lines[0][:120]}')
    headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(':') for line in lines[1:])}
    if headers.get('sec-websocket-accept') != accept_for(key):
        raise WsError('WsError: handshake answered a wrong Sec-WebSocket-Accept')
    if headers.get('sec-websocket-extensions'):
        raise WsError('WsError: the server chose an extension that was not offered')
    return rest


def connect(url: str, timeout: float = 10.0, max_message: int = MAX_MESSAGE) -> Conn:
    """A connected ``Conn`` to ``wss://host[:port]/path`` (TLS verified), or ``WsError``."""
    parts = urlsplit(url)
    if parts.scheme != 'wss' or not parts.hostname:
        raise WsError(f'WsError: only wss:// URLs are supported, not {url!r}')
    host, port = parts.hostname, parts.port or 443
    path = (parts.path or '/') + (f'?{parts.query}' if parts.query else '')
    sock = None
    try:
        sock = ssl.create_default_context().wrap_socket(socket.create_connection((host, port), timeout=timeout),
                                                        server_hostname=host)
        sock.settimeout(timeout)
        rest = handshake(sock, host if port == 443 else f'{host}:{port}', path)
    except (WsError, OSError) as e:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if isinstance(e, WsError):
            raise
        raise WsError(f'WsError: connect to {host} failed: {type(e).__name__}: {e}') from e
    conn = Conn(sock, max_message)
    conn.buf += rest
    return conn
