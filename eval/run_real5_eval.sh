#!/usr/bin/env bash
# Score one Real5-OmniDocBench scenario with the OmniDocBench v1_5 evaluation code (the protocol Real5 uses).
#
# usage: eval/run_real5_eval.sh GT_V15_JSON PRED_DIR OUT_DIR [OMNIDOCBENCH_V15_SRC]
#   GT_V15_JSON           OmniDocBench.json of v1.5 (hf download opendatalab/OmniDocBench OmniDocBench.json --repo-type dataset --revision v1_5)
#   PRED_DIR              one <image stem>.md per page (predictions/markdown written by infer.py)
#   OUT_DIR               new directory for the result files
#   OMNIDOCBENCH_V15_SRC  checkout of github.com/opendatalab/OmniDocBench branch v1_5 (default: ./OmniDocBench-v1_5)
# env: EVAL_IMAGE (default sunyuefeng/omnidocbench-env:v1.5, the v1.5 evaluation image), EVAL_CPUS (default 16)
# Prints Overall = ((1 - text edit) * 100 + formula CDM + table TEDS) / 3 with page-level averages, as in the
# v1.5 result tables (tools/generate_result_tables.ipynb of the v1_5 branch).
set -euo pipefail
GT=$(realpath "$1"); PRED=$(realpath "$2"); OUT=$3
SRC=$(realpath "${4:-$(dirname "$0")/../OmniDocBench-v1_5}")
IMAGE=${EVAL_IMAGE:-sunyuefeng/omnidocbench-env:v1.5}
test -f "$SRC/pdf_validation.py" || { echo "v1_5 source not found at $SRC" >&2; exit 2; }
test ! -e "$OUT" || { echo "$OUT exists; use a new output directory" >&2; exit 2; }
mkdir -p "$OUT"; OUT=$(realpath "$OUT")
cp -a "$SRC" "$OUT/workspace"; rm -rf "$OUT/workspace/.git" "$OUT/workspace/result"/*
mkdir -p "$OUT/workspace/gt" "$OUT/workspace/data_md"
cp "$GT" "$OUT/workspace/gt/OmniDocBench.json"
cp -r "$PRED" "$OUT/workspace/data_md/end2end"
cat > "$OUT/workspace/configs/real5_end2end.yaml" <<YAML
end2end_eval:
  metrics:
    text_block:
      metric:
        - Edit_dist
    display_formula:
      metric:
        - Edit_dist
        - CDM
    table:
      metric:
        - TEDS
        - Edit_dist
    reading_order:
      metric:
        - Edit_dist
  dataset:
    dataset_name: end2end_dataset
    ground_truth:
      data_path: ./gt/OmniDocBench.json
    prediction:
      data_path: ./data_md/end2end
    match_method: quick_match
YAML
docker run --rm --network none --cpus "${EVAL_CPUS:-16}" --entrypoint bash -v "$OUT/workspace:/workspace" "$IMAGE" \
  -lc "cd /workspace && python pdf_validation.py --config configs/real5_end2end.yaml" > "$OUT/eval.log" 2>&1
python3 "$(dirname "$0")/real5_overall.py" "$OUT/workspace/result/end2end_quick_match_metric_result.json" | tee "$OUT/overall.json"
