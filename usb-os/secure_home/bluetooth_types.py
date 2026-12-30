"""What type of device a Bluetooth broadcast says it comes from.

Only the type is read. A broadcast can also carry a name, which often holds the name of
a person, and that is skipped. The type is what the device claims, so it is a hint.
"""

APPEARANCE, MANUFACTURER = 0x19, 0xFF
SERVICES = (0x02, 0x03, 0x16)  # lists of 16-bit services, and data for one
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
    0x11: "Step counter",
    0x12: "Bicycle sensor",
    0x15: "Sensor",
    0x21: "Speaker",
    0x25: "Headphones",
}
SERVICE_TYPES = {
    0xFEED: "Tracker tag",  # Tile
    0xFEEC: "Tracker tag",
    0xFD5A: "Tracker tag",  # Samsung
    0xFCB2: "Tracker tag",  # the shared format of Apple and Google
    0xFEAA: "Beacon",  # Eddystone
}
# The first byte of Apple's own data
APPLE_TYPES = {0x02: "Beacon", 0x07: "Headphones", 0x12: "Tracker tag or Apple device"}
APPLE_OTHER = "Apple device"


def device_type(data: bytes) -> str | None:
    """`data` is a row of fields: length, kind, content."""
    guesses = {}
    place = 0
    while place + 1 < len(data) and data[place]:
        kind = data[place + 1]
        content = data[place + 2 : place + 1 + data[place]]
        place += 1 + data[place]
        guess = _field(kind, content)
        if guess:
            guesses.setdefault(kind == APPEARANCE, guess)
    # What the device calls itself is more exact than what it is using.
    return guesses.get(True) or guesses.get(False)


def _field(kind: int, content: bytes) -> str | None:
    if kind == APPEARANCE and len(content) == 2:
        return CATEGORIES.get(int.from_bytes(content, "little") >> 6)
    if kind == MANUFACTURER and len(content) > 2:
        if int.from_bytes(content[:2], "little") == APPLE:
            return APPLE_TYPES.get(content[2], APPLE_OTHER)
    if kind in SERVICES:
        listed = content[:2] if kind == 0x16 else content
        for at in range(0, len(listed) - 1, 2):
            service = int.from_bytes(listed[at : at + 2], "little")
            if service in SERVICE_TYPES:
                return SERVICE_TYPES[service]
    return None
