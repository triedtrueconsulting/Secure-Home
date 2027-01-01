"""A second way between the Windows app and this system, for when the network is blocked.

Windows gives this system a small network of its own. A VPN or a firewall on the PC can
block it, and then neither the app nor the internet nor the cameras can be reached. The app
then starts this program and talks to it through its input and output, which no firewall sees:

- The app opens the places in windows_link.py through it, like through the door there.
- Every connection from in here to somewhere else is caught and made by the app instead, and
  so is everything sent over UDP, which is how names are looked up and cameras are asked.

What goes through is a row of parts: a number that says which connection it belongs to, a
kind, a length and the content. windows/app/src/pipe.js is the other side.
"""

import asyncio
import contextlib
import fcntl
import ipaddress
import json
import logging
import os
import socket
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

from .windows_link import PLACES

logger = logging.getLogger(__name__)

PART = struct.Struct(">IBI")
OPEN, DATA, END, RESET, CREDIT, UDP, PING, PONG, OPENED = range(1, 10)
CHUNK = 64 * 1024
# How much one connection may send before the other side has used it. A slow reader must
# not hold up the others.
WINDOW = 1024 * 1024
PORT = 18792
TABLE = "18790"
CARD = "sh-app"
# From a range that no home network uses (RFC 2544)
CARD_ADDRESS = "198.18.255.1"
ORIGINAL_TARGET = 80  # SO_ORIGINAL_DST
NAMES_PORT = 53
FLOW_SECONDS = 120

RULES = """table ip secure_home_app
delete table ip secure_home_app
table ip secure_home_app {{
  chain output {{
    type nat hook output priority -110; policy accept;
    oifname {{ "eth0", "{card}" }} meta l4proto tcp dnat to 127.0.0.1:{port}
  }}
  chain prerouting {{
    type nat hook prerouting priority -110; policy accept;
    iifname != {{ "eth0", "{card}" }} fib daddr type != local fib daddr oifname {{ "eth0", "{card}" }} meta l4proto tcp dnat to {card_address}:{port}
  }}
}}
"""
NO_RULES = "table ip secure_home_app\ndelete table ip secure_home_app\n"


class Stream:
    """One connection through the pipe."""

    def __init__(self, pipe: "Pipe", number: int) -> None:
        self.pipe, self.number = pipe, number
        self.credit = WINDOW
        self.more = asyncio.Event()
        self.opened = asyncio.Event()
        # What came in. None is the end.
        self.inbox: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.gone = False

    async def send(self, data: bytes) -> None:
        while data:
            while self.credit <= 0 and not self.gone:
                self.more.clear()
                await self.more.wait()
            if self.gone:
                raise ConnectionResetError
            part, data = data[: self.credit], data[self.credit :]
            self.credit -= len(part)
            await self.pipe.send(self.number, DATA, part)

    def break_off(self) -> None:
        self.gone = True
        self.more.set()
        self.opened.set()
        self.inbox.put_nowait(None)


