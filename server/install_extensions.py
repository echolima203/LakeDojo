"""Download the DuckDB extensions LakeDojo needs. DuckDB checks their signatures.

DuckDB's own INSTALL uses plain HTTP, which many company networks block.
"""

import gzip
import os
import sys
import tempfile
import urllib.request
from pathlib import Path

import duckdb

folder = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("LAKEDOJO_DUCKDB_EXTENSIONS")
con = duckdb.connect(config={"extension_directory": folder} if folder else {})
platform = con.execute("PRAGMA platform").fetchone()[0]
for name in ("httpfs", "avro", "iceberg", "azure"):
    url = f"https://extensions.duckdb.org/v{duckdb.__version__}/{platform}/{name}.duckdb_extension.gz"
    # The download site refuses requests that carry Python's default name.
    request = urllib.request.Request(url, headers={"User-Agent": "lakedojo-installer"})
    with tempfile.TemporaryDirectory() as temp, urllib.request.urlopen(request, timeout=120) as reply:
        file = Path(temp) / f"{name}.duckdb_extension"
        file.write_bytes(gzip.decompress(reply.read()))
        con.execute(f"INSTALL '{file}'")
    con.execute(f"LOAD {name}")
    print("installed", name)
