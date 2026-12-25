"""Write the text of the TrueNAS app that keeps copies of the clips.

    python3 truenas/copies/make_app.py [output-file]

The receiver is part of the text, so installing the app is one paste and nothing has
to be copied to the NAS.
"""

import sys
from pathlib import Path

HERE = Path(__file__).parent


def app_text() -> str:
    # In this kind of file, "$$" stands for one "$".
    code = (HERE / "receiver.py").read_text().replace("$", "$$")
    lines = (HERE / "app.yaml").read_text().splitlines()
    text = []
    for line in lines:
        if line.strip() == "@RECEIVER@":
            indent = line[: line.index("@")]
            text += [f"{indent}{each}".rstrip() for each in code.splitlines()]
        else:
            text.append(line)
    return "\n".join(text) + "\n"


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "secure-home-copies.yaml")
    out.write_text(app_text())
    print(out)
