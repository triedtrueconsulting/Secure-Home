"""What type of device a Bluetooth broadcast says it comes from, and which company's.

Only those two are read. A broadcast can also carry a name, which often holds the name of
a person, and that is skipped. The type is what the device claims, so it is a hint.
"""

from collections.abc import Iterator

APPEARANCE, MANUFACTURER = 0x19, 0xFF
SERVICE_DATA = 0x16
SERVICES = (0x02, 0x03, SERVICE_DATA)  # lists of 16-bit services, and data for one
APPLE = 0x004C

# The Bluetooth SIG's list of categories
CATEGORIES = {
    0x01: "Phone",
    0x02: "Computer",
    0x03: "Watch",
    0x04: "Clock",
    0x05: "Display",
    0x06: "Remote control",
    0x07: "Glasses",
    0x08: "Tag",
    0x09: "Key ring",
    0x0A: "Media player",
    0x0C: "Thermometer",
    0x0D: "Heart rate sensor",
    0x0F: "Keyboard, mouse or controller",
    0x10: "Medical device",
    0x11: "Step counter",
    0x12: "Bicycle sensor",
    0x13: "Switch or control panel",
    0x14: "Network device",
    0x15: "Sensor",
    0x16: "Light",
    0x17: "Fan",
    0x18: "Heating or cooling",
    0x19: "Air conditioner",
    0x1B: "Heater",
    0x1C: "Door lock or gate opener",
    0x1D: "Motor",
    0x1E: "Power outlet or battery",
    0x1F: "Light",
    0x21: "Speaker",
    0x22: "Microphone or audio source",
    0x23: "Vehicle",
    0x24: "Household appliance",
    0x25: "Headphones",
    0x26: "Aircraft",
    0x27: "Audio or video equipment",
    0x28: "Screen or projector",
    0x29: "Hearing aid",
    0x2A: "Game console",
    0x33: "Wheelchair or scooter",
    0x51: "Outdoor sports device",
}
SERVICE_TYPES = {
    0xFEED: "Tracker tag",  # Tile
    0xFEEC: "Tracker tag",
    0xFD5A: "Tracker tag",  # Samsung
    0xFCB2: "Tracker tag",  # the shared format of Apple and Google
    0xFEAA: "Beacon",  # Eddystone
    0x1812: "Keyboard, mouse or controller",
    0x180D: "Heart rate sensor or watch",
    0x1814: "Step counter",
    0x1816: "Bicycle sensor",
    0x1818: "Bicycle sensor",
    0x1844: "Headphones or speaker",
    0x184E: "Headphones or speaker",
}
# The first byte of Apple's own data
APPLE_TYPES = {0x02: "Beacon", 0x07: "Headphones", 0x12: "Tracker tag or Apple device"}
APPLE_OTHER = "Apple device"
# Drones broadcast Remote ID as data for this service, after a code of its own.
DRONE_SERVICE, DRONE_CODE = 0xFFFA, 0x0D


def device_type(data: bytes) -> str | None:
    guesses = [
        guess for kind, content in _fields(data) if (guess := _type(kind, content))
    ]
    # What the device calls itself is more exact than what it is using.
    return min(guesses)[1] if guesses else None


def company(data: bytes) -> int | None:
    """The number of the company whose data this is, usually the maker."""
    for kind, content in _fields(data):
        if kind == MANUFACTURER and len(content) > 2:
            number = int.from_bytes(content[:2], "little")
            # Anyone may build a beacon in Apple's format.
            beacon = APPLE_TYPES.get(content[2]) == "Beacon"
            return None if number == APPLE and beacon else number
    return None


def _fields(data: bytes) -> Iterator[tuple[int, bytes]]:
    """`data` is a row of fields: length, kind, content."""
    place = 0
    while place + 1 < len(data) and data[place]:
        yield data[place + 1], data[place + 2 : place + 1 + data[place]]
        place += 1 + data[place]


def _type(kind: int, content: bytes) -> tuple[int, str] | None:
    """A type, and how exact it is. 0 is the best."""
    if kind == APPEARANCE and len(content) == 2:
        name = CATEGORIES.get(int.from_bytes(content, "little") >> 6)
        return (0, name) if name else None
    if kind == MANUFACTURER and len(content) > 2:
        if int.from_bytes(content[:2], "little") == APPLE:
            name = APPLE_TYPES.get(content[2])
            return (1, name) if name else (3, APPLE_OTHER)
    if kind in SERVICES:
        listed = content[:2] if kind == SERVICE_DATA else content
        for at in range(0, len(listed) - 1, 2):
            service = int.from_bytes(listed[at : at + 2], "little")
            if service in SERVICE_TYPES:
                return 2, SERVICE_TYPES[service]
        if kind == SERVICE_DATA and len(content) > 2:
            if (service, content[2]) == (DRONE_SERVICE, DRONE_CODE):
                return 0, "Drone"
    return None
