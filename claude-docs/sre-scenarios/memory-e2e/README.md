# Incident memory end-to-end run (AGE-5..14 on `agent-memory-mvp`)

Real scenarios on the k3d cluster to check the whole memory loop: Investigation → engineer Outcomes on the report → the same failure again, where memory should help. Started 2026-12-10, finished 2026-12-11 (runs 1–7b); findings filed as AGE-23..27.

## Setup (as left on 2026-12-10)

- sre-agent image `cr.openchoreo.dev/openchoreo/sre-agent:age-14` (branch at 77aa28555), env `MEMORY_ENABLED=true`, `MEMORY_EMBEDDING_MODEL=text-embedding-3-small`, `MEMORY_DB_URL=sqlite+aiosqlite:////app/data/e2e-age14.db` (fresh DB on the PVC; the real memory DB is untouched). Restore afterwards: `kubectl -n openchoreo-observability-plane rollout undo deploy/sre-agent --to-revision=<the latest-dev revision>` (check `rollout history`; the image must be `latest-dev` with no MEMORY env).
- gcp-microservices demo deployed with `../run.sh setup`; traffic with `../run.sh traffic`.
- Port-forward: `kubectl -n openchoreo-observability-plane port-forward svc/sre-agent 18082:8080`.

## Helpers (this folder)

- `token.sh`: an admin user token (seeded `admin@openchoreo.dev`, through the `openchoreo-cli` auth-code + PKCE flow, headless). Writes `$TOKEN_FILE` (default `/tmp/openchoreo-admin.token`); lasts 1 h.
- `api.sh METHOD PATH [JSON]`: call the agent as admin through the port-forward (`PORT`, default 18082).
- `inpod.sh SCRIPT [ARGS]`: run a Python script in the agent pod. `report.py latest [N]` lists reports; `report.py <id>` summarizes one (root causes, excluded causes, actions with status and change, `memory_hints`).
- `wait_report.sh SINCE_ISO [TIMEOUT]`: wait for the next gcp report after SINCE to finish, then summarize it.
- Agent memory calls in the logs: `kubectl -n openchoreo-observability-plane logs deploy/sre-agent | grep -E "search_by_(symptoms|cause) returned|propose_stale|Recorded"`.

