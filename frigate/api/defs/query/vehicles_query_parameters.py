from typing import Literal

from pydantic import BaseModel, Field


class VehiclesQueryParams(BaseModel):
    cameras: str = "all"
    after: float | None = None
    before: float | None = None
    status: Literal["all", "known", "unfamiliar", "no_plate"] = "all"
    search: str = Field(
        default="",
        max_length=100,
        description="Text to find in the plate, known name, color, make, model, or type.",
    )
    limit: int = Field(default=50, ge=1, le=1000)


class VehiclesExportQueryParams(BaseModel):
    cameras: str = "all"
    after: float | None = None
    before: float | None = None
    status: Literal["all", "known", "unfamiliar", "no_plate"] = "all"
    search: str = Field(default="", max_length=100)
    timezone: str = "utc"