class Pipe:
    def __init__(
        self,
        source: asyncio.StreamReader,
        target: asyncio.StreamWriter,
        places: dict[bytes, tuple[str, int]] | None = None,
    ) -> None:
        self._source, self._target = source, target
        self._places = places or PLACES
        self._streams: dict[int, Stream] = {}
        self._next = 2  # the app's own are odd
        self._tasks: set[asyncio.Task[None]] = set()
        self.on_udp: Callable[[int, bytes], None] = lambda number, content: None

    def number(self) -> int:
        self._next += 2
        return self._next

    async def send(self, number: int, kind: int, content: bytes = b"") -> None:
        self._target.write(PART.pack(number, kind, len(content)) + content)
        await self._target.drain()

    def send_soon(self, number: int, kind: int, content: bytes = b"") -> None:
        """Without waiting. Only for what may be lost, or is tiny."""
        self._target.write(PART.pack(number, kind, len(content)) + content)

    def _start(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def run(self) -> None:
        """Take in parts until the app is gone."""
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                head = await self._source.readexactly(PART.size)
                number, kind, length = PART.unpack(head)
                self._take(number, kind, await self._source.readexactly(length))
        for stream in list(self._streams.values()):
            stream.break_off()

    def _take(self, number: int, kind: int, content: bytes) -> None:
        if kind == PING:
            self.send_soon(number, PONG)
        elif kind == UDP:
            self.on_udp(number, content)
        elif kind == OPEN:
            stream = self._streams[number] = Stream(self, number)
            self._start(self._enter(stream, json.loads(content)))
        elif stream := self._streams.get(number):
            if kind == DATA:
                stream.inbox.put_nowait(content)
            elif kind == END:
                stream.inbox.put_nowait(None)
            elif kind == CREDIT:
                stream.credit += int.from_bytes(content)
                stream.more.set()
            elif kind == OPENED:
                stream.opened.set()
            elif kind == RESET:
                stream.break_off()

    async def _enter(self, stream: Stream, wanted: dict[str, Any]) -> None:
        """The app opens one of the places in here."""
        place = self._places.get(str(wanted.get("place")).encode())
        try:
            if place is None:
                raise ConnectionRefusedError
            reader, writer = await asyncio.open_connection(*place)
        except OSError:
            await self._close(stream)
            return
        await self.send(stream.number, OPENED)
        await self._join(stream, reader, writer)

    async def leave(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Something in here wanted to connect to somewhere else. The app does it."""
        taken = writer.get_extra_info("socket")
        host, port = original_target(taken)
        if (host, port) == taken.getsockname()[:2]:
            writer.close()  # it asked for this program itself
            return
        number = self.number()
        stream = self._streams[number] = Stream(self, number)
        wanted = {"host": host, "port": port}
        await self.send(stream.number, OPEN, json.dumps(wanted).encode())
        await self._join(stream, reader, writer)

    async def _join(
        self,
        stream: Stream,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        async def out() -> None:
            while data := await reader.read(CHUNK):
                await stream.send(data)
            await self.send(stream.number, END)

        async def into() -> None:
            while (data := await stream.inbox.get()) is not None:
                writer.write(data)
                await writer.drain()
                self.send_soon(stream.number, CREDIT, len(data).to_bytes(4))
            if stream.gone:
                raise ConnectionResetError
            if writer.can_write_eof():
                writer.write_eof()

        both = [asyncio.ensure_future(work()) for work in (out, into)]
        try:
            await asyncio.gather(*both)
        except OSError:
            # Whoever waits must notice that this did not end as it should.
            with contextlib.suppress(OSError, AttributeError):
                writer.get_extra_info("socket").setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                )
            writer.transport.abort()
            await self._close(stream)
        finally:
            for one in both:
                one.cancel()
            writer.close()
            # Without a reset: the app may still be using the last of it.
            self._streams.pop(stream.number, None)

    async def _close(self, stream: Stream) -> None:
        self._streams.pop(stream.number, None)
        if not stream.gone:
            stream.gone = True
            with contextlib.suppress(OSError):
                await self.send(stream.number, RESET)


def original_target(connection: socket.socket) -> tuple[str, int]:
    data = connection.getsockopt(socket.SOL_IP, ORIGINAL_TARGET, 16)
    return socket.inet_ntoa(data[4:8]), int.from_bytes(data[2:4])


# UDP


def read_packet(packet: bytes) -> tuple[bytes, int, bytes, int, bytes] | None:
    """Source, its port, target, its port and content, or None if it is not whole UDP."""
    if len(packet) < 28 or packet[0] >> 4 != 4 or packet[9] != socket.IPPROTO_UDP:
        return None
    if int.from_bytes(packet[6:8]) & 0x3FFF:  # only a piece
        return None
    start = (packet[0] & 15) * 4
    source_port, target_port, length = struct.unpack_from(">HHH", packet, start)
    content = packet[start + 8 : start + length]
    return packet[12:16], source_port, packet[16:20], target_port, content


def make_packet(
    source: bytes, source_port: int, target: bytes, target_port: int, content: bytes
) -> bytes:
    size = 28 + len(content)
    head = struct.pack(
        ">BBHHHBBH4s4s", 0x45, 0, size, 0, 0x4000, 64, 17, 0, source, target
    )
    total = sum(struct.unpack(">10H", head))
    while total > 0xFFFF:
        total = (total & 0xFFFF) + (total >> 16)
    head = head[:10] + (total ^ 0xFFFF).to_bytes(2) + head[12:]
    # A checksum of 0 means that there is none, which is allowed for UDP.
    return head + struct.pack(">HHHH", source_port, target_port, size - 20, 0) + content


class Card:
    """A network card that this program plays. Everything sent over UDP comes to it."""

    def __init__(self, pipe: Pipe, card: int) -> None:
        self._pipe, self._card = pipe, card
        # The number of each sender, and back. Names are looked up by Windows, whatever
        # server was asked, so that server is kept to answer in its name.
        self._numbers: dict[tuple[bytes, int, bytes | None], int] = {}
        self._flows: dict[int, tuple[bytes, int, bytes | None, float]] = {}
        pipe.on_udp = self.answered

    def readable(self) -> None:
        with contextlib.suppress(BlockingIOError):
            self.asked(os.read(self._card, 65535))

    def asked(self, packet: bytes) -> None:
        parts = read_packet(packet)
        if parts is None:
            return
        source, source_port, target, target_port, content = parts
        address = ipaddress.IPv4Address(target)
        if address.is_multicast or target == b"\xff\xff\xff\xff":
            return
        server = target if target_port == NAMES_PORT else None
        key = (source, source_port, server)
        if key not in self._numbers:
            self._tidy()
            self._numbers[key] = self._pipe.number()
        number = self._numbers[key]
        self._flows[number] = (*key, time.monotonic())
        # Address 0.0.0.0 is whoever knows names for Windows.
        to = bytes(4) if server else target
        self._pipe.send_soon(number, UDP, to + target_port.to_bytes(2) + content)

    def answered(self, number: int, content: bytes) -> None:
        if number not in self._flows or len(content) < 6:
            return
        source, source_port, server, _ = self._flows[number]
        packet = make_packet(
            server or content[:4],
            int.from_bytes(content[4:6]),
            source,
            source_port,
            content[6:],
        )
        with contextlib.suppress(OSError):  # too long, or the card is gone
            os.write(self._card, packet)

    def _tidy(self) -> None:
        old = time.monotonic() - FLOW_SECONDS
        for number, (*key, used) in list(self._flows.items()):
            if used < old:
                del self._flows[number]
                self._numbers.pop(tuple(key), None)


# Catching what goes out


def _ip(*words: str, check: bool = True) -> str:
    done = subprocess.run(["ip", *words], capture_output=True, text=True, check=check)
    return done.stdout


def make_card() -> int:
    """The card disappears by itself when this program ends."""
    card = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
    # IFF_TUN | IFF_NO_PI, with TUNSETIFF
    fcntl.ioctl(card, 0x400454CA, struct.pack("16sH14x", CARD.encode(), 0x1001))
    _ip("addr", "add", f"{CARD_ADDRESS}/32", "dev", CARD)
    _ip("link", "set", CARD, "mtu", "1500", "up")
    with open(f"/proc/sys/net/ipv4/conf/{CARD}/rp_filter", "w") as setting:
        setting.write("2")
    return card


def _nft(rules: str) -> None:
    subprocess.run(["nft", "-f", "-"], input=rules, text=True, check=True)


def catch() -> None:
    """Send what would leave through Windows' network to this program."""
    release()
    if not _ip("route", "show", "default").strip():
        _ip("route", "add", "default", "dev", CARD)
    _ip("route", "replace", "default", "dev", CARD, "table", TABLE)
    # The name server is in Windows' network. Containers have networks of their own,
    # which are left alone.
    for line in _ip("-4", "route", "show", "dev", "eth0", check=False).splitlines():
        network = line.split()[0]
        if network != "default":
            udp = ("rule", "add", "pref", "90", "to", network, "ipproto", "udp")
            _ip(*udp, "lookup", TABLE)
    known = ("rule", "add", "pref", "100", "ipproto", "udp", "lookup", "main")
    _ip(*known, "suppress_prefixlength", "0")
    _ip("rule", "add", "pref", "110", "ipproto", "udp", "lookup", TABLE)
    _nft(RULES.format(card=CARD, card_address=CARD_ADDRESS, port=PORT))


def release() -> None:
    for number in ("90", "100", "110"):
        while not subprocess.run(
            ["ip", "rule", "del", "pref", number], capture_output=True, check=False
        ).returncode:
            pass
    _nft(NO_RULES)


async def main_loop() -> None:
    loop = asyncio.get_running_loop()
    source = asyncio.StreamReader(limit=WINDOW)
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(source), sys.stdin.buffer
    )
    transport, protocol = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, sys.stdout.buffer
    )
    pipe = Pipe(source, asyncio.StreamWriter(transport, protocol, None, loop))
    server = await asyncio.start_server(pipe.leave, "0.0.0.0", PORT, backlog=256)
    async with server:
        try:
            card = make_card()
            loop.add_reader(card, Card(pipe, card).readable)
            catch()
        except (OSError, subprocess.SubprocessError) as error:
            # The dashboard can still be opened, and shows that the cameras are missing.
            logger.warning("What goes out can't be caught: %s", error)
        try:
            await pipe.run()
        finally:
            release()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    with contextlib.suppress(KeyboardInterrupt, BrokenPipeError):
        asyncio.run(main_loop())


if __name__ == "__main__":
    main()
