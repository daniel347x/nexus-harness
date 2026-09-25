#!/usr/bin/env bash
# oc_pack.sh — the PACKAGE MANAGER, callable from WSL by a CONDUCTOR (or anyone). Docs: [ap:MCC7MG].
#
#   bash …/scripts/oc_pack.sh build --manifest-ap "[ap:MANIFEST]" --name NAME --check-stable
#   bash …/scripts/oc_pack.sh warm NAME --agent opus55 [--parent "$MY_SID"] [--program "[ap:PROG]"]
#   bash …/scripts/oc_pack.sh status | show NAME | keepalive NAME --agent opus55 --every 240 --minutes 60
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/_oc_wsl_env.sh"
exec "$PY" -X utf8 scripts/oc_pack.py "$@"
