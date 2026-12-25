#!/usr/bin/env bash
# run_scene.sh <scene_file> <out_prefix> [extra testbench args]
# Builds the Verilator model if needed and runs one scene file (SPEC section 6).
# Writes <out_prefix>_<n>.fb and <out_prefix>_<n>.json for each RUN line.
# Set ZGPU_TRACE=<file.fst> to use the trace build and write an FST waveform.
set -euo pipefail
if [ "$#" -lt 2 ]; then
  echo "usage: $0 <scene_file> <out_prefix> [args]" >&2
  exit 1
fi
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
scene="$1"
prefix="$2"
shift 2
mkdir -p "$(dirname "$prefix")"
if [ -n "${ZGPU_TRACE:-}" ]; then
  make -s -C "$here" TRACE=1 >/dev/null
  exec "$here/obj_dir_trace/Vzgpu_axi" "$scene" "$prefix" --trace "$ZGPU_TRACE" "$@"
else
  make -s -C "$here" >/dev/null
  exec "$here/obj_dir/Vzgpu_axi" "$scene" "$prefix" "$@"
fi
