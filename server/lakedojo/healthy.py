"""Tells Docker whether LakeDojo answers. A file, because Podman cuts a command with spaces into pieces."""

from urllib.request import urlopen

urlopen("http://127.0.0.1:8080/healthz", timeout=10)
