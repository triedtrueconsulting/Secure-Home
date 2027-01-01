from typing import Any

DataProcessorMetrics = Any


class DataProcessorModelRunner:
    def __init__(self, requestor: Any, device: str = "CPU", model_size: str = "small"):
        self.requestor = requestor
        self.device = device
        self.model_size = model_size
