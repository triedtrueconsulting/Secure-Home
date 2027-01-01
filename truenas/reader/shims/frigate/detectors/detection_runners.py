"""Runs a model on one core of the processor, and never on more."""

from typing import Any

import numpy as np
import onnxruntime


class BaseModelRunner:
    def __init__(self, path: str) -> None:
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        # Without this, memory that one large picture needed is never given back.
        options.enable_cpu_mem_arena = False
        options.log_severity_level = 3  # errors only
        self.session = onnxruntime.InferenceSession(
            path, options, providers=["CPUExecutionProvider"]
        )

    def get_input_names(self) -> list[str]:
        return [one.name for one in self.session.get_inputs()]

    def run(self, inputs: dict[str, Any]) -> list[np.ndarray]:
        return self.session.run(None, inputs)


def get_optimized_runner(path: str, device: str, model_type: str) -> BaseModelRunner:
    return BaseModelRunner(path)
