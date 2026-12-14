#!/usr/bin/env bash
# Read-only checks against the deployed service. All business operations use a private stage.
set -euo pipefail
umask 077
package="$(cd "$(dirname "$0")" && pwd -P)"
install="$(cd "${JT_SE100_INSTALL_DIR:-$package}" && pwd -P)"
python="${JT_EDGE_PYTHON:-$HOME/jt-se100-venv/bin/python}"
model="${JT_OV_MODEL_DIR:-$HOME/jt-se100-models/qwen25-7b}"
sock="${JT_SE100_VERIFY_SOCKET:-/run/jt-se100-workspace/jt.sock}"
version="$(<"$package/VERSION")"
expected_hash="$(<"$package/CODE_HASH")"
suite="$package/acceptance-54"
if [[ "$#" -gt 1 || ( "$#" -eq 1 && "$1" != --offline ) ]]; then
    printf '%s\n' 'Usage: bash verify-se100.sh [--offline]' >&2
    exit 2
fi
[[ "$python" == /* && -x "$python" && -r "$suite/stage-51.py" ]] || {
    printf '%s\n' 'FAIL The SE100 virtual environment or test suite is missing.' >&2
    exit 1
}
[[ "$version" == '1.0.98-se100.54' && "$version" == "$(<"$install/VERSION")" &&
   "$expected_hash" =~ ^[0-9a-f]{64}$ && "$expected_hash" == "$(<"$install/CODE_HASH")" ]] || {
    printf '%s\n' 'FAIL The package and installation identities differ.' >&2
    exit 1
}
(
    cd "$install"
    printf '%s  SE100_RUNTIME.sha256\n' "$expected_hash" | sha256sum --check --strict --status -
    sha256sum --check --strict --status SE100_RUNTIME.sha256
)
work="$(mktemp -d /tmp/jt54-verify.XXXXXXXX)"
trap 'rm -rf -- "$work"' EXIT
isolated() {
    env -i HOME="$work" TMPDIR="$work" PATH="$PATH" LANG=C.UTF-8 PYTHONNOUSERSITE=1 \
        PYTHONDONTWRITEBYTECODE=1 "$python" -B -u "$suite/$1" --application "$install" "${@:2}"
}
cd "$work"
for test in test-presentation-53.py test-evidence-54.py test-field-54.py test-policy-54.py test-original-integrity-54.py test-proration-54.py test-validity-52.py test-recheck-52.py test-scale-52.py test-access-52.py test-backup-52.py; do
    printf 'CHECK %s\n' "$test"
    isolated "$test"
done
if [[ "${1:-}" == --offline ]]; then
    isolated stage-51.py --skip-model
    printf '%s\n' 'SE100_JT_PACKAGE_CHECK=PASS (synthetic only, no service or AI inference)'
    exit 0
fi
live_checks() {
    curl --fail --silent --show-error --max-time 10 --unix-socket "$sock" http://localhost/api/v1/health |
        "$python" -c 'import json,sys; d=json.load(sys.stdin); status=(d.get("status"),d.get("mode"),d.get("package_version"),d.get("code_hash")); wanted=("ok","LOCAL_OV",sys.argv[1],sys.argv[2]); sys.exit(0 if status==wanted else "FAIL Unexpected service health: "+repr(status[:3]))' "$version" "$expected_hash"
    curl --fail --silent --show-error --max-time 10 --unix-socket "$sock" http://localhost/api/v1/readiness |
        "$python" -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("status")=="ready" and d.get("checks",{}).get("originals") is True and all(d.get("capabilities", {}).get(k) is True for k in ("text","image","video","voice")) else "FAIL Readiness checks: "+repr(d))'
    printf 'PASS Running service %s (LOCAL_OV), storage and media readiness\n' "$version"
}
live_checks
[[ "$model" == /* && -s "$model/openvino_model.xml" && -s "$model/openvino_model.bin" ]] || {
    printf '%s\n' 'FAIL Check JT_OV_MODEL_DIR for the service account.' >&2
    exit 1
}
# Leave active workspaces and operator sessions untouched. Refuse a second
# model load if the available memory is below the updater's staging threshold.
awk '/^MemAvailable:/ { available=$2 } END { exit !(available >= 16777216) }' /proc/meminfo || {
    printf '%s\n' 'DEFERRED: private model tests require 16 GiB available. Retry in a quiet maintenance window.' >&2
    exit 1
}
sudo systemd-run --quiet --pipe --wait --collect --uid="$(id -un)" \
    --property=PrivateNetwork=yes --property=KillMode=control-group \
    --property=UMask=0077 --property=RuntimeMaxSec=3300 \
    --setenv="JT_OV_MODEL_DIR=$model" \
    --setenv="JT_OV_WHISPER_DIR=${JT_OV_WHISPER_DIR:-$HOME/jt-se100-models/whisper-small-int8-ov}" \
    --setenv="JT_OV_VISION_DIR=${JT_OV_VISION_DIR:-$HOME/jt-se100-models/qwen25-vl-media}" \
    "$python" -B -u "$suite/stage-51.py" --application "$install"
live_checks
printf 'SE100_JT_VERIFY=PASS version=%s code_hash=%s\n' "$version" "$expected_hash"
