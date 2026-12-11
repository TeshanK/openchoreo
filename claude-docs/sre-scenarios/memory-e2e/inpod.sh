#!/usr/bin/env bash
# inpod.sh SCRIPT [ARGS]: run a Python script in the sre-agent pod.
f=$1; shift
kubectl -n openchoreo-observability-plane exec -i deploy/sre-agent -- /app/.venv/bin/python - "$@" < "$f" 2>&1 | grep -v "^INFO\|^WARNING:httpx\|HTTP Request"
