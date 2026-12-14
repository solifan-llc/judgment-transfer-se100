#!/usr/bin/env bash
# New installations and upgraded devices use the same release-specific suite.
set -euo pipefail
exec /usr/bin/bash "$(cd "$(dirname "$0")" && pwd -P)/verify-se100-54.sh" "$@"
