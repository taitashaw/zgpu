#!/usr/bin/env bash
# The full test set: 131 scenes, 183 pictures, RTL against the Python model.
# Every scene runs twice: with simple bus timing, and with address and data arriving apart.
# Exit code 0 only if every pixel and every counter is the same.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
JOBS=${JOBS:-$(nproc)}
rm -rf build/model_out build/rtl_out build/rtl_stagger_out
mkdir -p build/model_out build/rtl_out build/rtl_stagger_out
python3 scenes/gen_scenes.py > /dev/null
make -s -C sim > /dev/null
python3 model/zgpu_model.py --all scenes/out build/model_out > /dev/null
scenes() { find scenes/out -name '*.scene' -printf '%f\n' | sed 's/\.scene$//' | sort; }
echo "simple bus timing:"
scenes | xargs -P "$JOBS" -I{} sim/obj_dir/Vzgpu_axi scenes/out/{}.scene build/rtl_out/{} > /dev/null
python3 model/compare.py --dir build/model_out build/rtl_out --quiet
echo "staggered bus timing:"
scenes | xargs -P "$JOBS" -I{} sim/obj_dir/Vzgpu_axi scenes/out/{}.scene build/rtl_stagger_out/{} --axi-stagger > /dev/null
python3 model/compare.py --dir build/model_out build/rtl_stagger_out --quiet
