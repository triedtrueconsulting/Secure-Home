import asyncio
import json
import socket
import unittest
from unittest import mock

from secure_home import windows_pipe
from secure_home.windows_pipe import (
    CREDIT,
    DATA,
    END,
    OPEN,
    OPENED,
    PART,
    PING,
    PONG,
    RESET,
    UDP,
    Card,
    Pipe,
    make_packet,
    read_packet,
)

HERE, CAMERA, SERVER = (
    socket.inet_aton(one) for one in ("198.18.255.1", "192.168.1.60", "172.17.32.1")
)


class PipeTest(unittest.IsolatedAsyncioTestCase):
    """The app's side is played by a plain socket."""

    async def asyncSetUp(self):
        self.engine = await asyncio.start_server(self.answer, "127.0.0.1", 0)
        self.addAsyncCleanup(self.stop, self.engine)
        place = self.engine.sockets[0].getsockname()
        ours, theirs = socket.socketpair()
        self.reader, self.writer = await asyncio.open_connection(sock=ours)
        self.pipe = Pipe(
            *await asyncio.open_connection(sock=theirs), {b"control": place}
        )
        self.running = asyncio.ensure_future(self.pipe.run())

    async def stop(self, server):
        self.writer.close()
        await self.running
        server.close()

    async def answer(self, reader, writer):
        """Gives everything back once it is complete."""
        writer.write(await reader.read())
        await writer.drain()
        writer.close()

    def send(self, number, kind, content=b""):
        self.writer.write(PART.pack(number, kind, len(content)) + content)

    async def take(self):
        async with asyncio.timeout(5):
            head = PART.unpack(await self.reader.readexactly(PART.size))
            return head[0], head[1], await self.reader.readexactly(head[2])

    async def test_a_place_can_be_opened_and_gives_all_of_the_answer(self):
        self.send(3, OPEN, b'{"place": "control"}')
        self.assertEqual(await self.take(), (3, OPENED, b""))
        size = windows_pipe.WINDOW * 2
        sent = got = 0
        while sent < size:
            self.send(3, DATA, b"x" * 65536)
            sent += 65536
        self.send(3, END)
        while True:
            _, kind, content = await self.take()
            if kind == END:
                break
            if kind == DATA:
                got += len(content)
                self.send(3, CREDIT, len(content).to_bytes(4))
        self.assertEqual(got, size)

    async def test_it_waits_until_the_app_has_used_what_came(self):
        self.send(3, OPEN, b'{"place": "control"}')
        for _ in range(40):
            self.send(3, DATA, b"x" * 65536)
        self.send(3, END)
        got = 0
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(1):
                while True:
                    _, kind, content = await self.take()
                    got += len(content) if kind == DATA else 0
        self.assertEqual(got, windows_pipe.WINDOW)

    async def test_other_places_are_refused(self):
        self.send(3, OPEN, b'{"place": "ssh"}')
        self.assertEqual(await self.take(), (3, RESET, b""))
        self.send(5, PING)
        self.assertEqual(await self.take(), (5, PONG, b""))

    async def catch(self):
        """A connection from in here to a camera, as the firewall hands it over."""
        self.enterContext(
            mock.patch.object(
                windows_pipe, "original_target", lambda _: ("192.168.1.60", 443)
            )
        )
        server = await asyncio.start_server(self.pipe.leave, "127.0.0.1", 0)
        self.addCleanup(server.close)
        there = await asyncio.open_connection(*server.sockets[0].getsockname())
        number, kind, content = await self.take()
        self.assertEqual(kind, OPEN)
        self.assertEqual(json.loads(content), {"host": "192.168.1.60", "port": 443})
        return number, *there

    async def test_what_goes_out_is_opened_by_the_app(self):
        number, reader, writer = await self.catch()
        writer.write(b"hello")
        self.assertEqual(await self.take(), (number, DATA, b"hello"))
        self.send(number, DATA, b"camera")
        self.send(number, END)
        self.assertEqual(await reader.read(), b"camera")
        writer.close()

    async def test_a_refused_connection_is_an_error_and_not_an_empty_answer(self):
        number, reader, writer = await self.catch()
        self.send(number, RESET)
        with self.assertRaises(ConnectionResetError):
            await reader.read()
        writer.close()


class CardTest(unittest.TestCase):
    def setUp(self):
        self.sent, self.written = [], []
        self.pipe = mock.Mock()
        self.pipe.number.side_effect = [2, 4, 6]
        self.pipe.send_soon = lambda *part: self.sent.append(part)
        self.card = Card(self.pipe, 99)
        write = mock.patch.object(
            windows_pipe.os, "write", lambda _, packet: self.written.append(packet)
        )
        self.enterContext(write)

    def test_a_question_to_a_camera_and_its_answer(self):
        self.card.asked(make_packet(HERE, 5000, CAMERA, 20004, b"asleep?"))
        port = (20004).to_bytes(2)
        self.assertEqual(self.sent, [(2, UDP, CAMERA + port + b"asleep?")])
        self.card.answered(2, CAMERA + port + b"yes")
        self.assertEqual(
            read_packet(self.written[0]), (CAMERA, 20004, HERE, 5000, b"yes")
        )

    def test_one_sender_keeps_its_number(self):
        for last in (60, 61):
            target = socket.inet_aton(f"192.168.1.{last}")
            self.card.asked(make_packet(HERE, 5000, target, 20004, b"?"))
        self.assertEqual([part[0] for part in self.sent], [2, 2])

    def test_names_are_asked_of_windows_and_answered_as_the_server(self):
        self.card.asked(make_packet(HERE, 5000, SERVER, 53, b"ghcr.io?"))
        nobody = bytes(4) + (53).to_bytes(2)
        self.assertEqual(self.sent, [(2, UDP, nobody + b"ghcr.io?")])
        self.card.answered(2, nobody + b"140.82.112.34")
        self.assertEqual(read_packet(self.written[0])[0], SERVER)

    def test_everything_else_is_left_alone(self):
        packet = make_packet(HERE, 1, CAMERA, 2, b"x")
        piece = packet[:6] + b"\x20\x00" + packet[8:]
        tcp = packet[:9] + b"\x06" + packet[10:]
        group = make_packet(HERE, 1, socket.inet_aton("239.255.255.250"), 1900, b"x")
        for one in (piece, tcp, group, b"", packet[:20]):
            self.card.asked(one)
        self.card.answered(77, b"nobody asked")
        self.assertEqual((self.sent, self.written), ([], []))
