# SRE Agent with an OpenAI API Key

How to run the SRE (RCA) agent in the local k3d cluster with an OpenAI API key, and see its reports in the portal.

Assumes the all-planes cluster from [run-from-source.md](run-from-source.md) is running. Set up and run on 2026-11-30 with `openai:gpt-5-mini`.

## Why OpenAI (and not OpenRouter or Google)

The agent turns on LangChain's `SummarizationMiddleware` with `trigger=("fraction", 0.8)` (`agents/sre-agent/src/agent/agent.py`). This is hard-coded and has no setting. A fraction only works when LangChain knows the model's context window from its built-in profiles.

- The image ships only `langchain-openai`, so only OpenAI's own model names have profiles.
- OpenRouter IDs (`openai/...`, `nvidia/...`) and Gemini names through Google's OpenAI-compatible endpoint have no profile. The analysis fails immediately with `Model profile information is required to use fractional token limits`, even though the startup LLM test passes.
- `anthropic:` and `google_genai:` models don't load at all, because their packages aren't installed.

OpenAI names checked in the image, all with a profile, tool calling and structured output: `gpt-5-nano`, `gpt-5-mini`, `gpt-5`, `gpt-4.1-nano`, `gpt-4.1-mini`, `gpt-4.1`, `gpt-4o-mini`, `gpt-4o`, `o4-mini`. To re-check after a dependency bump:

```bash
docker run --rm --entrypoint /app/.venv/bin/python cr.openchoreo.dev/openchoreo/sre-agent:latest-dev -I -c '
from langchain_openai import ChatOpenAI
for m in ["gpt-5-mini","gpt-4.1-mini"]:
    print(m, (ChatOpenAI(model=m, api_key="x").profile or {}).get("max_input_tokens"))'
```

## 1. Store the key as a Secret (your own terminal)

Don't paste the key into a chat or a `!` command. This creates the Secret, or replaces it in place:

```bash
read -rs OPENAI_API_KEY   # paste the key, press Enter
kubectl create secret generic rca-agent-secret -n openchoreo-observability-plane \
  --from-literal=RCA_LLM_API_KEY="$OPENAI_API_KEY" \
  --from-literal=OAUTH_CLIENT_SECRET=openchoreo-rca-agent-secret \
  --dry-run=client -o yaml | kubectl apply -f -
unset OPENAI_API_KEY
```

`openchoreo-rca-agent-secret` is the client secret for the `openchoreo-rca-agent` OAuth client, already seeded by `install/k3d/common/values-thunder.yaml`.

After changing the key on a running agent, run `kubectl rollout restart deploy/sre-agent -n openchoreo-observability-plane`.

## 2. Get the agent image into the cluster

From source (`make docker.build.*` needs Go on PATH for `go env`):

```bash
export PATH=$HOME/.local/go/bin:$PATH
make docker.build.sre-agent
docker tag ghcr.io/openchoreo/sre-agent:latest-dev cr.openchoreo.dev/openchoreo/sre-agent:latest-dev
k3d image import cr.openchoreo.dev/openchoreo/sre-agent:latest-dev -c openchoreo
```

Or pull the published image on the host and import it the same way. In-cluster pulls are unreliable on this machine.

## 3. Enable the agent

```bash
helm upgrade openchoreo-observability-plane install/helm/openchoreo-observability-plane \
  -n openchoreo-observability-plane --reuse-values \
  --set rca.enabled=true \
  --set rca.llm.modelName=openai:gpt-5-mini \
  --set rca.llm.baseUrl=""
kubectl rollout status deploy/sre-agent -n openchoreo-observability-plane --timeout=240s
```

- Set `baseUrl=""` explicitly if it was set before (for example by an OpenRouter attempt). With no base URL the agent talks to OpenAI directly, using the Responses API.
- `rca.enabled` also sets `AI_RCA_ENABLED=true` in the observer config, and the observer restarts by itself.
- The agent requests 1 GiB of memory (limit 1.5 GiB).

