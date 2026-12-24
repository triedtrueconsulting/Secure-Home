"""Vehicle log APIs."""

import csv
import io
import logging
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from frigate.api.auth import allow_any_authenticated, get_allowed_cameras_for_filter
from frigate.api.defs.query.vehicles_query_parameters import (
    VehiclesExportQueryParams,
    VehiclesQueryParams,
)
from frigate.api.defs.response.vehicles_response import VehicleResponse
from frigate.api.defs.tags import Tags
from frigate.config import FrigateConfig
from frigate.models import Event
from frigate.util.vehicle import match_known_plate

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.vehicles])

CSV_COLUMNS = [
    "time",
    "camera",
    "status",
    "known_name",
    "plate",
    "plate_score",
    "color",
    "make",
    "model",
    "type",
    "trailer",
    "confidence",
    "infrared",
    "id",
]


def _to_vehicle(event: Event, config: FrigateConfig) -> dict[str, Any]:
    """Build a vehicle log entry from an event."""
    data: dict[str, Any] = event.data
    details: dict[str, Any] = data.get("vehicle") or {}
    plate = data.get("recognized_license_plate")
    known_name = None

    if plate:
        known_plates = config.lpr.known_plates or {}
        known_name = match_known_plate(plate, known_plates, config.lpr.match_distance)

        # the name was matched when the vehicle passed, even if a later and
        # better reading of the plate is slightly different
        if known_name is None and event.sub_label in known_plates:
            known_name = event.sub_label

    def known(key: str) -> str | None:
        value = details.get(key)
        return None if value == "unknown" else value

    return {
        "id": event.id,
        "camera": event.camera,
        "label": event.label,
        "start_time": event.start_time,
        "end_time": event.end_time,
        "status": "known" if known_name else "unfamiliar" if plate else "no_plate",
        "known_name": known_name,
        "plate": plate,
        "plate_score": data.get("recognized_license_plate_score"),
        "color": known("color"),
        "make": known("make"),
        "model": known("model"),
        "type": known("type"),
        "trailer": known("trailer"),
        "confidence": details.get("confidence"),
        "infrared": details.get("infrared"),
        "has_snapshot": event.has_snapshot,
        "has_clip": event.has_clip,
        "retain_indefinitely": event.retain_indefinitely,
    }


def _matches_search(vehicle: dict[str, Any], search: str) -> bool:
    """Return whether every word of the search is found in the entry."""
    text = " ".join(
        str(vehicle[key]).replace("_", " ")
        for key in ("plate", "known_name", "color", "make", "model", "type")
        if vehicle[key]
    ).lower()
    # plates are often typed with a different use of spaces and dashes
    compact = "".join(c for c in text if c.isalnum())
    return all(
        word in text or ("".join(c for c in word if c.isalnum()) or word) in compact
        for word in search.lower().split()
    )


def _find_vehicles(
    config: FrigateConfig,
    params: VehiclesQueryParams | VehiclesExportQueryParams,
    allowed_cameras: list[str],
) -> Iterator[dict[str, Any]]:
    """Yield matching vehicle log entries, newest first."""
    cameras = {
        name
        for name in allowed_cameras
        if name in config.cameras and config.cameras[name].vehicle_recognition.enabled
    }

    if params.cameras != "all":
        cameras &= set(params.cameras.split(","))

    # dedicated plate cameras log the plate itself instead of a vehicle
    labels = [*config.vehicle_recognition.objects, "license_plate"]
    clauses = [Event.camera << list(cameras), Event.label << labels]

    if params.after is not None:
        clauses.append(Event.start_time > params.after)

    if params.before is not None:
        clauses.append(Event.start_time < params.before)

    events = (
        Event.select(
            Event.id,
            Event.camera,
            Event.label,
            Event.sub_label,
            Event.zones,
            Event.start_time,
            Event.end_time,
            Event.has_clip,
            Event.has_snapshot,
            Event.retain_indefinitely,
            Event.data,
        )
        .where(*clauses)
        .order_by(Event.start_time.desc())
    )

    for event in events.iterator():
        required_zones = config.cameras[event.camera].vehicle_recognition.required_zones

        # dedicated plate cameras do not track zones
        if (
            required_zones
            and event.data.get("type") == "object"
            and not set(event.zones) & set(required_zones)
        ):
            continue

        vehicle = _to_vehicle(event, config)

        if params.status not in ("all", vehicle["status"]):
            continue

        if params.search and not _matches_search(vehicle, params.search):
            continue

        yield vehicle


@router.get(
    "/vehicles",
    response_model=list[VehicleResponse],
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get the vehicle log",
    description="Returns vehicles seen by cameras with vehicle recognition enabled, newest first.",
)
def get_vehicles(
    request: Request,
    params: VehiclesQueryParams = Depends(),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    vehicles: list[dict[str, Any]] = []

    for vehicle in _find_vehicles(request.app.frigate_config, params, allowed_cameras):
        vehicles.append(vehicle)

        if len(vehicles) >= params.limit:
            break

    return JSONResponse(content=vehicles)


def _csv_cell(value: Any) -> Any:
    """Stop spreadsheet programs from running text as a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return f"'{value}"

    return "" if value is None else value


@router.get(
    "/vehicles/export.csv",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Download the vehicle log",
    description="Returns the matching vehicle log entries as a CSV file.",
)
def export_vehicles(
    request: Request,
    params: VehiclesExportQueryParams = Depends(),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        timezone = ZoneInfo(params.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return JSONResponse(
            content={"success": False, "message": "Unknown timezone"},
            status_code=400,
        )

    output = io.StringIO()
    writer = csv.DictWriter(output, CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()

    for vehicle in _find_vehicles(request.app.frigate_config, params, allowed_cameras):
        vehicle["time"] = datetime.fromtimestamp(
            vehicle["start_time"], timezone
        ).isoformat(timespec="seconds")
        writer.writerow({k: _csv_cell(v) for k, v in vehicle.items()})

    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="vehicle-log.csv"'},
    )
