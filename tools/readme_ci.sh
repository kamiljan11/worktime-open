#!/usr/bin/env bash
# Run the README blocks marked "<!-- ci: readme-linux -->", in order, on a clean Ubuntu.
# Usage: tools/readme_ci.sh <checkout to clone instead of the GitHub address>
set -euo pipefail
repo="$(cd "$1" && pwd)"
script="$(mktemp)"
awk '/^<!-- ci: readme-linux -->$/ {want=1; next}
     want && /^```/ {if (inside) {inside=0; want=0} else inside=1; next}
     inside' "$repo/README.md" >"$script"
[[ -s "$script" ]] || { echo "no marked blocks in README.md" >&2; exit 1; }
sed -i "s|https://github.com/kamiljan11/worktime-open.git|$repo|" "$script"
export DEBIAN_FRONTEND=noninteractive
cd "$HOME"
bash -exuo pipefail "$script"
