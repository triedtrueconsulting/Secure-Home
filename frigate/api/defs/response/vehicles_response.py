from typing import Literal

from pydantic import BaseModel


class VehicleResponse(BaseModel):
    id: str
    camera: str
    label: str
    start_time: float
    end_time: float | None
    status: Literal["known", "unfamiliar", "no_plate"]
    known_name: str | None
    plate: str | None
    plate_score: float | None
    color: str | None
    make: str | None
    model: str | None
    type: str | None
    trailer: str | None
    confidence: float | None
    infrared: bool | None
    has_snapshot: bool
    has_clip: bool
    retain_indefinitely: bool
