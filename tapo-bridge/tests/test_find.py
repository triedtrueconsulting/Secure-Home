import json
import unittest
from unittest import mock

from tapo_bridge import find
from tapo_bridge.discovery import HEADER

CAMERA = {
    "result": {
        "device_type": "SMART.IPCAMERA",
        "device_model": "C425",
        "mac": "b8-fb-b3-00-00-01",
    }
}
PLUG = {"result": {"device_type": "SMART.TAPOPLUG", "device_model": "P100"}}


def packet(answer):
    return bytes(HEADER.size) + json.dumps(answer).encode()


class FindTest(unittest.TestCase):
    def test_reads_only_cameras(self):
        found = {"model": "C425", "id": "B8-FB-B3-00-00-01"}
        self.assertEqual(find.read_answer(packet(CAMERA)), found)
        for other in (packet(PLUG), packet([]), b"", b"\xff" * 40):
            with self.subTest(other[:20]):
                self.assertIsNone(find.read_answer(other))

    def test_lists_each_camera_once_in_order(self):
        waiting = [
            (packet(CAMERA), ("192.168.1.30", 20004)),
            (packet(CAMERA), ("192.168.1.4", 20002)),
            (packet(PLUG), ("192.168.1.5", 20002)),
            (packet(CAMERA), ("192.168.1.30", 20004)),
        ]
        asking = mock.MagicMock()
        asking.recvfrom.side_effect = lambda _size: waiting.pop()
        with (
            mock.patch.object(find.socket, "socket", return_value=asking),
            mock.patch.object(
                find.select, "select", lambda *_: ([asking] if waiting else [], [], [])
            ),
        ):
            found = find.find(["192.168.1.0/29"])
        self.assertEqual(
            [one["address"] for one in found], ["192.168.1.4", "192.168.1.30"]
        )

    def test_asks_every_address_although_most_are_unused(self):
        sent = []

        def new_socket(*_):
            asking = mock.MagicMock()
            waiting = []

            def send(_question, target):
                # Linux keeps the questions to addresses where nobody answers
                if len(waiting) >= 160:
                    raise BlockingIOError
                waiting.append(target)
                sent.append(target)

            asking.sendto.side_effect = send
            return asking

        with (
            mock.patch.object(find.socket, "socket", new_socket),
            mock.patch.object(find.select, "select", lambda *_: ([], [], [])),
        ):
            find.find(["10.42.0.0/24", "192.168.1.0/24"])
        self.assertEqual(len(sent), 2 * 254 * len(find.PORTS) * find.ROUNDS)

    def test_refuses_large_networks(self):
        with self.assertRaises(ValueError):
            find.find(["10.0.0.0/16"])


if __name__ == "__main__":
    unittest.main()
