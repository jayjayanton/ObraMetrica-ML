#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -s best_geometry.pt ]]; then
  cat model_parts/part-* > best_geometry.pt
fi
python -m pip install --no-cache-dir -r requirements-web.txt
bash install_dwg_converter.sh
python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.5.1
python -m pip install --no-cache-dir onnx==1.17.0
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python export_onnx.py
# Runtime uses ONNX, not PyTorch. Keep the trained source checkpoint for provenance only.
python -m pip uninstall -y torch onnx
OBRA_PUBLIC=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python smoke_runtime.py
OBRA_PUBLIC=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python smoke_dwg.py
