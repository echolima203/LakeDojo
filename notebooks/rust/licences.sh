#!/bin/sh
# Copies the licence texts of all crates in this registry to a folder: licences.sh <registry> <folder>
# A crate without a text gets the line of its Cargo.toml that names its licence.
set -eu
for crate in "$1"/src/*/*/; do
  to="$2/$(basename "$crate")"
  mkdir -p "$to"
  find "$crate" -maxdepth 2 -type f \( -iname 'licen[sc]e*' -o -iname 'copying*' -o -iname 'notice*' -o -iname 'unlicense*' \) \
    ! -name '*.rs' -exec cp {} "$to" \;
  grep -E '^(license|authors|repository)' "$crate/Cargo.toml" > "$to/Cargo.txt" || true
  if [ -z "$(ls -A "$to" | grep -v Cargo.txt)" ] && ! grep -q '^license ' "$to/Cargo.txt"; then
    echo "$to has no licence" >&2
    exit 1
  fi
done
