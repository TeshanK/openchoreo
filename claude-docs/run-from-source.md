# Run OpenChoreo From Source (all planes, k3d)

How to build every OpenChoreo component from this checkout, run the control, data, workflow and observability planes in one local k3d cluster, and test a change.

Verified on 2026-11-30 on WSL2 (Ubuntu 26.04, 8 cores, 7.7 GB RAM given to WSL, Docker from Rancher Desktop), at commit `d9652ddfa`.

## How it works

- `make k3d.build` compiles the Go binaries on the host and builds `ghcr.io/openchoreo/<component>:latest-dev` images.
- `make k3d.load` tags them as `cr.openchoreo.dev/openchoreo/<component>:latest-dev` (the name the charts use) and imports both names into the cluster.
- The local charts (`install/helm/*`) have `appVersion: latest-dev` and `pullPolicy: IfNotPresent`. If the local image is imported **before** a chart is installed, the cluster runs your code and never pulls the published image.

Components built from source by `make k3d.build` (`K3D_BUILD_COMPONENTS` in `make/k3d.mk`): `controller`, `openchoreo-api`, `observer`, `cluster-gateway`, `cluster-agent`, `remote-agent`, `remote-agent-router`.

Still pulled as published `latest-dev` images: `event-forwarder`, `openchoreo-ui` (portal), the observability module images, and the AI agents. To build an agent, see `claude-docs/sre-agent-build-and-test.md`.

## 1. One-time machine setup

| Need | Install |
|---|---|
| GNU make | `sudo apt-get install -y make` |
| Go 1.26.11 (from `go.mod`) | `curl -fsSL -o /tmp/go.tgz https://go.dev/dl/go1.26.11.linux-amd64.tar.gz && rm -rf ~/.local/go && tar -C ~/.local -xzf /tmp/go.tgz` |
| Go on PATH | add `export PATH=$HOME/.local/go/bin:$HOME/go/bin:$PATH` to `~/.bashrc` |
| docker, k3d 5.8+, kubectl, helm (v4.3.2 used) | already present |
| inotify limit | see below |
| Argo Helm repo (needed by the workflow-plane chart) | `helm repo add argo https://argoproj.github.io/argo-helm` |

**Raise the inotify limit, and persist it.** The default `fs.inotify.max_user_instances=128` runs out once all planes are up. The k3d node alone used about 119. The symptom is `prometheus-operator` failing its liveness probe with no logs, which then crash-loops `metrics-adapter-prometheus`, `opencost` and `opentelemetry-collector`. Its 40m CPU limit causes the same symptom; see step 2.7.

```bash
sudo sysctl -w fs.inotify.max_user_instances=512
echo 'fs.inotify.max_user_instances=512' | sudo tee /etc/sysctl.d/99-inotify.conf
```

Check it after every WSL restart with `sysctl fs.inotify.max_user_instances`. WSL may not apply `/etc/sysctl.d` at boot. If it shows 128 again, re-run the first line.

