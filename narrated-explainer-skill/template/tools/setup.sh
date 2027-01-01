#!/bin/bash
# 第一次用才要跑：裝 Python 環境和聲音模型（約 4 GB）。裝過的會跳過。只支援 Apple 晶片的 Mac
set -euo pipefail; V=~/.cache/narrated-explainer-venv; M=~/.cache/qwen-tts-base
for c in uv node ffmpeg; do command -v $c >/dev/null || { echo "❌ 沒有 $c：brew install $c"; exit 1; }; done
[ -x $V/bin/python ] || uv venv -q --python 3.12 $V
uv pip install -q --python $V/bin/python mlx-audio==0.6.13 mlx-whisper==0.4.3 mlx==0.33.0 librosa==1.0.1 soundfile==0.14.0 pypinyin==0.56.0 numpy==2.5.5 numba==0.68.1 transformers==5.27.1 huggingface-hub==2.9.0
[ -s $M/model.safetensors ] || $V/bin/python -c "import sys;from huggingface_hub import snapshot_download as d;d('mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit',local_dir=sys.argv[1])" $M
$V/bin/python -c "import mlx_audio,mlx_whisper,librosa,pypinyin;print('✅ 聲音工具可以用')"
cd "$(dirname "$0")/.."; [ -d node_modules ] || npm i --silent --no-fund --no-audit; echo ✅ 都好了
