#!/usr/bin/env bash
# Start a Sangfor-OCR model service for `infer.py --server-url` (vllm/vllm-openai:v0.8.5).
#
# usage: scripts/serve_vllm.sh MODEL_DIR GPU PORT [GPU_MEMORY_UTILIZATION]
#   e.g. scripts/serve_vllm.sh ./Sangfor-OCR-model/weights 0 8000 0.7
#        then: python3 infer.py ... --server-url http://host.docker.internal:8000
# env: GPU_ARGS overrides the GPU arguments of docker run (default: --gpus device=GPU);
#      VLLM_IMAGE overrides the image; DOCKER_EXTRA adds docker run arguments.
set -euo pipefail
MODEL=$(realpath "$1"); GPU=$2; PORT=$3; UTIL=${4:-0.7}
REPO=$(cd "$(dirname "$0")/.." && pwd)
test -f "$MODEL/model.safetensors" || { echo "model.safetensors not found in $MODEL" >&2; exit 2; }
NAME=sangfor-ocr-vllm-$PORT
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" ${GPU_ARGS:---gpus device=$GPU} --shm-size 16g -p "$PORT:8000" ${DOCKER_EXTRA:-} \
  -v "$MODEL:/opt/p2t10/model:ro" -v "$REPO/tools/serve_vllm_entry.sh:/serve_vllm_entry.sh:ro" \
  -e OMP_NUM_THREADS=4 -e MKL_NUM_THREADS=4 -e OPENBLAS_NUM_THREADS=1 \
  --entrypoint /bin/bash "${VLLM_IMAGE:-vllm/vllm-openai:v0.8.5}" /serve_vllm_entry.sh "$UTIL"
echo "started $NAME on GPU $GPU; waiting for http://127.0.0.1:$PORT/v1/models"
for i in $(seq 1 360); do
  if curl -sf "http://127.0.0.1:$PORT/v1/models" >/dev/null; then echo ready; exit 0; fi
  docker ps --format '{{.Names}}' | grep -qx "$NAME" || { docker logs --tail 30 "$NAME"; exit 1; }
  sleep 5
done
echo "not ready after 30 minutes" >&2; exit 1
