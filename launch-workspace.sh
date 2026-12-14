#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"

python="${JT_EDGE_PYTHON:-$HOME/jt-se100-venv/bin/python}"
model="${JT_OV_MODEL_DIR:-$HOME/jt-se100-models/qwen25-7b}"
socket_path="${1:-/run/jt-se100-workspace/jt.sock}"
if [[ ! -x "$python" || ! -s "$model/openvino_model.xml" || ! -s "$model/openvino_model.bin" ]]; then
  printf '%s\n' 'SE100のOpenVINO用Python、またはQwen2.5モデルが見つかりません。' >&2
  exit 1
fi

export JT_MODE=LOCAL_OV JT_STORE=local JT_BUCKET=''
export JT_OV_MODEL_DIR="$model"
export JT_DATA="${JT_DATA:-$HOME/.local/share/jt-se100-workspace}"
export JT_CODE_HASH="$(cat CODE_HASH)"
if [[ "$JT_DATA" != /* || ! -d "$JT_DATA" || -L "$JT_DATA" ]]; then
  printf '%s\n' 'JTの保存先を確認してください。初回は初期化、復旧時は控えからの復元が必要です。' >&2
  exit 1
fi
"$python" -c 'import socket, sys; sys.exit(0 if {name for _, name in socket.if_nameindex()} == {"lo"} else "PrivateNetwork=yes が必要です。")'

# Provision packages once, before enabling the service. Never mutate its Python
# installation on boot or from a concurrently running test service.
"$python" -B - <<'PYTHON'
from importlib.metadata import version
from pathlib import Path
from packaging.version import Version
for line in Path("requirements-se100-workspace.lock").read_text().splitlines():
    package, pin = line.split("==", 1)
    if Version(version(package)) != Version(pin):
        raise SystemExit("Package version mismatch: " + package)
if Version(version("openvino-genai")) != Version("2026.4.1.0"):
    raise SystemExit("Expected OpenVINO GenAI 2026.4.1.0")
PYTHON
"$python" -c 'import openvino_genai; from openvino_genai import StructuredOutputConfig'
cd app
exec "$python" -m gunicorn --no-control-socket --umask 077 --workers 1 --threads 4 --timeout 240 --bind "unix:$socket_path" main:app
