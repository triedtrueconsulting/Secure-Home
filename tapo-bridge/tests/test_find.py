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
        asking.__enter__.return_value = asking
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

    def test_refuses_large_networks(self):
        with self.assertRaises(ValueError):
            find.find(["10.0.0.0/16"])


if __name__ == "__main__":
    unittest.main()
