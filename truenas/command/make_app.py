"""Write the text of the TrueNAS app: command center, tunnel and clip copies.

    python3 truenas/command/make_app.py [output-file]

The programs are part of the text, so installing the app is one paste and nothing has to
be copied to the NAS. TrueNAS refuses a message of more than 64 KB, which is why they
are packed.
"""

import base64
import io
import lzma
import sys
import textwrap
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "station"))
sys.path.insert(0, str(HERE.parent / "reader"))
import make_package  # noqa: E402
import make_reader  # noqa: E402

MAIN = "import importlib, os\n\nimportlib.import_module(os.environ['RUN']).main()\n"


# Shorter than base64. Without the characters that mean something to Compose, JSON or a
# program that fills in texts: $ " \\ { }
INSTEAD = bytes.maketrans(b"${}", b",.:")


def pack(contents: dict[str, bytes]) -> str:
    """A zip file that Python can run, compressed as a whole to make it smaller."""
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_STORED) as file:
        for name, content in contents.items():
            # Always the same time, so that the same code gives the same text
            file.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), content)
    small = lzma.compress(packed.getvalue(), preset=9 | lzma.PRESET_EXTREME)
    return base64.b85encode(small).translate(INSTEAD).decode()


def fill(app: Path, packed: str) -> str:
    text = []
    for line in app.read_text().splitlines():
        if line.strip() == "@PROGRAM@":
            indent = line[: line.index("@")]
            text += [f"{indent}{part}" for part in textwrap.wrap(packed, 160)]
        else:
            text.append(line)
    return "\n".join(text) + "\n"


def app_text() -> str:
    paths = [*HERE.glob("*.py"), *HERE.glob("web/*")]
    contents = {
        path.relative_to(HERE).as_posix(): path.read_bytes()
        for path in sorted(paths)
        if path.name != "make_app.py"
    }
    contents["receiver.py"] = (HERE.parent / "copies/receiver.py").read_bytes()
    text = fill(HERE / "app.yaml", pack({"__main__.py": MAIN.encode()} | contents))
    sha256, address = make_package.name_and_address(make_package.package())
    text = text.replace("@PACKAGE@", address).replace("@SHA256@", sha256)
    sha256, address = make_package.name_and_address(make_reader.package())
    return text.replace("@READER@", address).replace("@READER_SHA256@", sha256)


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "secure-home.yaml")
    out.write_text(app_text())
    print(out)
