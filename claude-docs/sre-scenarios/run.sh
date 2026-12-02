#!/usr/bin/env bash
# SRE agent test scenarios on gcp-microservices-demo. See ../sre-agent-scenarios.md.
#
#   ./run.sh setup        deploy the demo, the webhook channel and the alert rules (all off)
#   ./run.sh list         list scenarios
#   ./run.sh <NN>         reset, then inject scenario NN (e.g. ./run.sh 04)
#   ./run.sh reset        remove every fault and turn every alert off
#   ./run.sh traffic      drive load through the frontend (keep it running in another terminal)
#   ./run.sh status       show alert rules and binding state
#   ./run.sh teardown     delete the demo, the channel and the alert rules
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/../.." && pwd)"
DEMO="${REPO}/samples/gcp-microservices-demo"
NS=default
COMPONENTS=(ad cart checkout currency email frontend payment productcatalog recommendation shipping)
# Scenario 09: how long the fault runs before it is reverted, and how long to wait before enabling the alert.
FAULT_SECONDS="${FAULT_SECONDS:-180}"
SETTLE_SECONDS="${SETTLE_SECONDS:-60}"

log() { echo "==> $*"; }

pin_redis_release() {
  local release
  until release=$(kubectl get resource redis -n "$NS" -o jsonpath='{.status.latestRelease.name}' 2>/dev/null) && [ -n "$release" ]; do sleep 2; done
  kubectl patch resourcereleasebinding redis-development -n "$NS" --type=merge \
    -p "{\"spec\":{\"resourceRelease\":\"${release}\"}}" >/dev/null
}

setup() {
  log "Deploying gcp-microservices-demo"
  kubectl apply -f "${DEMO}/gcp-microservice-demo-project.yaml"
  kubectl apply -f "${DEMO}/resources/redis.yaml"
  pin_redis_release
  for c in "${COMPONENTS[@]}"; do kubectl apply -f "${DEMO}/components/${c}-component.yaml"; done

  log "Webhook notification channel (no secrets) and alert rules"
  kubectl apply -f "${HERE}/base/notification-channel.yaml"
  kubectl apply -f "${HERE}/base/components-with-alerts.yaml"

  log "Waiting for autoDeploy to create the release bindings"
  for c in "${COMPONENTS[@]}"; do
    until kubectl get releasebinding "${c}-development" -n "$NS" >/dev/null 2>&1; do sleep 2; done
  done
  reset
  log "Done. Pods can take 5-10 minutes to become ready. Start traffic with: $0 traffic"
}

reset() {
  log "Reset: no faults, all scenario alerts off"
  kubectl apply -f "${HERE}/base/bindings-clean.yaml"
}

scenario_file() {
  local f
  f=$(ls "${HERE}/scenarios/${1}"-*.yaml 2>/dev/null | head -1)
  [ -n "$f" ] || { echo "No scenario $1. Try: $0 list" >&2; exit 1; }
  echo "$f"
}

run_scenario() {
  local id="$1"
  reset
  if [ "$id" = "09" ]; then
    log "09 phase 1: fault on, alert off, for ${FAULT_SECONDS}s (traffic must be running)"
    kubectl apply -f "${HERE}/scenarios/09-resolved-before-rca-fault.yaml"
    sleep "$FAULT_SECONDS"
    log "09 phase 2: revert the fault, settle ${SETTLE_SECONDS}s, then enable the alert"
    reset
    sleep "$SETTLE_SECONDS"
    kubectl apply -f "${HERE}/scenarios/09-resolved-before-rca-alert.yaml"
  else
    local f
    f=$(scenario_file "$id")
    sed -n 's/^# //p' "$f" | grep -v GENERATED
    kubectl apply -f "$f"
  fi
  log "Injected. Keep '$0 traffic' running; the alert fires within its window (2-5 min)."
}

status() {
  kubectl get observabilityalertrules -n "$NS" 2>/dev/null || true
  kubectl get releasebindings -n "$NS" 2>/dev/null || true
  kubectl get resourcereleasebinding redis-development -n "$NS" 2>/dev/null || true
}

teardown() {
  reset || true
  for c in "${COMPONENTS[@]}"; do kubectl delete -f "${DEMO}/components/${c}-component.yaml" --ignore-not-found; done
  kubectl delete -f "${HERE}/base/notification-channel.yaml" --ignore-not-found
  kubectl delete -f "${DEMO}/resources/redis.yaml" --ignore-not-found
  kubectl delete -f "${DEMO}/gcp-microservice-demo-project.yaml" --ignore-not-found
}

case "${1:-}" in
  setup) setup ;;
  reset) reset ;;
  list) for f in "${HERE}"/scenarios/*.yaml; do basename "$f" .yaml; done | grep -v 09-.*-alert ;;
  traffic) exec "${HERE}/traffic.sh" ;;
  status) status ;;
  teardown) teardown ;;
  [0-9][0-9]) run_scenario "$1" ;;
  *) sed -n '2,11p' "$0"; exit 1 ;;
esac
