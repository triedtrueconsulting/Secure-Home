"""Runs inside Frigate's container: is the graphics card right, and quicker?

This is separate from Frigate, because a bad driver can crash the program that uses it.
"""

import statistics
import sys
import time

import numpy as np

from frigate.detectors.detection_runners import get_optimized_runner

MODEL = "/secure-home-models/yolox_s.onnx"
TIMES = 20
# Of the certainty between 0 and 1
MOST_DIFFERENCE = 0.05


def try_out(device: str, picture: np.ndarray, times: int) -> tuple[object, float]:
    runner = get_optimized_runner(MODEL, device, model_type="yolox")
    # A card that fails is replaced by the processor without an error.
    if device != "CPU" and runner.ort.get_providers()[0] != "CUDAExecutionProvider":
        sys.exit("The card could not be opened")
    name = runner.get_input_names()[0]
    runner.run({name: picture})  # the first one is always slow
    took = []
    for _ in range(times):
        start = time.perf_counter()
        found = runner.run({name: picture})[0]
        took.append(1000 * (time.perf_counter() - start))
    return found, statistics.median(took)


def main() -> None:
    picture = np.random.default_rng(1).uniform(0, 255, (1, 3, 640, 640))
    picture = picture.astype(np.float32)
    found, card = try_out("AUTO", picture, TIMES)
    expected, processor = try_out("CPU", picture, 3)
    # Everything after the first four numbers of each box is a certainty.
    difference = np.abs(found[..., 4:] - expected[..., 4:]).max()
    if not difference < MOST_DIFFERENCE:  # also catches "not a number"
        sys.exit(f"The card gives wrong results: {difference:.3f} off")
    if card >= processor:
        sys.exit(f"The card is slower: {card:.0f} ms, processor {processor:.0f} ms")
    print(
        f"The graphics card works: {card:.0f} ms a picture, processor {processor:.0f}"
    )


if __name__ == "__main__":
    main()
