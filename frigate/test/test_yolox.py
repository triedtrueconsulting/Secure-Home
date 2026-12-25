"""Reading the output of YOLOX models."""

import unittest

import numpy as np

from frigate.util.model import post_process_yolox

PERSON, CAR = 0, 2


class TestYoloxOutput(unittest.TestCase):
    def setUp(self) -> None:
        # One grid cell of 8 pixels for every row, all at the top left corner
        self.output = np.zeros((1, 40, 85), np.float32)
        self.grids = np.zeros((1, 40, 2), np.float32)
        self.strides = np.full((1, 40, 1), 8, np.float32)

    def place(self, row: int, label: int, x: float, y: float, score: float) -> None:
        self.output[0, row, :4] = [x / 8, y / 8, np.log(10), np.log(20)]
        self.output[0, row, 4] = 1
        self.output[0, row, 5 + label] = score

    def read(self) -> np.ndarray:
        found = post_process_yolox(self.output, 640, 640, self.grids, self.strides)
        return found[found[:, 1] > 0]

    def test_copies_of_a_vehicle_do_not_hide_a_person(self) -> None:
        for row in range(30):
            self.place(row, CAR, 300 + row % 3, 300, 0.95)
        self.place(35, PERSON, 500, 300, 0.6)
        found = self.read()
        self.assertEqual(sorted(found[:, 0]), [PERSON, CAR])

    def test_boxes_are_fractions_of_the_picture(self) -> None:
        self.place(0, PERSON, 320, 160, 0.8)
        label, score, *box = self.read()[0]
        self.assertEqual(label, PERSON)
        self.assertAlmostEqual(score, 0.8, places=5)
        # 80 wide and 160 high, as top, left, bottom, right
        np.testing.assert_allclose(box, [0.125, 0.4375, 0.375, 0.5625], atol=1e-5)

    def test_weak_boxes_are_left_out(self) -> None:
        self.place(0, PERSON, 320, 160, 0.2)
        self.assertEqual(len(self.read()), 0)


if __name__ == "__main__":
    unittest.main()
