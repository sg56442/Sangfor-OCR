#!/usr/bin/env bash
# Entry point inside the vLLM 0.8.5 container (see scripts/serve_vllm.sh): the same model view and
# server settings as engine/code/runtime/mineru_server.sh, listening on 0.0.0.0:8000.
set -euo pipefail
UTIL=${1:-0.7}
VIEW=/tmp/sangfor-ocr-model-view
mkdir -p "$VIEW"
for file in /opt/p2t10/model/*; do ln -sf "$file" "$VIEW/"; done
rm -f "$VIEW/config.json"
python3 - /opt/p2t10/model/config.json "$VIEW/config.json" <<'PY'
import json, pathlib, sys
from safetensors import safe_open
src, dst = map(pathlib.Path, sys.argv[1:])
cfg = json.loads(src.read_text())
text_cfg = cfg.pop('text_config', None)
with safe_open(str(src.parent / 'model.safetensors'), framework='pt', device='cpu') as weights:
    untied = 'lm_head.weight' in weights.keys()
declared = (text_cfg or {}).get('tie_word_embeddings', cfg.get('tie_word_embeddings'))
if declared is not None and declared == untied:
    raise ValueError('Weight tying config contradicts checkpoint tensor inventory')
cfg['tie_word_embeddings'] = not untied
dst.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))
PY
exec python3 -m vllm.entrypoints.openai.api_server \
  --model "$VIEW" --served-model-name /opt/p2t10/model \
  --host 0.0.0.0 --port 8000 --dtype bfloat16 \
  --max-model-len 8192 --gpu-memory-utilization "$UTIL" \
  --max-num-seqs 45 --max-num-batched-tokens 16384 \
  --disable-log-requests
