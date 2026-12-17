#!/usr/bin/env bash
# Tải mô hình embedding vào ./models (một lần). Chạy trong container python để máy không cần cài gì thêm.
set -euo pipefail
cd "$(dirname "$0")/.."

REPO="${EMBED_MODEL_REPO:-sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2}"
DIR="${EMBED_MODEL_DIR:-paraphrase-multilingual-MiniLM-L12-v2}"

if [ -f "models/$DIR/config.json" ] && [ -f "models/$DIR/tokenizer.json" ] && [ -f "models/$DIR/model.safetensors" ]; then
  echo "models: models/$DIR đã có, bỏ qua"
  exit 0
fi
mkdir -p models

docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e HF_HOME=/tmp/hf \
  -v "$PWD/models:/models" python:3.11-slim sh -c "
    pip install -q --no-cache-dir --target /tmp/pkgs 'huggingface_hub>=0.30' &&
    PYTHONPATH=/tmp/pkgs python -c \"
from huggingface_hub import snapshot_download
snapshot_download('$REPO', local_dir='/models/$DIR',
    ignore_patterns=['onnx/*','openvino/*','*.h5','*.ot','*.msgpack','pytorch_model.bin','tf_model.h5'])
print('downloaded')
\""
echo "models: xong -> models/$DIR"
ls -la "models/$DIR"
