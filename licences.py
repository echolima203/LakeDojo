"""Lists what is in an image, with the licence of each part and where its text is. The Dockerfile runs it.

An image that others download has to carry these texts. Most packages bring their own. This makes one list
of them in /licenses, and adds the text where a package only names its licence.
"""

import subprocess
from importlib import metadata
from pathlib import Path

HERE = Path("/licenses")
WORDS = ("LICEN", "COPYING", "NOTICE")
COMMON = Path("/usr/share/common-licenses")
EXTENSIONS = ("httpfs", "avro", "iceberg", "azure")


def licence_of(info) -> str:
    named = [one.split("::")[-1].strip() for one in info.get_all("Classifier") or [] if "License ::" in one]
    first_line = (info.get("License") or "").strip().split("\n")[0][:80]
    return info.get("License-Expression") or ", ".join(named) or first_line


def python_packages() -> list[str]:
    lines = []
    for package in sorted(metadata.distributions(), key=lambda one: one.metadata["Name"].lower()):
        info = package.metadata
        name, licence = f"{info['Name']} {package.version}", licence_of(info)
        texts = [
            str(package.locate_file(file).resolve())
            for file in package.files or []
            if any(word in file.name.upper() for word in WORDS) and not file.name.endswith((".py", ".pyc"))
        ]
        if not licence:
            raise SystemExit(f"{name} doesn't say what its licence is. Look it up, and add it here.")
        if not texts:
            texts = [str(COMMON / "Apache-2.0")] if "Apache" in licence else []
            if not texts:
                raise SystemExit(f"{name} ({licence}) has no licence text. Add it here.")
        lines += [f"{name}: {licence}", *(f"    {text}" for text in sorted(set(texts)))]
    return lines


def system_packages() -> list[str]:
    form = "${binary:Package} ${Version} (source: ${source:Package} ${source:Version})\n"
    listed = subprocess.run(["dpkg-query", "-W", "-f", form], capture_output=True, text=True, check=True)
    return listed.stdout.splitlines()


def main() -> None:
    parts = [
        "What is in this image besides LakeDojo itself, whose own licence is in LICENSE and NOTICE here.",
        "\n\nPython packages, from https://pypi.org. Python itself: /usr/local/lib/python3.13/LICENSE.txt\n",
        *python_packages(),
    ]
    if Path("/app/duckdb_extensions").exists():
        parts.append("\n\nExtensions of DuckDB, MIT, as DuckDB above. Their source:\n")
        parts += [f"https://github.com/duckdb/duckdb-{name}" for name in EXTENSIONS]
    if Path("/app/web/licenses.md").exists():
        parts.append("\n\nPackages in the web pages: /app/web/licenses.md")
    if Path("/opt/rust/licenses").exists():
        parts.append("\n\nThe Rust compiler and the crates: one folder each in /opt/rust/licenses\n")
        parts += sorted(folder.name for folder in Path("/opt/rust/licenses").iterdir())
        parts.append(
            "\nA folder with only Cargo.txt is of a crate that brings no text. Cargo.txt has its licence and "
            "authors:\nMIT, or Apache 2.0, which is in /usr/share/common-licenses/Apache-2.0"
        )
    parts.append(
        "\n\nDebian packages, unchanged. The licence of each is in /usr/share/doc/<package>/copyright, and "
        "the source\nof each version is at https://snapshot.debian.org/package/<source>/<version>/\n"
    )
    parts += system_packages()
    (HERE / "PACKAGES.txt").write_text("\n".join(parts) + "\n")


if __name__ == "__main__":
    main()
