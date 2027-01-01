"""Pack the plate and face reader that the TrueNAS app downloads.

    python3 truenas/reader/make_reader.py folder

Writes <hash>.tar.xz. Put it into station/ on the branch `downloads`, beside the camera
program, and leave the older ones there. See ../station/make_package.py.
"""

import sys
from pathlib import Path

HERE = Path(__file__).parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE.parent / "station"))
from make_package import name_and_address, pack  # noqa: E402

# Frigate's own code, unchanged
REAL = [
    "const.py",
    "data_processing/common/face/model.py",
    "data_processing/common/license_plate/mixin.py",
    "data_processing/common/license_plate/model.py",
    "data_processing/real_time/api.py",
    "data_processing/real_time/face.py",
    "data_processing/real_time/license_plate.py",
    "embeddings/onnx/base_embedding.py",
    "embeddings/onnx/face_embedding.py",
    "embeddings/onnx/lpr_embedding.py",
    "embeddings/types.py",
    "util/image.py",
    "util/vehicle.py",
]


def contents() -> dict[str, Path]:
    found = {
        name: HERE / name
        for name in ("read.py", "find.py", "models.json", "requirements.txt")
    }
    for path in (HERE / "shims").rglob("*.py"):
        found[path.relative_to(HERE / "shims").as_posix()] = path
    for name in REAL:
        found[f"frigate/{name}"] = REPO / "frigate" / name
    return dict(sorted(found.items()))


def package() -> bytes:
    return pack(contents())


if __name__ == "__main__":
    data = package()
    out = Path(sys.argv[1]) / f"{name_and_address(data)[0][:16]}.tar.xz"
    out.write_bytes(data)
    print(out)
