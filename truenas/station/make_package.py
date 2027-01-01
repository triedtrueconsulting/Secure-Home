"""Pack the camera program that the TrueNAS app downloads.

    python3 truenas/station/make_package.py folder

Writes <hash>.tar.xz. The app's text names this hash, so only this exact file is ever
used. Put it into station/ on the branch `downloads`, and leave the older ones there:
apps that are already installed may still ask for theirs.
"""

import hashlib
import io
import lzma
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).parent
REPO = HERE.parent.parent
ADDRESS = "https://github.com/triedtrueconsulting/secure-home/raw/refs/heads/downloads/station"


def contents() -> dict[str, Path]:
    found = {
        "supervise.py": HERE / "supervise.py",
        "requirements.txt": HERE / "requirements.txt",
    }
    folders = {
        "tools": HERE / "tools",
        "secure_home": REPO / "usb-os/secure_home",
        "tapo_bridge": REPO / "tapo-bridge/tapo_bridge",
    }
    for name, folder in folders.items():
        for path in folder.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                found[f"{name}/{path.relative_to(folder).as_posix()}"] = path
    return dict(sorted(found.items()))


def pack(contents: dict[str, Path]) -> bytes:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as file:
        for name, path in contents.items():
            data = path.read_bytes()
            # Nothing but the name and the content, so the same code gives the same file
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(data), 0o644
            file.addfile(entry, io.BytesIO(data))
    return lzma.compress(packed.getvalue(), preset=9 | lzma.PRESET_EXTREME)


def package() -> bytes:
    return pack(contents())


def name_and_address(data: bytes) -> tuple[str, str]:
    sha256 = hashlib.sha256(data).hexdigest()
    return sha256, f"{ADDRESS}/{sha256[:16]}.tar.xz"


if __name__ == "__main__":
    data = package()
    out = Path(sys.argv[1]) / f"{name_and_address(data)[0][:16]}.tar.xz"
    out.write_bytes(data)
    print(out)
