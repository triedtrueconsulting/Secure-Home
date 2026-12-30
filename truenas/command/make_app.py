"""Write the text of the TrueNAS app with the command center.

    python3 truenas/command/make_app.py [output-file]

The program is part of the text, so installing the app is one paste and nothing has to
be copied to the NAS. TrueNAS refuses a message of more than 64 KB, which is why the
program is packed.
"""

import base64
import io
import sys
import textwrap
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
FILES = {"__main__.py": "import center\n\ncenter.main()\n"}


def program() -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as file:
        contents = {name: text.encode() for name, text in FILES.items()}
        for path in sorted([*HERE.glob("*.py"), *HERE.glob("web/*")]):
            if path.name == "make_app.py":
                continue
            contents[path.relative_to(HERE).as_posix()] = path.read_bytes()
        for name, content in contents.items():
            # Always the same time, so that the same code gives the same text
            entry = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            file.writestr(entry, content)
    return packed.getvalue()


def app_text() -> str:
    lines = (HERE / "app.yaml").read_text().splitlines()
    text = []
    for line in lines:
        if line.strip() == "@PROGRAM@":
            indent = line[: line.index("@")]
            packed = base64.b64encode(program()).decode()
            text += [f"{indent}{part}" for part in textwrap.wrap(packed, 160)]
        else:
            text.append(line)
    return "\n".join(text) + "\n"


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "secure-home-command-center.yaml")
    out.write_text(app_text())
    print(out)