The startup log should show all of these (`kubectl logs -n openchoreo-observability-plane deploy/sre-agent`):

```
LLM test successful: ...          # gpt-5-mini returns a reasoning block here; that's fine
OAuth2 connection successful
MCP connection successful: loaded 52 tools
Application startup complete.
```

## 4. Tell the portal where the agent is

Without this, the portal's **RCA Reports** tab says "AI RCA is not configured" even though the agent is running. `k3d-install.sh` registers the observability plane without `rcaAgentURL`, because the agent is off by default.

```bash
kubectl patch clusterobservabilityplane default --type merge \
  -p '{"spec":{"rcaAgentURL":"http://rca-agent.openchoreo.localhost:11080"}}'
```

- The hostname comes from `rca.http.hostnames` in `install/k3d/single-cluster/values-op.yaml`, served on the observability gateway (port 11080). It's the same pattern as `observerURL`.
- The route exposes only `/api/v1/rca-agent/reports`, `/api/v1alpha1/rca-agent/chat` and `/mcp`. `/health` returns 404 through the gateway, which is expected. A quick check: `curl -o /dev/null -w '%{http_code}' http://rca-agent.openchoreo.localhost:11080/api/v1/rca-agent/reports` should print `401` (the route works but needs a login).
- The URL also has to resolve from inside the cluster. If the cluster was restarted by Docker or WSL instead of `k3d cluster start`, see [In-cluster DNS after a restart](#in-cluster-dns-after-a-restart).

## 5. Trigger an RCA

**Directly (quick test, no alert setup):** `/analyze` has no auth, because the observer calls it inside the cluster. It isn't exposed through the gateway, so use a port-forward. The path is `/api/v1alpha1/rca-agent/analyze`. The agent's README says `/api/v1/agent/rca`, which is out of date.

```bash
kubectl port-forward -n openchoreo-observability-plane svc/sre-agent 18080:8080 &
TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)
curl -s -X POST http://localhost:18080/api/v1alpha1/rca-agent/analyze -H 'Content-Type: application/json' -d '{
  "namespace":"default","project":"default","component":"payment-worker","environment":"development",
  "alert":{"id":"payment-worker-db-errors-1","value":6,"timestamp":"'"$TS"'",
    "rule":{"name":"payment-worker-db-connection-errors",
      "description":"payment-worker logged database connection errors more than 5 times in 5 minutes",
      "severity":"critical",
      "source":{"type":"logs","query":"failed to connect to database"},
      "condition":{"window":"5m","interval":"1m","operator":"gt","threshold":5}}}}'
# -> {"report_id":"payment-worker-db-errors-1_<epoch>","status":"pending"}
```

`payment-worker` is a demo component that fails on purpose (see [Error demo component](#error-demo-component)). Any real component and environment works.

**Through alerts (the real path):** `samples/component-alerts/` with `actions.incident.enabled: true` and `actions.incident.triggerAiRca: true`. That sample deploys `gcp-microservices-demo` (about 11 services), which is too heavy for a 7.7 GB WSL machine with all planes running.

Follow progress in the agent logs, one line per model and tool call:

```bash
kubectl logs -n openchoreo-observability-plane deploy/sre-agent -f | grep payment-worker-db-errors-1
```

Reports appear in the portal under **Project → RCA REPORTS**. Pick the environment and a time range that includes the trigger time.

RESULT_PLACEHOLDER

## Portal assistant (platform agent)

Run 2026-12-08. Image from source: `make docker.build.portal-assistant`, then tag as `cr.openchoreo.dev/openchoreo/portal-assistant:latest-dev` and `k3d image import`. Secret `portal-assistant-secret` in `openchoreo-control-plane` with key `PORTAL_ASSISTANT_LLM_API_KEY`.

```bash
helm upgrade openchoreo-control-plane install/helm/openchoreo-control-plane -n openchoreo-control-plane \
  --reuse-values --server-side=false \
  --set portalAssistant.enabled=true --set portalAssistant.llm.secretName=portal-assistant-secret \
  --set portalAssistant.llm.modelName=openai:gpt-5-mini \
  --set portalAssistant.config.rcaAgentApiUrl=http://rca-agent.openchoreo.localhost:11080 \
  --set backstage.features.assistant.enabled=true
# then re-run the cluster-gateway-ca ConfigMap step (k3d-install.sh ~line 320)
```

- Startup logs `MCP probe failed (will retry on first request)`: expected, there's no user token at startup.
- The startup LLM test can hang over 60 s when OpenAI is slow, and the liveness probe (30 s delay, 3 x 10 s) restarts the pod. It settles after a few restarts.

## 6. Turn it off

```bash
helm upgrade openchoreo-observability-plane install/helm/openchoreo-observability-plane \
  -n openchoreo-observability-plane --reuse-values --set rca.enabled=false
```

The `rca-agent-secret` Secret and `rcaAgentURL` stay in place for next time. Delete the Secret if you want the key gone.

## In-cluster DNS after a restart

k3d adds `host.k3d.internal` to CoreDNS's `NodeHosts` when it creates or starts a cluster. If Docker restarts the cluster by itself (after a WSL shutdown), k3s rewrites `NodeHosts` without that entry. Then every `*.openchoreo.localhost` name fails inside the cluster. The agent crashes at startup with `MCP initialization failed ... Name or service not known`, and the control plane can't reach the observer.

Check:

```bash
kubectl get cm coredns -n kube-system -o jsonpath='{.data.NodeHosts}'   # must contain host.k3d.internal
```

Fix, either way:

```bash
# A: let k3d re-inject it (restarts everything)
k3d cluster stop openchoreo && k3d cluster start openchoreo

# B: patch it back in place (IPs from: docker network inspect k3d-openchoreo; docker inspect k3d-openchoreo-serverlb)
kubectl patch cm coredns -n kube-system --type merge -p '{"data":{"NodeHosts":"172.18.0.2 k3d-openchoreo-server-0\n172.18.0.3 k3d-openchoreo-serverlb\n172.18.0.1 host.k3d.internal\n"}}'
kubectl rollout restart deploy/coredns -n kube-system
```

`host.k3d.internal` is the k3d network's gateway (`172.18.0.1` here). The host's published ports (8080, 11080, …) are reachable on it.

## Error demo component

A busybox worker that logs `ERROR ... failed to connect to database orders-db:5432` six times, then a final `ERROR` line, exits 1 and crash-loops. It uses the busybox image the cluster already has, so nothing is pulled.

```yaml
apiVersion: openchoreo.dev/v1alpha1
kind: Component
metadata:
  name: payment-worker
  namespace: default
spec:
  owner:
    projectName: default
  autoDeploy: true
  componentType:
    kind: ClusterComponentType
    name: deployment/worker
---
apiVersion: openchoreo.dev/v1alpha1
kind: Workload
metadata:
  name: payment-worker-workload
  namespace: default
spec:
  owner:
    componentName: payment-worker
    projectName: default
  container:
    image: "docker.io/rancher/mirrored-library-busybox:1.37.0"
    command: ["sh", "-c"]
    args:
      - |
        echo "INFO payment-worker v1.4.2 starting"
        echo "INFO connecting to database orders-db:5432"
        i=0
        while [ "$i" -lt 6 ]; do
          i=$((i+1))
          echo "ERROR failed to connect to database orders-db:5432: dial tcp: lookup orders-db: no such host (attempt $i/6)"
          sleep 5
        done
        echo "ERROR could not reach orders-db after 6 attempts, exiting"
        exit 1
```

Remove it with `kubectl delete component payment-worker -n default; kubectl delete workload payment-worker-workload -n default`.
