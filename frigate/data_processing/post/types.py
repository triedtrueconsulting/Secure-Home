from typing import Annotated, Any, Literal, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

UNKNOWN_NAMES = {"", "unknown", "none", "null", "n/a", "na", "unclear", "not visible"}

ObservationItem = Annotated[str, StringConstraints(min_length=20, max_length=200)]


class ReviewMetadata(BaseModel):
    model_config = ConfigDict(extra="ignore", protected_namespaces=())

    observations: list[ObservationItem] = Field(
        ...,
        min_length=3,
        max_length=8,
        description="Enumerate the significant observations across all frames, in chronological order.",
    )
    scene: str = Field(
        min_length=150,
        max_length=600,
        description="A chronological narrative of what happens from start to finish, drawing directly from the items in observations.",
    )
    title: str = Field(
        max_length=80,
        description="Title for the activity.",
    )
    shortSummary: str = Field(
        min_length=70,
        max_length=140,
        description="A brief summary for the activity.",
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence in the analysis as a decimal between 0.0 and 1.0, where 0.0 means no confidence and 1.0 means complete confidence. Express ONLY as a decimal.",
    )
    potential_threat_level: int = Field(
        ge=0,
        le=2,
        description="Threat level: 0 = normal, 1 = suspicious, 2 = critical threat.",
    )
    other_concerns: list[str] | None = Field(
        default=None,
        description="Other concerns highlighted by the user that are observed.",
    )
    time: str | None = Field(default=None, description="Time of activity.")


class VehicleMetadata(BaseModel):
    """What the vision model reports about one vehicle."""

    model_config = ConfigDict(extra="ignore", protected_namespaces=())

    color: Literal[
        "black",
        "white",
        "silver",
        "gray",
        "red",
        "blue",
        "green",
        "brown",
        "tan",
        "gold",
        "yellow",
        "orange",
        "purple",
        "unknown",
    ] = Field(description="Main body color.")
    type: Literal[
        "pickup",
        "suv",
        "sedan",
        "hatchback",
        "van",
        "box_truck",
        "flatbed_truck",
        "semi_truck",
        "motorcycle",
        "atv",
        "tractor",
        "bus",
        "other",
        "unknown",
    ] = Field(description="Body type.")
    make: str = Field(description="Manufacturer, or unknown.")
    model: str = Field(description="Model name without year or trim, or unknown.")
    trailer: Literal["none", "livestock", "other", "unknown"] = Field(
        description="What the vehicle is towing."
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence in the make and model as a decimal between 0.0 and 1.0.",
    )

    @field_validator("color", "type", "trailer", mode="before")
    @classmethod
    def normalize_choice(cls, value: Any, info: Any) -> Any:
        """Accept different casing, and treat an answer off the list as unknown."""
        if not isinstance(value, str):
            return "unknown"

        value = value.strip().lower().replace(" ", "_").replace("grey", "gray")
        choices = get_args(cls.model_fields[info.field_name].annotation)
        return value if value in choices else "unknown"

    @field_validator("make", "model", mode="before")
    @classmethod
    def normalize_name(cls, value: Any) -> str:
        """Collapse whitespace, limit the length, and unify ways to say unknown."""
        name = " ".join(str(value or "").split())[:40]
        return "unknown" if name.lower() in UNKNOWN_NAMES else name

    @field_validator("confidence", mode="before")
    @classmethod
    def normalize_confidence(cls, value: Any) -> Any:
        """Accept a percentage, such as 85 instead of 0.85."""
        if isinstance(value, (int, float)) and 1 < value <= 100:
            return value / 100

        return value
