import numpy as np


def trim_mean(values: np.ndarray, share: float, axis: int = 0) -> np.ndarray:
    """The mean without the largest and smallest values, as in SciPy."""
    if axis != 0:
        raise NotImplementedError
    count = len(values)
    cut = int(share * count)
    return np.partition(values, (cut, count - cut - 1), axis=0)[cut : count - cut].mean(
        axis=0
    )