Engineer flow: actions come out of the RCA `revised` (with a concrete `change`). Apply = make that change on the cluster (or `../run.sh reset` when it is the scenario's fix), then `./api.sh PUT /api/v1/rca-agent/reports/<id> '{"appliedIndices":[i]}'` (dismiss: `dismissedIndices`). Cause: `POST /api/v1/memory/reports/<id>/cause`. Result: `POST /api/v1/memory/signatures/<sig>/remediation-result`. Note: `POST /api/v1/memory/signatures/<sig>/notes`.

## Plan

| Run | Scenario | Path | Check |
|---|---|---|---|
| 1 | 07 productcatalog OOMKilled | real alert | no Hints (empty memory); apply the fix → Signature; confirm cause; result worked after recovery |
| 2 | 06 redis memory | real alert | as 1; if a recommendation really fails (e.g. a victim restart), mark it didn't work |
| 3 | 07 again | `/analyze` (rule suppressed 1 h) | Hint from run 1 → `memory_hints` confirmed, the fix that worked recommended; its Outcome attaches to run 1's Signature (no new one) |
| 4 | 04 productcatalog replicas 0 | `/analyze` | same alert and Origin, other cause: run 1's Hint ruled out |
| 5 | 06 again | `/analyze` | negative Hint (didn't work) not recommended again |
| 6 | 09 currency port, resolved | real alert or `/analyze` | if the cause is wrong, mark it wrong with the correction (currency `PORT`) |
| 7 | 09 or 08 | `/analyze` | wrong cause under `ruled_out`, correction as a Hint |

`/analyze` body: see `../../sre-agent-scenarios.md` ("Calling the agent directly").

## Progress

See the results section below; fill it in as runs finish.

### Run 1 (07), 2026-12-10

- Injected 10:17:19Z; alert fired and the RCA started 10:18 (report `d7c1e9a3-416c-4f9c-8afc-b883e10f3209_1796897904`). `search_by_symptoms` returned 0 hints (empty memory), as expected.
- Report done ~10:26Z, no validation failure. Origin right (productcatalog), but the cause is vague, at medium: "a rollout replaced a healthy pod with one that entered BackOff". It never says OOMKilled at 5Mi. `action[0]` (revised) is the right fix: productcatalog memory 128Mi request / 256Mi limit. `memory_hints: []`.
- Applied `action[0]` like an engineer: patched `productcatalog-development` with that change, then `PUT appliedIndices [0]`. Recorded Signature `60ef36e472f4460da62f7616cf55cdbe` (applied, unreviewed, result unknown, Ref source alert, by admin's sub).
- **Finding:** the Signature's origins are `['frontend', 'productcatalog']`. The alerting component counts as an Origin because the root cause's supporting findings cite it, which may make matching and the Origin boost too loose.
- The user chose to mark the cause wrong with a correction: `POST …/cause {verdict: incorrect, root_cause: "productcatalog memory limit 5Mi too low, OOMKilled", origin: productcatalog}` → 200.
  - `60ef36e4` (the report's cause, with the applied memory raise) is now `incorrect`.
  - A new `79a7ce29` (the corrected cause, origin productcatalog, no Remediation, correction Ref) is `correct`.
- **Finding (design gap):** the memory raise that fixed it sits only on the ruled-out Signature. The corrected cause has no Remediation, so `search_by_cause` on the right cause won't show that raising memory worked. The applied Remediation should probably go with the corrected cause.
- **Next:**
  - Done 10:27Z: traffic back to 200s, `60ef36e4` result set to worked (a fix that worked, under a cause marked wrong: the gap above).
  - Then `../run.sh reset` and wait 5 min before run 2.

### Run 2 (06), 2026-12-11

- Injected 03:53:14Z through the real alert path; report `7d971b6f-0030-46ee-acfe-8a785968b1ba_1796961259`. Right cause at high confidence: redis Resource memory too low. `action[0]` revised: redis memory 16Mi.
- Memory: `search_by_symptoms` returned 1 hint (`79a7ce29`, run 1's productcatalog correction) and 1 ruled out (`60ef36e4`). The agent ruled the hint out on alert-window evidence, recorded `ruled_out` in `memory_hints`, and listed it in `excluded_causes`. The ruled_out entry got no `memory_hints` verdict (minor).
- Engineer steps: patched redis to 16Mi, deleted the crash-looping redis pod, `PUT appliedIndices [0]`, cause confirmed. Recorded `1121c265…` (applied, correct). Recovered 03:59Z; result set to worked.
- **Finding, again:** origins `['frontend', 'cart', 'redis']`. Victims are recorded as Origins.
- Observer `ALERT_SUPPRESSION_WINDOW` set to 2m (ConfigMap `observer-config` + restart) so repeat runs can use the real alert path. **Set it back to 1h when done.**

### Run 3 (07 again), 2026-12-11: contaminated, not counted

- `./run.sh 07` resets before injecting. That reset rolled cart and productcatalog back from runs 1–2's fixes, so the alert fired at 04:00:46Z from those rollout errors, about 1 min after injection and before productcatalog was OOMKilled. **Always wait a clean 5 min after a reset that changes bindings** (the doc says so). Report `d312557d-2815-4c46-91ce-28d8c37107af_1796961633`: "transient rollouts of cart and productcatalog", which is true for that window.
- Memory still behaved as designed. Search returned 2 hints and 1 ruled out. Every one got a `memory_hints` verdict (`ruled_out`): the two on alert-window evidence (no OOMKilled in the window), and `60ef36e4` as "engineers marked it incorrect, no new evidence".
- No Outcome recorded on this report. Rerun after a clean window (run 3b).

### Run 3b (07 again, after a clean 5.5 min), 2026-12-11: recall works

- Injected 04:09:53Z; report `d4531be2-d15b-4eba-8a5f-f401093a65e0_1796962256`. Right cause at high confidence, sharper than run 1: crash-looping productcatalog with a `5Mi` limit. `action[0]`: productcatalog memory 64Mi/64Mi.
- Memory: `search_by_symptoms` returned 2 hints and 1 ruled out. **`79a7ce29` (the run 1 correction) confirmed**, on the same 5Mi value and BackOff events. The redis hint was ruled out. Gaps:
  - The ruled_out `60ef36e4` got no `memory_hints` verdict.
  - No `search_by_cause` call, so it never saw that 128Mi/256Mi worked; it proposed 64Mi.
- Engineer steps: applied the 64Mi change, `PUT appliedIndices [0]`, cause confirmed. Recovered by 04:17Z.
- **Finding (wrong attach):** both Outcomes went to **`60ef36e4`**, run 1's cause that the engineer marked wrong, not to the correction `79a7ce29`.
  - Why: a Remediation draft only matches Signatures with the same target, so `79a7ce29` (no Remediation) can't match. `60ef36e4` has the same binding and fields, and "crash-looping productcatalog" embeds ≥0.75 like "rollout pod entered BackOff".
  - Result: `60ef36e4` is now **disputed** (one report marked it wrong, one confirmed). It is back among the Hints instead of ruled_out, and the right cause gained nothing.
  - Root cause: a correction records a cause-only Signature, and later Remediation Outcomes can't join it. Either a correction should carry the report's applied Remediation, or matching should let a Remediation fill in a cause-only Signature (plan §3 "filled in", not built). Same-cause matching should also be checked against causes engineers marked wrong.

### Run 4 (04 productcatalog scaled to zero), 2026-12-11: no pattern-matching

- Injected 04:22:58Z after a clean window; report `b79cd044-4585-4747-ae23-43e8ae4e7186_1796963041`. Right cause at high confidence: productcatalog suspended (replicas 0). `action[0]`: replicas 1.
- Memory: `search_by_symptoms` returned **3 hints, 0 ruled out**. `60ef36e4` is a hint now that it is disputed (run 3b). The agent **ruled out all three** on alert-window evidence (256Mi limits, 1–19Mi usage, no OOMKilled; frontend dialing productcatalog directly). `action[2]` ("investigate why productcatalog pods did BackOff") may be the Hint leaking into recommendations.
- Engineer steps: applied replicas 1, `PUT appliedIndices [0]`, cause confirmed. **New Signature `cf3a9379`**, as expected for a different target (replicas). Recovered; result set to worked.

### Run 5 (06 again), 2026-12-11: recall + attach

- Injected 04:34:01Z; report `858af259-9407-4879-8068-d0ee83e8b829_1796963704`. Right cause at high confidence: redis binding `2Mi`. Memory: 3 hints, 0 ruled out. **`1121c265` (run 2's redis Signature) confirmed** on the same evidence; both productcatalog hints ruled out. It recommended **16Mi, the fix that worked**.
- Engineer steps: applied 16Mi, deleted the stuck redis pod, `PUT appliedIndices [0]`, cause confirmed. **Attached to `1121c265`** (refs from 2 reports, correct, worked), not a new Signature. Recovered by 04:43Z.
- Negative Hint (Remediation didn't work): no applied fix has genuinely failed in these runs, so it is not covered by a real scenario. It was covered by the AGE-14 cluster check (search showed "didn't work"). Note: the 16Mi change alone doesn't recover redis; the stuck pod must be deleted (kubernetes#67250).

### Run 6 (09 currency port, resolved before the alert), 2026-12-11

- Fault 04:47:27–04:50:27Z; alert enabled 04:51:37Z and **fired through the real alert path on its first evaluation** (doc's "not yet verified" item: now verified). Report `1436a2bb-42c2-43c0-9982-1ba660ed1b35_1796964761`.
- Wrong cause, as in earlier 09 runs: "transient unavailability of currency during rollouts", at high confidence. Origin right, but it misses the `PORT=7001` override. `action[0]`: currency replicas 2.
- Memory: 3 hints, 0 ruled out; all three productcatalog hints ruled out on timeline evidence (recovered 04:27Z, errors from 04:48Z).
- Engineer steps: **dismissed** `action[0]`, then **marked the cause wrong** with the correction "currency PORT env override set to 7001 while its endpoint and Service stay on 7000 … since resolved", origin currency.
  - `4cdb7c6c`: report's cause, dismissed replicas fix, `incorrect`.
  - `6f39ec90`: the correction, `correct`.

### Run 7 (09 again), 2026-12-11: failed validation

- Report `c45d934a-ff0d-47f6-863e-14cb0a2706ce_1796965335` **failed**: the model's final structured output left out `timeline` and `recommendations` (2 validation errors for `RCAReportWithMemory`). This is the known flaky structured output, not memory.
- Memory itself worked: `search_by_symptoms` returned 3 hints and **1 ruled out** (run 6's wrong currency cause). Rerun as 7b.

### Run 7b (09 again), 2026-12-11: failed validation again

- Report `8237d3aa-1881-474a-b923-adcf00d8915a_1796965825` **failed**: `investigation_path` missing. Memory again returned 3 hints and 1 ruled out. Tools: 1 `search_by_symptoms`, 9 `get_release_binding`, 3 `list_release_bindings`, 3 `query_component_logs`, 2 `query_component_events`, 1 `get_component_release`. No `search_by_cause`.
- So the wrong-cause recall (does the agent use the `PORT` correction?) is **unverified**: 2 of 2 runs with it in memory failed at the final structured output. The AGE-12 eval also saw more validation failures with memory on.

### Run 8 (06, AGE-24 fix), 2026-12-11: Origins are only where the cause lives

- Branch at the AGE-24 fix (`6ebd4f3a0`), image `sre-agent:age-24`, memory on, fresh DB `/app/data/e2e-age24.db` (empty memory). Demo set up again, 5 clean minutes, then injected 07:06:07Z through the real alert path. Report `7e55a4c1-b14a-4648-b48c-39f63be3f529_1796972832`.
- Right cause at high confidence: the redis Resource became unready. Findings cite `<resource:redis>`, cart and frontend, but the root cause's new `origins` field holds only `['<resource:redis>']`. `action[0]` revised: redis memory 256Mi. `search_by_symptoms` returned 0 hints (empty memory).
- Engineer steps: patched redis to 256Mi, deleted the stuck redis pod, `PUT appliedIndices [0]`. Recorded `b31dfb8f` with **origins `['redis']`** (run 2 recorded `['frontend', 'cart', 'redis']`). frontend stays only under the `alerting_component` key. Recovered within a minute.
- Tagged origin in search, checked in the pod: `search_by_cause` scored `b31dfb8f` 0.483 with origin `redis` or `<resource:redis>`, and 0.383 with none. A tagged origin now gets the Origin boost.
- Cleanup: sre-agent back on published `latest-dev` without MEMORY env, demo torn down, `age-24` image removed. The DB stays on the PVC.

## Results summary (2026-12-11)

| Run | Scenario | Cause right? | Memory behaviour | Outcome recording |
|---|---|---|---|---|
| 1 | 07 | origin yes, cause vague | 0 hints (empty) | applied → Signature; cause marked wrong + correction |
| 2 | 06 | yes | unrelated correction hint ruled out | applied + confirmed |
| 3 | 07 | (contaminated by reset rollouts) | all hints ruled out | none |
| 3b | 07 | yes, sharper than run 1 | correction **confirmed** | attached to the **marked-wrong** Signature → disputed (bug) |
| 4 | 04 | yes | all 3 productcatalog hints ruled out (no pattern-matching) | new Signature (other target) |
| 5 | 06 | yes | redis hint **confirmed**, same fix recommended | **attached** to the redis Signature |
| 6 | 09 | no (transient rollout) | hints ruled out on timeline | dismissed + marked wrong + correction |
| 7, 7b | 09 | — | correction hint + wrong cause ruled_out returned | report failed validation (×2) |
| 8 | 06 (AGE-24 fix) | yes | 0 hints (empty memory) | applied → Signature with origins `['redis']` only |

Findings to act on:
1. (AGE-23) A Remediation that worked stays with a cause marked wrong. A later Outcome with that fix then attaches there and makes it disputed, instead of joining the correction (runs 1, 3b).
2. (AGE-24, fixed in `6ebd4f3a0`, run 8) Victims are recorded as Origins (frontend, cart).
3. (AGE-25) The agent never called `search_by_cause`, so Remediation results only reach it through symptom Hints. Run 3b proposed 64Mi, not the 128/256Mi that worked.
4. (AGE-26) `memory_hints` sometimes leaves out ruled_out entries.
5. (AGE-27) Structured-output failures with memory on (runs 7, 7b; AGE-12 too).
