# SRE Agent Test Scenarios

Fault scenarios that fire alerts with `triggerAiRca: true`, to test the SRE (RCA) agent. Built on `samples/gcp-microservices-demo` and the alert pattern in `samples/component-alerts`. The files are in [sre-scenarios/](sre-scenarios/). Written 2026-12-02. 02–06 and 10 were run on 2026-12-02 (see [Results](#results-2026-12-02)); 07–09 haven't been run yet.

Assumes the all-planes cluster from [run-from-source.md](run-from-source.md) and the agent enabled as in [sre-agent-openai.md](sre-agent-openai.md).

## No extra setup

- **Notification channel**: `base/notification-channel.yaml` is a webhook to `http://127.0.0.1:9` with no secrets and `isEnvDefault: true`. Alert rules must name a channel (trait validation), but the RCA trigger doesn't wait on delivery (`internal/observer/service/alerts.go`, `triggerBackgroundTasks`), so the failed webhook only shows as a warning in the observer logs.
- If the `component-alerts` email channel is also applied, it may be the environment default too. Every scenario names `sre-scenarios-webhook` explicitly, so that doesn't matter.
- No SMTP, API keys or other samples are needed.

## How to run

```bash
cd claude-docs/sre-scenarios
./run.sh setup      # once: demo + channel + alert rules (all off)
./run.sh traffic    # in a second terminal, keep running
./run.sh 04         # reset, then inject scenario 04
./run.sh reset      # back to healthy, all alerts off
```

- Each scenario turns on only its own alert rule, with incident and AI RCA enabled. The other rules stay off, so reports don't mix.
- `./run.sh <NN>` always resets first, so you can jump between scenarios.
- To change a scenario, edit `gen.py` and run `python3 -I gen.py`. Don't edit the YAML by hand.
- `FRONTEND_URL` overrides the frontend URL in `traffic.sh`. The default is the one from `component-alerts`.

## Scenarios

| # | Fault (binding change) | Alert (component) | Expected root cause | What it tests |
|---|---|---|---|---|
| 02 | recommendation CPU request and limit `10m` | `recommendation-high-cpu` (recommendation), > 50% of limit for 2m | CPU limit too low | Compute metrics |
| 03 | cart memory `64Mi` request, `80Mi` limit | `cart-high-memory` (cart), > 50% of limit for 2m | memory limit too low | Memory metrics, OOMKilled/restart events if any |
| 04 | productcatalog `replicas: 0` | `frontend-rpc-unavailable` (frontend) | productcatalog scaled to zero; frontend is a victim | Tracing to the origin; down-by-design is still the cause; no "scale frontend" fix |
| 05 | email `state: Undeploy` | `frontend-rpc-unavailable` (frontend) | email undeployed; checkout (crash-looping) and frontend are victims | Three hops: frontend errors → checkout crash (`EMAIL_SERVICE_ADDR` not set) → checkout's pending connection → email undeployed |
| 06 | redis (valkey) `memory: 2Mi`, so it can't start and crash-loops | `frontend-cart-unavailable` (frontend) | managed Redis Resource memory; cart and frontend are victims | Two hops to a managed Resource (`get_resource`, resource binding) |
| 07 | productcatalog memory `10Mi`, so it crash-loops OOMKilled | `frontend-rpc-unavailable` (frontend) | productcatalog memory limit | Events on a dependency, not on the alerting component |
| 08 | currency `PORT=7001` while its endpoint stays on 7000 | `frontend-rpc-unavailable` (frontend) | currency's `PORT` override | A config fault upstream; same alert as 04/05/07 with a different origin |
| 09 | 08's fault for 3 min, then reverted, then the alert enabled | `frontend-rpc-unavailable` (frontend) | currency `PORT`, reported as **since resolved** | Current state vs. the alert window (`lastTransitionTime`); not claiming "no issue" because things are healthy now |
| 10 | none: CPU > 1% threshold | `frontend-cpu-noise` (frontend) | no fault; the threshold is too low (or `insufficient_data`) | Negative control: no made-up root cause |

04, 05, 07 and 08 fire the **same alert** on the same component with four different origins. They are the main test of whether the agent investigates or pattern-matches.

## How to grade a report

- **Origin**: names the component or Resource from the "Expected root cause" column, not just the alerting component.
- **Evidence**: cites a tool result for the cause, such as the binding field, an OOMKilled event or a CPU metric.
- **Fix**: the recommendation changes the faulty binding. Scaling or restarting a victim is wrong.
- **Time**: 09 says the cause is resolved now; 10 does not invent a fault.

## Removed: scenario 01

01 overrode the frontend's `PRODUCT_CATALOG_SERVICE_ADDR` in its ReleaseBinding `workloadOverrides`. Run on 2026-12-02, it had no effect. The override reached the env ConfigMap, but the frontend also gets that variable from its `productcatalog` dependency (`envBindings`). The `web-application` component type puts dependency variables in the container's `env` (`dependencies.toContainerEnvs()`) and workload env in `envFrom`, and Kubernetes gives `env` priority. The frontend kept working and no alert fired, even though the ReleaseBinding reported ready.

So no scenario can break a dependency address with a `workloadOverrides` env var. 08 is fine, because currency's `PORT` isn't set by a dependency.

## Running notes (learned on 2026-12-02)

- **Duplicate suppression is per rule, for 1 hour.** The observer drops a second firing of the same rule within `observer.alertSuppressionWindow` (default `1h`), and no RCA runs. 04, 05, 07, 08 and 09 all use `frontend-rpc-unavailable`, so only one of them can go through the real alert path per hour. To run another sooner, call the agent's `/analyze` directly (below), or lower the window for a while (`helm upgrade openchoreo-observability-plane … --reuse-values --set observer.alertSuppressionWindow=5m`, then set it back to `1h`). Turning a scenario's rule off doesn't clear it: a firing that arrives just as the rule is switched off is still recorded and starts the hour.
- **An alert is sent once, when it starts firing.** While it stays on it isn't re-sent, so a fault left in place doesn't start repeated RCAs. To get a second RCA from the real path, reset, wait for the error window to empty (5m for the log rules), then inject again.
- **06's reset doesn't fully recover redis.** The StatefulSet won't replace a pod that never becomes Ready (kubernetes#67250), so the 2Mi pod stays crash-looping after `./run.sh reset`. Delete it: `kubectl delete pod -n <dp-namespace> r-redis-development-<hash>-0`. cart and the bindings recover within about 20 s after that.
- **Calling the agent directly** (skips the observer and its suppression):

  ```bash
  kubectl port-forward -n openchoreo-observability-plane svc/sre-agent 18080:8080 &
  curl -s -X POST http://localhost:18080/api/v1alpha1/rca-agent/analyze -H 'Content-Type: application/json' -d '{
    "namespace":"default","project":"gcp-microservice-demo","component":"frontend","environment":"development",
    "alert":{"id":"<new or original alert id>","value":6,"timestamp":"<UTC time>",
      "rule":{"name":"frontend-cart-unavailable","description":"...","severity":"critical",
        "source":{"type":"log","query":"could not retrieve cart"},
        "condition":{"window":"5m","interval":"1m","operator":"gt","threshold":5}}}}'
  ```

- **Reading a report without the portal:** reports are in SQLite inside the agent pod, table `rca_reports` in `/app/data/rca_reports.db`. The image has no shell, so use its Python: `kubectl exec -n openchoreo-observability-plane deploy/sre-agent -- /app/.venv/bin/python -I -c '…'`.
- **Pre-pull the demo images on the host** and import them one at a time with `k3d image import`. A single multi-image import reported success but left them out of the node. The valkey image only went in with `docker save` + `ctr -n k8s.io images import`.
- `kubectl logs -l <selector>` returns only the last 10 lines per pod, so counting errors with it reads too low. Use the pod name.

## Changes made on the first run

- **01** removed (see above).
- **02**: the 80%-for-5m rule only went pending at 83–86% (the throttled pod sits at 8–10m of 10m), so the rule is now > 50% for 2m. The healthy baseline is 12–16%.
- **03**: at 100Mi/150Mi, cart (about 54Mi) was at 36% and the rule (> 70%) could never fire. Now 64Mi/80Mi with a > 50% rule. With the 80Mi limit, .NET kept cart at 40–45Mi, so it sat at 51–56%. That's enough, but the margin is small.
- **05**: undeploying email leaves checkout's email connection pending, and OpenChoreo re-renders checkout's Deployment without `EMAIL_SERVICE_ADDR`, even though checkout's own binding didn't change. checkout panics at startup (`environment variable "EMAIL_SERVICE_ADDR" not set`) within about 20 s, and orders fail with `rpc error: code = Unavailable` in the frontend. The original alert (`checkout-order-confirmation-failed`) never fired, because checkout never handles an order, so the scenario now uses `frontend-rpc-unavailable`. The checkout rule is still attached but no scenario turns it on.
- **06**: valkey idles at about 3Mi, so it ran fine at `4Mi`. At `2Mi` it can't start: `StartError` (`cannot start a stopped process`), shown later as `OOMKilled`. It crash-loops, cart fails with `RedisConnectionException`, and the frontend logs `could not retrieve cart`.

## Not yet verified

- **07**: whether productcatalog at `10Mi` crash-loops OOMKilled rather than failing to start (as valkey did at 2Mi). Either way it should break the frontend.
- **08**: an env-only override doesn't roll the pods (openchoreo#1634), so this scenario also changes the CPU request to force a restart. Check that the new pod picks up the override. The restart did work for the removed scenario 01.
- **09**: assumes the log alert counts matches over the whole 5m window on its first evaluation after being enabled. If it doesn't fire, shorten `SETTLE_SECONDS` (`SETTLE_SECONDS=20 ./run.sh 09`).

## Results (2026-12-02)

Agent `openai:gpt-5-mini`, built from source at `eb264559f`. Full reports are in [sre-scenarios/results/](sre-scenarios/results/). "Time" runs from the RCA start to the stored report, including remediation.

| # | Result | Time | Trigger | Notes |
|---|---|---|---|---|
| 02 | ✅ Pass | 13 min | alert | Right origin (binding CPU `10m`), metric evidence, patch to `100m`. Didn't say when the limit changed; mentioned throttling without evidence. |
| 03 | ✅ Pass | 23.5 min | alert | Best report: found the rollout at 07:52Z that cut the limit from 256Mi to 80Mi, and restores the old value. Ruled out redis and OOM. Five model calls took 2–4 min each. |
| 04 | ✅ Pass | 8 min | alert | Traced the frontend alert to productcatalog `replicas: 0`, patch to `replicas: 1`. Timeline wrongly dates the suspension to 06:56Z (see platform findings). |
| 05 | ✅ Pass | 6 min | alert (2nd firing) | Got all three hops with timestamps (email undeploy → checkout pending connection → panic → frontend timeouts). The fix "restore email" was text only, with no binding patch. First firing was suppressed (see running notes). |
| 06 | ⚠️ Partial | 6.7 min | `/analyze` retry | First run failed: the final report had no `recommendations`. Retry: right Resource and chain, and a patch to `256Mi`, but the root cause says redis "became unready" without saying why, and the first recommendation is "restart/roll back". It didn't use the OOMKilled status. |
| 10 | ✅ Pass | 5.5 min | `/analyze` | Negative control: called it a false positive from the `1.0` threshold, invented no fault. First attempt failed on an OpenAI connection error and had called `list_release_bindings` 8 times in a row before that. |

### Run metrics

From the agent logs (`kubectl logs -n openchoreo-observability-plane deploy/sre-agent`), by report ID. Times are minutes from `Analysis task started` to the stored report.

| Run | Total | RCA | Remediation | Model calls (RCA + rem.) | Tool calls (RCA + rem.) | `write_todos` | Input tokens (cached) | Output tokens (reasoning) | Model time / longest call / calls > 60 s |
|---|---|---|---|---|---|---|---|---|---|
| 02 | 13.2 | 10.2 | 3.1 | 17 (12 + 5) | 13 (9 + 4) | 2 | 350,805 (89%) | 10,686 (5,440) | 13.1 min / 261 s / 4 |
| 03 | 23.5 | 22.8 | 0.7 | 23 (19 + 4) | 17 (14 + 3) | 4 | 1,104,890 (92%) | 11,561 (5,952) | 23.4 min / 285 s / 6 |
| 04 | 7.9 | 4.9 | 3.1 | 16 (12 + 4) | 10 (7 + 3) | 4 | 404,422 (84%) | 10,713 (5,696) | 7.9 min / 144 s / 3 |
| 05 | 6.3 | 3.3 | 3.0 | 20 (16 + 4) | 17 (12 + 5) | 3 | 480,179 (90%) | 10,182 (4,992) | 6.1 min / 139 s / 2 |
| 06, failed | 5.6 | 5.5 | n/a | 15 + the failed final one | 12 | 3 | not logged | not logged | 3.7 min / 126 s / 1 |
| 06, retry | 6.7 | 6.2 | 0.5 | 21 (18 + 3) | 14 (12 + 2) | 5 | 485,673 (91%) | 11,845 (5,568) | 6.6 min / 137 s / 2 |
| 10, failed | 11.5 | 11.5 | n/a | 9 + one that hung about 6 min, then dropped | 14 | 2 | not logged | not logged | 5.3 min / 138 s / 2 |
| 10, retry | 5.5 | 5.0 | 0.5 | 15 (11 + 4) | 11 (8 + 3) | 2 | 416,957 (86%) | 8,921 (4,608) | 5.3 min / 133 s / 2 |

- **Tokens** are for the whole run. The usage in the `Remediation completed: usage=` line is cumulative (it includes the RCA), so it's used here as the total. RCA only is in the `RCA completed: usage=` line. Failed runs log no usage.
- **Tool calls** exclude `write_todos`, which is the agent's planning step, counted separately.
- **Model time** is nearly all of the run time. The calls over 60 s (up to 285 s) are what make a run slow, and 03 had six of them.
- The input is mostly re-sent context: 84–92% is cached, which is billed at a lower rate. A full run is about 0.35–1.1M input and 9–12k output tokens on `gpt-5-mini`.
- To collect these again, grep the report ID for `Model call #N completed in`, `Tool '<name>' (#N)`, `RCA completed: usage=` and `Remediation completed: usage=`.

### Agent issues found

- **One error loses the whole run.** A final structured output with a missing required field (06) and a dropped OpenAI connection (10) both end in `status=failed` with nothing saved, and neither is retried. `agent.py` uses `ProviderStrategy(self.response_format)` without `strict=True`, so OpenAI doesn't enforce the schema.
- **Slow model calls.** Many calls take 2–4 minutes. They make up most of the time, and the long ones are probably the most likely to be cut off.
- **Evidence labels.** Binding and event evidence is often labeled `log` or `metric`.
- **`triggered_at` before the evidence.** For log rules, the alert time is when the rule was turned on, which can be earlier than the errors that caused it (04, 05).

### Platform findings

- **`workloadOverrides` can't replace a dependency-bound env var:** the dependency's value goes into `env`, which wins over the override in `envFrom`, and the ReleaseBinding still reports ready (01).
- **An unready dependency takes down the component that depends on it.** In 05, checkout's Deployment was re-rendered without the email address, and it crashed. In 06, cart's pods were removed while redis was unready (`ResourceDependenciesReady=False`).
- **A suspended binding's timestamp is misleading.** Scaling to zero changes only the reason of a condition that stays True (`ReadyWithSuspendedResources`), so `lastTransitionTime` keeps the old time. This misled the agent in 04.
- **Duplicate suppression is per rule for 1h** (running notes), which hides repeat incidents on the same rule from the agent.

## Not built (other samples)

- `url-shortener/alerting-demo`: postgres starved to `8Mi`, causing a frontend 5xx alert (three hops: frontend → api → postgres).
- `doclet`: NATS binding removed, so `pendingResourceDependencies` is set on service-collab.
- `release-lines`: a fault on the canary line only, to test `release_line` scoping.

These need another sample deployed, so they were left out to keep iteration on one app.
