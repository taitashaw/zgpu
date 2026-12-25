#!/usr/bin/env bash
# Build the zgpu ZCU104 bitstream: build_bd.tcl in Vivado batch mode.
#
#   build.sh [RTL_DIR] [OUT_DIR]
#     RTL_DIR  default <repo>/rtl          (holds zgpu_axi.v and its inner modules)
#     OUT_DIR  default <repo>/build/zcu104 (project, reports, .bit, .xsa, SUMMARY.txt, build.log)
#   Environment: JOBS (default 4), VIVADO (path to vivado), ZGPU_SYNTH_STRATEGY, ZGPU_IMPL_STRATEGY.
# Exit code: 0 pass, 2 bitstream written but timing not met, anything else a flow failure.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
RTL=$(realpath -m "${1:-$ROOT/rtl}")
OUT=$(realpath -m "${2:-$ROOT/build/zcu104}")
JOBS=${JOBS:-4}
VIVADO=${VIVADO:-$(command -v vivado || true)}

if [ -z "$VIVADO" ] || [ ! -x "$VIVADO" ]; then
  echo "build.sh: Vivado not found. Put it on PATH or set VIVADO=/path/to/vivado" >&2
  exit 1
fi
if [ ! -f "$RTL/zgpu_axi.v" ]; then
  echo "build.sh: $RTL/zgpu_axi.v not found (SPEC.md section 5: the top is zgpu_axi.v)" >&2
  exit 1
fi
mkdir -p "$OUT"
LOG="$OUT/build.log"

{
  echo "build.sh start $(date '+%Y-%m-%d %H:%M:%S %Z')"
  echo "rtl_dir   $RTL"
  echo "out_dir   $OUT"
  echo "jobs      $JOBS"
  echo "vivado    $VIVADO"
} | tee "$LOG"

# Vivado writes .Xil and other scratch files into the working directory
cd "$OUT"
set +e
"$VIVADO" -mode batch -nojournal -nolog \
  -source "$HERE/build_bd.tcl" -tclargs "$RTL" "$OUT" "$JOBS" < /dev/null 2>&1 | tee -a "$LOG"
rc=${PIPESTATUS[0]}
set -e

{
  echo "build.sh end $(date '+%Y-%m-%d %H:%M:%S %Z') rc=$rc"
  case $rc in
    0) echo "build.sh: PASS. Bitstream $OUT/zgpu_zcu104.bit, summary $OUT/SUMMARY.txt" ;;
    2) echo "build.sh: bitstream written but TIMING NOT MET. See $OUT/reports/timing_summary.rpt" ;;
    *) echo "build.sh: FAILED (rc $rc). See $LOG and $OUT/vivado/zgpu_zcu104.runs/*/runme.log" ;;
  esac
} | tee -a "$LOG"
exit "$rc"
