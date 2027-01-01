from enum import Enum


class ModelStatusTypesEnum(str, Enum):
    downloaded = "downloaded"
    error = "error"


class TrackedObjectUpdateTypesEnum(str, Enum):
    face = "face"
    lpr = "lpr"
