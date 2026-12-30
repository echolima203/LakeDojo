"""Writes the compose file for images that are built already: python3 ready_compose.py 0.2.0 > compose.yml

It is compose.yml with each "build" replaced by the image of that version. Someone who installs LakeDojo with
it needs only that one file.
"""

import re
import sys
from pathlib import Path

IMAGES = "ghcr.io/echolima203/lakedojo-"
NAMES = {"notebooks": "notebooks-${LAKEDOJO_NOTEBOOKS:-rust}", "apps": "apps", "app": "app"}


def ready(text: str, version: str) -> str:
    # A "build" on one line, or with its settings on the lines below it.
    parts = re.split(r"^    build:(.*\n(?:      .*\n)*)", text, flags=re.M)
    made = parts[0]
    for build, rest in zip(parts[1::2], parts[2::2], strict=True):
        name = NAMES[re.search(r"target: (\w+)", build)[1]]
        made += f"    image: {IMAGES}{name}:${{LAKEDOJO_VERSION:-{version}}}\n{rest}"
    if len(parts) != 2 * len(NAMES) + 1:
        raise SystemExit("compose.yml has other builds than this knows.")
    return made


if __name__ == "__main__":
    print(ready(Path(__file__).with_name("compose.yml").read_text(), sys.argv[1]), end="")
