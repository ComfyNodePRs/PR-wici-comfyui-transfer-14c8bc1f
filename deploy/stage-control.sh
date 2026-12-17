#!/bin/bash
# Image provisioning only. Leave existing pairings and active services alone.
set -euo pipefail
umask 077
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
root="$HOME/wici-fusion"
lab="${1:?Path to reviewed bootstrap runtime/voice-lab}"
dest="$root/runtime"
mkdir -p "$dest"
[[ ! -e "$dest/comfy-control" && ! -e "$dest/voice-lab" ]] || {
  echo "Existing runtime detected. Refusing to overwrite." >&2
  exit 1
}
stage=$(mktemp -d "$dest/.prepare.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
mkdir -p "$stage/comfy-control/deploy" "$stage/voice-lab"
cp "$here"/{wici-comfy.service,comfy_control.py} "$stage/comfy-control/deploy/"
cp "$here"/../{__init__.py,outbox.py,uploads.py,upload_api.py} "$stage/comfy-control/"
cp -R "$here/../web" "$stage/comfy-control/"
cp "$lab"/{start-box-comfy.sh,managed_comfy.py,comfy_cpu_stats.py,scheduler_env.sh,app_backend.py,request_control.py} "$stage/voice-lab/"
mv "$stage/voice-lab" "$dest/"
mv "$stage/comfy-control" "$dest/"