**Memory.** All planes plus the portal use about 5.5 to 5.7 GB inside the cluster, and `vmmemwsl` grows to match. Don't run big Go compiles (`make go.test`, `make k3d.build`) with the cluster at full load on a small machine. Stop the cluster first, or build one component at a time. Stop the cluster when you're not using it (see [Stop, start, delete](#stop-start-delete)).

## 2. First install (clean order)

Run from the repo root. Each step fixes a failure seen during the first attempt.

```bash
export PATH=$HOME/.local/go/bin:$HOME/go/bin:$PATH

# 2.1 Cluster (1 server node, ports from install/k3d/single-cluster/config.yaml)
k3d cluster create --config install/k3d/single-cluster/config.yaml
docker exec k3d-openchoreo-server-0 sh -c "cat /proc/sys/kernel/random/uuid | tr -d '-' > /etc/machine-id"

# 2.2 Build all components from source (~2 min)
make k3d.build

# 2.3 Preload every third-party image from the host.
#     In-cluster pulls from Docker Hub time out here (local-path provisioner's busybox,
#     ESO), while host pulls are fast. This pulled 49 images.
M=0.0.0-latest-dev
./install/k3d/preload-images.sh --cluster openchoreo --local-charts --prerequisites \
  --cert-manager-version v1.19.4 --eso-version 2.0.1 --kgateway-version v2.3.11 \
  --openbao-version 0.25.6 --thunder-version 1.0.1 \
  --control-plane --cp-values install/k3d/single-cluster/values-cp.yaml \
  --data-plane --dp-values install/k3d/single-cluster/values-dp.yaml \
  --workflow-plane --wp-values install/k3d/single-cluster/values-wp.yaml \
  --observability-plane --op-values install/k3d/single-cluster/values-op.yaml \
  --logs-opensearch-version $M --traces-opensearch-version $M \
  --metrics-prometheus-version $M --events-otel-version $M --finops-opencost-version $M \
  --parallel 4

# 2.4 Import the local builds AFTER the preload. The preload also pulls the published
#     OpenChoreo latest-dev images and would otherwise replace your builds.
make k3d.load

# 2.5 Chart dependencies for the local charts (the installer doesn't fetch them)
for c in install/helm/openchoreo-*; do helm dependency build $c; done

# 2.6 Install all four planes from the local charts
OPENCHOREO_HELM_REPO=$PWD/install/helm ./install/k3d/k3d-install.sh --with-build --with-observability

# 2.7 Give prometheus-operator enough CPU to start. Its chart default limit (40m) gets it
#     throttled in ~95% of CPU periods at startup, so it never starts listening before
#     its liveness probe kills it at 30s, and it crash-loops. Retry if the OCI fetch fails.
helm upgrade observability-metrics-prometheus \
  oci://cr.openchoreo.dev/openchoreo/helm-charts/observability-metrics-prometheus \
  --version 0.0.0-latest-dev -n openchoreo-observability-plane --reuse-values \
  --set kube-prometheus-stack.prometheusOperator.resources.limits.cpu=500m \
  --set kube-prometheus-stack.prometheusOperator.resources.requests.cpu=50m
kubectl rollout status deploy/prometheus-operator -n openchoreo-observability-plane --timeout=180s
```

Version numbers come from the top of `install/k3d/k3d-install.sh`. Update them from there if they change.

Add `--without-portal` to the installer to skip Backstage and save memory.

### If the installer fails partway

`k3d-install.sh` is **not** safe to re-run once the control plane is installed. The re-run fails with `UPGRADE FAILED: conflict ... cluster-gateway-ca ConfigMap ... .data.ca.crt`, because the script fills that ConfigMap with `kubectl apply` after the install and Helm 4's server-side apply then conflicts with it. The release is marked `failed`, but the running resources are fine.

Before the control plane installs, re-running is safe. After it, run only the steps still missing by hand. Copy them from the script's functions (`install_data_plane`, `install_workflow_plane`, `install_observability_plane`). Failures seen and their fixes:

| Symptom | Cause | Fix |
|---|---|---|
| `Error: no repository definition for https://argoproj.github.io/argo-helm` | Argo repo not added | `helm repo add argo …`, then step 2.5 |
| ESO or ThunderID `context deadline exceeded`, or PVCs stuck `Pending` (`create process timeout`) | in-cluster image pulls time out | step 2.3 (preload) |
| ThunderID pod `Pending`: `persistentvolumeclaim "thunder-certs-pvc" not found` | leftover PVCs from a failed install were deleted after the retry created new ones | `helm uninstall thunder -n thunder; kubectl delete ns thunder`, then re-run |
| `failed to perform "FetchReference" ... cr.openchoreo.dev ... exit status 1`, with a `WSL ... UtilAcceptVsock` line | Docker `credsStore: wincred.exe` (Rancher Desktop) fails intermittently when Helm calls it through WSL | retry. Pre-pull the charts with a retry loop, then install from the `.tgz` (see below) |
| `prometheus-operator` killed by its liveness probe with no log output, and the metrics pods crash-looping | either the inotify limit (128) or its 40m CPU limit. Both look the same. | check `sysctl fs.inotify.max_user_instances` first (section 1). If it's 512 and the operator still fails, it's CPU: step 2.7. Then `kubectl delete pod` any crash-looping metrics pods. |

Pre-pull the observability module charts with retries:

```bash
mkdir -p /tmp/oc-charts && cd /tmp/oc-charts
for c in cr.openchoreo.dev/openchoreo/helm-charts/observability-logs-opensearch \
         cr.openchoreo.dev/openchoreo/helm-charts/observability-tracing-opensearch \
         cr.openchoreo.dev/openchoreo/helm-charts/observability-metrics-prometheus \
         cr.openchoreo.dev/openchoreo/helm-charts/observability-events-otel-collector \
         ghcr.io/openchoreo/helm-charts/finops-opencost; do
  for i in 1 2 3 4 5; do helm pull oci://$c --version 0.0.0-latest-dev && break; sleep 3; done
done
```

Then run the `helm upgrade --install` commands from `install_observability_plane` against these `.tgz` files, dropping `--version`. Then do the "Registering the observability plane" `kubectl apply` and the two `kubectl patch` commands that link the data and workflow planes. The CA secret is named `cluster-agent-tls` in each plane namespace.

## 3. Check it's running your code

```bash
# Nothing unhealthy (expect no output)
kubectl get pods -A --no-headers | awk '$4!="Running" && $4!="Completed"'

# Each plane's agent is connected to the control plane
for k in clusterdataplane clusterworkflowplane clusterobservabilityplane; do
  echo "$k: $(kubectl get $k default -o jsonpath='{.status.agentConnection.message}')"; done
# -> "1 agent connected" for all three

# Pod images match the locally built image IDs
docker exec k3d-openchoreo-server-0 crictl images | grep 'cr.openchoreo.dev/openchoreo/'
kubectl get pods -A -o jsonpath='{range .items[*]}{.spec.containers[0].image}{"  "}{.status.containerStatuses[0].imageID}{"\n"}{end}' | grep cr.openchoreo.dev/openchoreo/

# API build info: buildTime should be your build time
curl -s http://api.openchoreo.localhost:8080/version
curl -s -o /dev/null -w '%{http_code}\n' http://observer.openchoreo.localhost:11080/health   # 200
```

End-to-end smoke test. The control plane reconciles the component, the data plane runs it, and its gateway serves it:

```bash
kubectl apply -f samples/from-image/go-greeter-service/greeter-service.yaml
curl "http://development-default.openchoreoapis.localhost:19080/greeter-service-http/greeter/greet?name=Alice"
# -> Hello, Alice!
```

A build on the workflow plane wasn't run. Its agent connection was the only workflow-plane check. To test builds, use a sample under `samples/from-source/`. The Argo UI is at `http://localhost:10081`.

## 4. Change, rebuild, test (the dev loop)

Edit the code, then run one target. It rebuilds the binary and image, imports it, restarts the deployment and waits for the rollout.

| You changed | Run | Restarts (plane) |
|---|---|---|
| `internal/controller/...`, CRDs logic, `cmd/main.go` | `make k3d.update.controller` | `controller-manager` (CP) |
| `internal/openchoreo-api/...` | `make k3d.update.openchoreo-api` | `openchoreo-api` (CP) |
| `cmd/cluster-gateway`, gateway code | `make k3d.update.cluster-gateway` | `cluster-gateway` (CP) |
| `cmd/cluster-agent`, agent code | `make k3d.update.cluster-agent` | `cluster-agent` in the DP, WP and OP namespaces |
| `cmd/observer`, observer code | `make k3d.update.observer` | `observer` (OP) |
| remote-connect router | `make k3d.update.remote-agent-router` | router (DP) |
| `cmd/remote-agent` | `make k3d.update.remote-agent` | none; provisioned agents pick it up next time |
| shared code / not sure | `make k3d.update` | all of the above |
| a Helm chart under `install/helm/` | `helm upgrade <release> install/helm/<chart> -n <ns> --reuse-values` | whatever the chart changes |

Note: the observability plane also runs a `controller` image, `cr.openchoreo.dev/openchoreo/controller:latest-dev`. `k3d.update.controller` only restarts the control-plane one. Restart the observability-plane deployment yourself if your controller change matters there.

Worked example, verified:

```bash
# internal/openchoreo-api/api/handlers/operations.go, GetHealth:
#   return gen.GetHealth200TextResponse("OK (local build)"), nil
make k3d.update.openchoreo-api        # ~50 s end to end
curl -s http://api.openchoreo.localhost:8080/health    # -> OK (local build)
curl -s http://api.openchoreo.localhost:8080/version   # -> buildTime updated
```

Logs: `make k3d.logs.controller`, `make k3d.logs.openchoreo-api`, `make k3d.logs.observer`, or `kubectl logs -n <ns> -l app=cluster-agent`. Overall status: `make k3d.status`.

Faster loop for the controller (from `docs/contributors/contribute.md`, not tried here): run it on the host against the cluster.

```bash
kubectl -n openchoreo-control-plane scale deployment controller-manager --replicas=0
make go.run.manager ENABLE_WEBHOOKS=false
```

## 5. Tests before a PR

From `docs/contributors/contribute.md` (not run in this session, to save memory):

```bash
go test ./internal/openchoreo-api/...   # just the package you touched
make test          # Go + Python tests (make go.test for Go only)
make lint          # make lint-fix to auto-fix
make code.gen-check  # if you changed APIs, CRDs or OpenAPI; make code.gen to regenerate
```

## Stop, start, delete

```bash
k3d cluster stop openchoreo     # frees memory; state is kept
k3d cluster start openchoreo    # resumes (check the inotify limit first)
k3d cluster delete openchoreo   # full teardown; repeat section 2 to recreate
```

After a WSL restart the cluster comes back by itself. The API and workloads recovered within a minute. OpenSearch-dependent pods (`tracing-adapter-opensearch`, `fluent-bit`) take a few restarts while OpenSearch starts.

## URLs

| Service | URL |
|---|---|
| Console (portal) | http://openchoreo.localhost:8080 |
| API | http://api.openchoreo.localhost:8080 |
| ThunderID admin | http://thunder.openchoreo.localhost:8080 (user `admin`; password: `kubectl get secret -n thunder thunder-admin-credentials -o jsonpath='{.data.admin-password}' \| base64 -d`) |
| Argo Workflows | http://localhost:10081 |
| Observer | http://observer.openchoreo.localhost:11080 |
| Workloads (data plane) | http://development-default.openchoreoapis.localhost:19080/<component>-<endpoint>/... |
