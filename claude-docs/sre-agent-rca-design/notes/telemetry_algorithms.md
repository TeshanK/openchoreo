# Classical telemetry pre-processing algorithms for an LLM RCA agent (metrics onset, log templates, traces, fusion)

Context: OpenChoreo SRE agent `agents/sre-agent/src/agent/middleware/output_transformer.py` (read 2026-12-18). Current behaviour:
- Metrics (`_detect_anomalies`): global z-score with `np.mean`/`np.std` (ddof=0) over the whole window, including the spike, threshold 3. It is OR-ed with a >50% point-to-point change. It outputs only `spike_count`, `max_spike_magnitude` and `largest_drop`. It reports no timestamp of onset and no baseline comparison.
- Logs (`_process_logs`): grouped by `componentName`, and every line is rendered.
- Traces (`_build_span_tree`): one DFS-rendered tree per trace. Children are found by an O(n) scan per span, so the build is O(n^2). It computes no critical path, self-time or error origin.

Research budget note: about 20 tool calls, done 2026-12-18. Items marked "(background, not re-verified this session)" are standard textbook knowledge with no fetched source. The report writer should treat them as such.

## 1. Metric onset / change detection on short, noisy windows

### Takeaway
The current global z-score is mathematically incapable of flagging many real incidents. With ddof=0 the largest possible |z| in a window of n points is sqrt(n-1), so a spike can never exceed 3 when n ≤ 10. A sustained step covering k of n points scores sqrt((n-k)/k), so it is never flagged once it covers ≥10% of the window, however large it is. Replace it with (a) robust median/MAD (or median/IQR) scoring against a pre-incident baseline segment, and (b) a change-point method (PELT with l2/l1 cost, or BOCPD) that yields an explicit onset index. BARO (FSE 2024) shows BOCPD-for-onset plus median/IQR scoring is both the most accurate and the most robust to onset error on the standard benchmarks.

### Cited Findings
- **Masking effect, verified numerically this session** (python, population std as `np.std` uses). One infinite spike in n points gives max |z| = sqrt(n-1): n=10 → 3.0 (not >3), n=11 → 3.16, n=60 → 7.68. A step of height h on the last k of n points gives |z| = sqrt((n-k)/k), independent of h: n=60, k=15 → 1.73; k=6 → 3.0; k=5 → 3.32; n=120, k=30 → 1.73. A 15-minute CPU plateau at the end of a 1-hour, 60-point window can therefore never pass threshold 3. This is a derivation, not a literature claim (Shiffler 1988 is the classical reference for the sqrt(n-1) bound; not fetched).
- **BARO** (Pham, Ha, Zhang; arXiv 15 May 2024; FSE'24) — [arXiv](https://arxiv.org/abs/2405.09330); details from [ar5iv full text](https://ar5iv.labs.arxiv.org/html/2405.09330)
  - Onset detection uses multivariate Bayesian Online Change Point Detection. The run-length prior is geometric/discrete exponential, and the likelihood is Gaussian with an inverse-Wishart prior (N0 = m·n, V0 = σ̂²·I). It runs only on latency and error metrics, and the first change point is taken as the anomaly time t̂_A.
  - Ranking uses "RobustScorer". For each metric it learns the median and IQR on [t0, t̂_A), computes a = |x − median|/IQR on the anomalous period, and ranks by max(a). It uses no p-values and is distribution-free and scale-equivalent.
  - Anomaly-detection F1 on Online Boutique / Sock Shop / Train Ticket was BARO 0.82/0.75/0.81, N-Sigma 0.70/0.72/0.67, SPOT 0.69/0.69/0.67, UniBCP 0.67/0.66/0.67 and BIRCH 0.40/0.05/0.39. Each system had 100 cases: CPU hog, memory leak, network delay and packet loss, each injected into 5 services.
  - Coarse root-cause Avg@5 on Online Boutique / Sock Shop / Train Ticket: BARO 0.86/0.95/0.81, CIRCA 0.77/0.95/0.70 (CIRCA was given the true injection time), RCD ≈0.48/0.48/0.06, ε-Diagnosis ≈0.24/0.46/0.01, random dummy 0.25/0.38/0.07.
  - Sensitivity sweep with t_bias from −40 to +40 around injection: BARO and ε-Diagnosis stayed stable, while N-Sigma and CIRCA degraded when detection was late. The authors attribute this to mean/std being sensitive to the outliers themselves, which is the same masking problem the current middleware has.
  - Runtime: RobustScorer takes about 0.01 s. Multivariate BOCPD detection averaged 44.8 s, 30 s and 173 s per case (UniBCP took 820–3,292 s). Multivariate BOCPD is too slow for interactive use at that dimensionality, but scoring is instant.
- **ASE'24 study of 21 causal RCA methods** (Pham, Ha, Zhang; arXiv 2408.13729) — [arXiv HTML](https://arxiv.org/html/2408.13729v1)
  - The graph-free NSigma and BARO are competitive with, and often better than, causal-graph methods. Most PC/FCI/Granger/LiNGAM + PageRank/random-walk methods perform near a random baseline.
  - NSigma and BARO take about 0.01 s per case. CIRCA takes about 3,792 s on Train Ticket.
  - NSigma and CIRCA degrade significantly with about one minute of failure-time misspecification. BARO, RCD and ε-Diagnosis are robust to it, which the paper credits to median/IQR testing.
  - More data does not rescue NSigma or CIRCA under misspecification, but it helps BARO.
- **ruptures PELT** — [ruptures docs](https://centre-borelli.github.io/ruptures-docs/user-guide/detection/pelt/)
  - Exact optimal segmentation with pruning, average cost O(C·K·n).
  - Parameters are `model` ("l1", "l2", "rbf"), `min_size`, `jump`, and `pen` (passed to `predict`). Example: `rpt.Pelt(model="l1", min_size=3, jump=5).fit(signal).predict(pen=3)`.
  - The piecewise-constant `l2` model is noticeably faster than linear or AR costs. Raising `min_size`/`jump` reduces compute.
  - The docs give no guidance on choosing the penalty.
- **SPOT/DSPOT** (Siffer et al., KDD 2017) fit Peaks-Over-Threshold (generalized Pareto) to set thresholds automatically from a risk level q. DSPOT adds drift handling. The reference implementation is on PyPI as `ads-evt` — [ads-evt on PyPI](https://pypi.org/project/ads-evt); [paper PDF](https://www.eecs.yorku.ca/course_archive/2017-18/F/6412/reading/kdd17p1067.pdf). In BARO's benchmark, SPOT's AD F1 (0.67–0.69) was slightly below N-Sigma and well below BOCPD-based BARO ([ar5iv](https://ar5iv.labs.arxiv.org/html/2405.09330)).

### Inferences
- **Recommended default for a single series of 30–500 points** (median/MAD is background, not re-verified this session):
  1. Pick a baseline segment, ideally the same-length window immediately before the alert or a seasonal one (yesterday or last week at the same time). The second Prometheus query is cheap.
  2. Compute robust scores r_t = (x_t − median_b) / (1.4826·MAD_b), with a floor on MAD (for example max(MAD, 1% of median, a small absolute epsilon)) so constant baselines do not give infinite scores. Use IQR/1.349 as an alternative.
  3. Flag a point when |r| > 3.5 to 5. Flag the series when at least m consecutive points exceed the threshold (m = 2–3 at 30 s steps), which suppresses single-scrape noise.
  4. Take the onset as the first point of that run. Refine it with a CUSUM on r_t: S_t = max(0, S_{t-1} + r_t − k) with k ≈ 0.5–1. The last time S was 0 before the alarm is the onset estimate.
  - Cost is O(n), well under 1 ms for thousands of points.
- **When no baseline is available** (the window only contains the incident): run PELT (`l2`, min_size 3–5) or binary segmentation with a BIC-like penalty pen ≈ 2·σ̂²·log n, where σ̂ is estimated robustly from MAD of first differences divided by sqrt(2).
  - Take the first breakpoint whose segment-mean shift exceeds about 3σ̂ as the onset.
  - Report direction, magnitude (post-median minus pre-median, and the ratio), and the onset timestamp.
  - Hampel filtering (rolling median ± 3·1.4826·MAD, window 5–11) is the right tool for isolated spikes, not level shifts. Use it to clean series before PELT.
- **BOCPD (univariate, Gaussian-unknown-mean/var, constant hazard ≈ 1/100–1/250)** gives a probabilistic onset and is what BARO used. It costs O(n·R) per series (R = run-length truncation), so it is fine univariately for hundreds of points. Multivariate BOCPD over many metrics was 30–170 s per case in BARO, which is not interactive.
- **Keep the >50% point-to-point rule but guard it.** It catches steps the z-score misses, but on near-zero series (idle CPU around 0.001 cores) it fires on noise. Gate it with an absolute minimum delta, and require the change to persist (post-segment median vs pre-segment median) rather than being a single diff.
- **SPOT/DSPOT** need a calibration set of roughly 1,000+ points to fit the GPD tail. That suits a long-running detector but not a per-query window of 60 points, so it is not recommended for the middleware.
- **Seasonal decomposition (STL)** needs at least two full periods, for example 2 days of data at 1-day seasonality. That rarely fits minutes-to-hours windows. A same-window-last-week baseline is the cheap substitute.
- **Output per (component, metric):** onset_ts, direction, robust_score_max, pre_median, post_median, ratio, and persistence (points above threshold). That is about 1 line each.

### Gaps
- No fetched source gave published benchmark numbers for Hampel/MAD, CUSUM or PELT on microservice-fault data specifically. N-Sigma (mean/std on a baseline) is the closest benchmarked analogue.
- SPOT default parameters (q, initial quantile, calibration length) were not retrieved.
- No source evaluated minimum window length needed per method. The n ≥ 11 bound for z = 3 is derived, not cited.

## 2. Comparing incident vs baseline windows (two-sample tests, effect sizes, multiple testing)

### Takeaway
The evidence favours ranking by a robust effect size (max or median of |x − median_baseline|/IQR_baseline) over p-values. BARO's nonparametric median/IQR scoring beat mean/std (N-Sigma) and was far more robust to onset misplacement. With hundreds of series, rank-then-threshold is preferable to per-series hypothesis tests. If tests are used, control the false discovery rate.

### Cited Findings
- BARO's root-cause step uses no p-values. It ranks metrics by max |x − median|/IQR over the anomalous period, with median and IQR fitted on the normal period ([ar5iv BARO](https://ar5iv.labs.arxiv.org/html/2405.09330)). The arXiv abstract calls it a "nonparametric statistical hypothesis test" that is less sensitive to anomaly-detection errors ([arXiv](https://arxiv.org/abs/2405.09330)).
- Median/IQR testing is credited for BARO's robustness to failure-time misspecification. Mean/std-based NSigma and CIRCA lose significant accuracy with about one minute of error ([ASE'24 study](https://arxiv.org/html/2408.13729v1)).
- In RCAEval RE2 on Train Ticket, metric-only BARO reached AC@1 0.67 / Avg@5 0.80 and multi-source BARO 0.69 / 0.81. Statistically heavier CIRCA scored AC@1 0.32 and RCD 0.09 ([RCAEval HTML](https://arxiv.org/html/2412.17015v5)).

### Inferences
- **Recommended per-series statistics** (Mann–Whitney/KS/AD/BH/Cliff's δ are background, not re-verified this session):
  - Primary ranking: robust effect score (BARO-style) = max over the incident window of |x − med_b|/IQR_b. Also report the post/pre median ratio.
  - Secondary: Cliff's δ or the common-language effect size from Mann–Whitney U, which is bounded in [−1, 1] and easy for an LLM to read.
  - Tests: `scipy.stats.mannwhitneyu` (shift in location), `ks_2samp` (any distribution change) and `anderson_ksamp` (more tail-sensitive). All are O(n log n) and run in microseconds to milliseconds at these sizes.
- **Autocorrelation:** metric samples at 15–60 s steps are strongly autocorrelated, so p-values from these tests are anti-conservative because effective n is much smaller than n. Use them for ordering, not as calibrated significance.
- **Multiple testing:** with hundreds of series, apply Benjamini–Hochberg at q = 0.05–0.1 if p-values are surfaced. Better still, report the top-K by effect size and give the LLM the count of series examined, so it knows the selection was from many.
- **Baseline choice matters more than the test.** Prefer an immediately-preceding window of equal length, then a seasonal one. Reject a baseline when it already contains an onset, checked with the same change-point method.

### Gaps
- No benchmark directly compared KS vs Mann–Whitney vs Anderson–Darling for microservice RCA. That ranking is unsourced.
- No source quantified the FDR impact on RCA accuracy.

## 3. Log parsing and template diffing

### Takeaway
Use Drain3 (streaming Drain) with regex masking. Drain is still the best statistical parser on grouping accuracy in the Loghub-2.0 benchmark (ISSTA 2024), it was one of only seven parsers to finish all 14 large datasets, and it is fast enough for tens of thousands of lines interactively. LLM parsers (LILAC, LogParser-LLM) are more accurate on template-level metrics but add LLM calls. That is unnecessary for diffing, since stable grouping matters more than perfect templates. Mine templates on a baseline window and the incident window, then diff: new templates, count ratios, and error-level first.

### Cited Findings
- **Loghub-2.0** (Jiang et al.; arXiv Aug 2023; ISSTA 2024) — [arXiv](https://arxiv.org/abs/2308.10828); details from [HTML v2](https://arxiv.org/html/2308.10828v2)
  - 14 datasets averaging about 3.6M lines each; 15 parsers re-evaluated.
  - Drain is "the most performant parser" with the highest average GA and FGA. Semantic parsers (UniParser, LogPPT) have higher PA and FTA but lower GA/FGA.
  - Only seven parsers finished all datasets within 12 h: Drain, IPLoM, LFA, LogCluster, LogSig, UniParser and LogPPT. LenMa and LogMine could not handle the large sets, and LogPPT needs a GPU.
  - Moving from Loghub-2k to 2.0, Drain's average FGA fell from about 0.75 to about 0.55, and LogPPT's FTA from about 0.64 to about 0.5. Parsers are worse on rare templates (lower PA/FTA) and on templates with ≥5 parameters (FGA ≤ 0.03 for statistical parsers, 0.16 for LogPPT).
  - Brain and Spell were not among the 15 evaluated in the text read.
- **Drain3** (logpai, GitHub) — [repo](https://github.com/logpai/Drain3)
  - Parameters: `sim_th` (default 0.4), `depth` (default 4, min 3), `max_children` (default 100), `max_clusters` (default unlimited, LRU eviction), `extra_delimiters` (e.g. `['_', ':']`), `parametrize_numeric_tokens`, and `[MASKING]` regex rules with `mask_with` names applied before Drain.
  - API: `add_log_message` returns `change_type` ∈ {cluster_created, cluster_template_changed, none} plus `cluster_id`, `cluster_size` and `template_mined`. `match()` runs inference only, with no new clusters. `extract_parameters()` returns parameter values.
  - Persistence: Kafka, Redis, file, memory or none.
- **LILAC** (Jiang et al.; arXiv Oct 2023; FSE 2024) uses ICL with hierarchical candidate sampling plus an adaptive parsing cache. It reports +69.5% average FTA-F1 over the state of the art, cuts LLM queries by orders of magnitude, and has efficiency "comparable to the fastest baseline" ([arXiv](https://arxiv.org/abs/2310.01796v3)).
- **LogParser-LLM** (arXiv Aug 2024; KDD 2024) needs about 272.5 LLM invocations on average per LogPub dataset (about 3.6M logs) and reports 90.6% F1 grouping accuracy and 81.1% parsing accuracy. It supports online parsing and needs no hyper-parameter tuning ([arXiv](https://arxiv.org/abs/2408.13727)).
- **SimpleRCA's log channel** is just error-keyword counts. It is part of a heuristic that matched or beat SOTA on several public benchmarks, e.g. Top@1 0.83 vs BARO 0.50/0.00 on RE3-TT/RE3-SS ([arXiv 2510.04711v2](https://arxiv.org/html/2510.04711v2)).

### Inferences
- **Recommended pipeline:**
  1. Normalise each line: strip timestamp and level prefix, then mask UUID, hex IDs ≥8 chars, IPv4/6, URLs/paths, numbers with units, durations, emails and quoted strings, using Drain3 `[MASKING]`.
  2. Fit Drain3 with `sim_th` 0.4–0.5, `depth` 4, `max_children` 100 and `max_clusters` about 1,000 on the baseline window, then the incident window. Record per-template counts per window and per component.
  3. Emit:
     - New templates: present in the incident window and absent from the baseline.
     - Templates whose rate ratio (incident/baseline, Laplace-smoothed (c+1)/(b+1), normalised by window length) is ≥ 3–5 and whose absolute count is ≥ some floor.
     - Vanished templates, for example heartbeat or "request completed" lines that stopped.
     - First-seen timestamp per new template, which is a log onset aligned with metric onset.
  4. Rank by severity (ERROR/FATAL, exception/stack-trace keywords, HTTP 5xx), then novelty, then ratio. Render 1 exemplar line plus count per template, not all lines.
- **Compression and cost:** this typically shrinks thousands of lines to tens of template rows. Pure-Python Drain throughput is commonly reported in the low tens of thousands of lines per second (background estimate, not benchmarked this session), so 10–50k lines should take about 1–3 s. Benchmark locally.
- **Template-ID stability:** the middleware is stateless per tool call, so build the baseline and incident clusters in one TemplateMiner instance per invocation. Alternatively, persist a per-component miner (Drain3 file or Redis persistence) so template IDs are stable across queries and can feed agent memory.
- **Choosing a parser:** the Loghub-2.0 failure modes (rare templates, parameter-heavy templates) argue for aggressive pre-masking over tuning `sim_th`. LLM parsers are only worth it if template text will be shown to users or stored long-term, and the LILAC-style cache keeps their cost low.
- **Error-line priority without parsing:** level field plus keyword regex (error|exception|fail|timeout|refused|OOM|panic|5\d\d) is cheap. The SimpleRCA results suggest it carries much of the signal on public benchmarks.

### Gaps
- Brain, Spell and IPLoM exact accuracy numbers on Loghub-2.0 were not retrieved: the paper's numbers are in a figure, and Brain was not among the parsers evaluated.
- No measured Drain3 throughput was found. The figure above is an estimate.
- No paper found evaluating "new templates vs baseline" diffing specifically for RCA accuracy.

## 4. Trace analysis: critical path, self time, error origin, (service, operation) aggregation, trace RCA algorithms

### Takeaway
Compute three deterministic artefacts from the span tree:
- the critical path, using the Jaeger/CRISP last-finishing-child algorithm;
- exclusive (self) time per span, aggregated by (service, operation) and compared against a baseline;
- the error origin, the deepest erroring span with no erroring descendants.

Aggregate across many traces rather than rendering each tree. Among published trace RCA methods, TraceRCA (spectrum and Jaccard over abnormal vs normal traces) is the strongest in RCAEval (AC@1 0.66 on Train Ticket RE2). MicroRank is consistently weak. A simple "3× P95 latency" trace rule is competitive on public benchmarks.

### Cited Findings
- **Critical path, Jaeger UI implementation:** start at the root and iterate over last-finishing children (LFCs), recursing into each LFC. On return, walk backward and pick the child that finished just before the current LFC started ([jaeger-ui PR 1975](https://github.com/jaegertracing/jaeger-ui/pull/1975/files)).
- **Uber CRISP:** compute the critical path by replaying the trace in reverse from the end of the top-level span. Jaeger distinguishes child-of (parent waits) from follows-from relations, and fire-and-forget children need special handling ([Uber CRISP blog](https://www.uber.com/blog/crisp-critical-path-analysis-for-microservice-architectures/) via [mirror](https://eng.uber.com/crisp-critical-path-analysis-for-microservice-architectures?ref=refind)).
- **Asynchronous calls:** Yandex docs warn that LFC assumes the parent waits, so the critical path "may be calculated incorrectly" for asynchronous calls ([Yandex Monium docs](https://docs.yandex.cloud/int/en/monium/traces/operations/critical-path.md)).
- **TraceRCA** (secondary description in a 2024 survey):
  - Computes per-invocation mean and std of "effective metrics" in a normal period and marks a trace abnormal when anomaly severity exceeds a threshold.
  - Scores suspicious microservice sets with a Jaccard index: the share of abnormal traces through the set vs the share of abnormal among traces through the set.
  - An in-set score demotes services that have both abnormal incoming and outgoing calls, since they are likely propagation victims ([survey arXiv 2407.01710](https://arxiv.org/pdf/2407.01710)).
  - CHASE (2024) describes TraceRCA as decision-tree based, which conflicts with the survey ([CHASE](https://arxiv.org/pdf/2406.19711)). The original IWQoS 2021 paper was not retrieved.
  - The original paper self-reports top-1 accuracy 44.8% above unsupervised baselines ([IEEE 9521340](https://ieeexplore.ieee.org/abstract/document/9521340)).
- **RCAEval** (Pham et al.; arXiv Dec 2024, v5 Feb 2025) — [HTML](https://arxiv.org/html/2412.17015v5)
  - Train Ticket RE2 results: TraceRCA AC@1 0.66, AC@3 0.79, Avg@5 0.77; MicroRank 0.16, 0.37, 0.31. TraceRCA is particularly strong on DELAY faults.
  - Datasets:
    - RE1: 375 cases, metrics only.
    - RE2: 270 cases, metrics+logs+traces; 8.6–26.9M logs and 39.6–76.7M traces per system.
    - RE3: 90 code-level-fault cases.
  - Systems: Online Boutique (12 services), Sock Shop (15) and Train Ticket (64). All are synthetic benchmark systems with injected faults.
- **Mint** (arXiv 2411.04605) evaluated 56 injected faults on OnlineBoutique/TrainTicket. With standard head sampling, top-1 was low for all three methods, TraceAnomaly best at about 0.28 on OB, and MicroRank weakest. Better trace collection lifted all three to about 0.5–0.7. MicroRank and TraceRCA need enough common-case traces for spectrum analysis ([Mint](https://arxiv.org/pdf/2411.04605)).
- **Fault-propagation-aware benchmark** (arXiv 2510.04711, v2 Dec 2025; Train Ticket, 50 services, 1,430 validated cases, 25 fault types):
  - Top@1/Top@3: MicroRCA 0.37/0.50, Baro 0.36/0.50, MicroDig 0.35/0.61, MicroHECL 0.34/0.34, SimpleRCA 0.28/0.60, MicroRank 0.04/0.18, Nezha 0.04/0.08, Eadro (test set) 0.16/0.16. The mean Top@1 across methods is 0.21.
  - SimpleRCA's trace rule is "3× P95 latency" ([arXiv HTML](https://arxiv.org/html/2510.04711v2)).

### Inferences
- **Implementation sketch** (O(n log n) per trace; it also fixes the O(n²) child scan by building a `children` dict once). Background algorithms, not re-verified this session:
  - **Self time:** span duration minus the length of the union of child intervals clipped to the parent interval. Use the union, not the sum, so parallel or overlapping children are not double-subtracted. Sort child intervals and merge.
  - **Critical path:** LFC walk. Starting at t_end = parent end, repeatedly choose the child with the max end ≤ t_end, recurse, then set t_end = that child's start. Self-time gaps between chosen children are attributed to the parent.
    - Treat children whose end > parent end (fire-and-forget or follows-from, kind PRODUCER/CONSUMER, or OTel links) as off-path, and flag them as async.
    - Clip for clock skew: a child starting before its parent is shifted or clipped and flagged.
  - **Error origin:** among spans with status ERROR (or http.status_code ≥ 500, or an exception event), pick spans none of whose descendants are ERROR. Report service, operation, status message and exception.type. Where several exist, rank by count across traces.
  - **Aggregate across the trace set** by (service, operation, maybe peer.service):
    - count, error rate, p50/p95 of duration and of self time, and share of critical path;
    - compare to the baseline window with the same robust score as section 1, or SimpleRCA-like "p95 > 3× baseline p95";
    - TraceRCA-style spectrum score per service: Jaccard of (traces through the service) with (abnormal traces), where abnormal means duration robust-z > 3 or error.
- **Rendering budget:** render one exemplar trace tree (the slowest or the erroring one), trimmed to its critical path plus error spans, and give the LLM the aggregated table rather than N full trees.
- **Sampling caveat:** with head sampling there may be too few abnormal traces for spectrum methods (Mint). Report counts so the LLM knows when evidence is thin.

### Gaps
- Original TraceAnomaly (ISSRE 2020), MicroRank (WWW 2021), T-Rank and Sage (ASPLOS 2021) papers and their self-reported numbers were not fetched. Only third-party comparisons (Mint, RCAEval, 2510.04711) were.
- TraceRCA's exact mechanism is contradictory across secondary sources. Read the original paper before citing it.
- No source gave a definitive algorithm for critical path with async or follows-from spans, beyond the caveats noted.

## 5. Multi-signal fusion: one anomaly score + onset per component; what benchmarks say about simple methods

### Takeaway
On public synthetic benchmarks (Online Boutique, Sock Shop, Train Ticket), simple per-metric robust scoring beats or matches complex causal and deep multi-modal methods, and costs about 0.01 s:
- BARO (median/IQR plus onset);
- NSigma when the onset is exact;
- a threshold/keyword/P95 heuristic (SimpleRCA).

On a harder propagation-aware benchmark (2025), everything is weak (best Top@1 0.37), and simple methods remain mid-to-top of the pack. Fusing per-component evidence as max robust score per modality plus earliest onset is evidence-supported. Graph-causal fusion is not.

### Cited Findings
- **RCAEval RE2 Train Ticket:** multi-source BARO AC@1 0.69 / Avg@5 0.81 ≈ metric-only BARO 0.67 / 0.80 ≈ TraceRCA 0.66 / 0.77. PDiagnose scored 0.48 / 0.67, multi-source CIRCA 0.06 / 0.13 and multi-source RCD 0.10 / 0.54 Avg@5. BARO is weaker on network faults (DELAY, LOSS) than on resource faults. The authors call most results "moderate" ([RCAEval HTML](https://arxiv.org/html/2412.17015v5); [arXiv abs](https://arxiv.org/abs/2412.17015)).
- **ASE'24 causal-RCA study:** graph-free NSigma and BARO are competitive with or better than causal-graph methods. Most causal-discovery + PageRank variants are near random. Synthetic-data performance does not predict real-system performance ([arXiv 2408.13729](https://arxiv.org/html/2408.13729v1)).
- **2510.04711 (2025):**
  - SimpleRCA (metric thresholds, 3× P95 latency on traces, error-keyword counts on logs) matched or beat SOTA on several public datasets. RE3-TT: 0.83 vs BARO 0.50. Nezha-TT: 0.93 vs Nezha 0.87. Eadro-TT/SN still favoured Eadro (0.99/0.97 vs 0.81/0.83), attributed to train/test pattern overlap.
  - About 86% of cases in prior benchmarks show symptoms only in the injected service or none at all.
  - On the new 1,430-case benchmark, best Top@1 is 0.37. Deep multi-modal methods (Eadro, DiagFusion, Art, Nezha) were ≤0.16 Top@1 ([arXiv HTML](https://arxiv.org/html/2510.04711v2)).
- BARO's onset comes from BOCPD on latency and error metrics only, with the first change point as t̂_A. It then scores all metrics relative to pre-t̂_A median/IQR ([ar5iv](https://ar5iv.labs.arxiv.org/html/2405.09330)).

### Inferences
- **Recommended per-component evidence record** (deterministic, testable):
  ```
  component, onset_ts = min over signals(onset), first_signal (metric|log|trace),
  metric_score  = max robust score over its metrics (+ which metric, direction, ratio),
  log_score     = new ERROR templates count / max template rate ratio,
  trace_score   = max over (svc,op) robust p95 self-time score, error-origin count,
  combined      = max or weighted sum of per-modality scores, normalised to [0,1] by a squash such as 1 - exp(-s/5)
  ```
  - Rank components by `combined`, tie-broken by the earliest onset. Earliest onset is a weak but common root-cause cue, because downstream victims usually lag.
  - Emit the top 5 with 1–3 lines of evidence each, plus "examined N components / M series" for calibration.
- **Avoid causal-graph fusion (PC, Granger, random walk).** The benchmark evidence says it adds latency (minutes to hours) without accuracy. CIRCA-style regression on a known call graph is the only graph method with decent numbers, and it is slow.
- **Production caveat:** all quantitative evidence above comes from synthetic microservice benchmarks with injected faults. 2510.04711 argues these are oversimplified (shallow call graphs, local symptoms, low QPS). Treat absolute numbers as optimistic.
- **Matching OpenChoreo's alert-driven flow:** the alert time gives an approximate t_A. That favours BARO-style scoring, which is robust to ±onset error, over NSigma, which needs exact onset.

### Gaps
- CIRCA, RCD, Eadro and Nezha original papers were not fetched. Their own reported fusion details and numbers are not in these notes beyond third-party benchmark numbers.
- There is no production (non-synthetic) benchmark evidence for any of these fusion approaches. The only production-flavoured data mentioned is AIOps-2021 in 2510.04711.
- No study found that evaluates telemetry pre-processing specifically as input for LLM RCA agents, as opposed to standalone RCA.

## 6. Practical implementation: Python libraries and interactive performance

### Takeaway
Everything recommended runs sub-second in pure numpy/scipy except Drain3 on very large log sets and multivariate BOCPD. Library choices:
- numpy/scipy for robust stats and tests;
- `ruptures` (PELT/BinSeg, `l2` cost) for change points;
- `drain3` for templates;
- a hand-rolled O(n) CUSUM and an O(n log n) span-tree pass.

Avoid multivariate BOCPD and causal discovery in the middleware.

### Cited Findings
- NSigma and BARO's RobustScorer take about 0.01 s per case. CIRCA and CausalRCA take 1,300–3,800 s on Train Ticket ([ASE'24 study](https://arxiv.org/html/2408.13729v1); [BARO ar5iv](https://ar5iv.labs.arxiv.org/html/2405.09330)).
- BARO's multivariate BOCPD detection averaged 30–173 s per case, with a maximum of about 7 min on Train Ticket ([BARO ar5iv](https://ar5iv.labs.arxiv.org/html/2405.09330)).
- ruptures PELT is O(C·K·n) on average. The `l2` cost is faster than linear or AR costs, and `min_size`/`jump` trade accuracy for speed ([ruptures docs](https://centre-borelli.github.io/ruptures-docs/user-guide/detection/pelt/)).
- Drain3 offers `max_clusters` LRU bounding and parameter-regex caching, with masking speedups in v0.8.4 ([Drain3 repo](https://github.com/logpai/Drain3)). In Loghub-2.0, Drain finished all 14 datasets (about 3.6M lines each) where 9 of 15 parsers did not within 12 h ([Loghub-2.0 HTML](https://arxiv.org/html/2308.10828v2)).
- `ads-evt` packages the original SPOT/DSPOT code ([PyPI](https://pypi.org/project/ads-evt)).
- SimpleRCA ran orders of magnitude faster than most SOTA methods, except Baro ([arXiv 2510.04711](https://arxiv.org/html/2510.04711v2)).

### Inferences
- **Library mapping:**

  | Signal | Algorithm | Library | Complexity | Expected time |
  |---|---|---|---|---|
  | Metric robust score | median/MAD or IQR vs baseline | numpy | O(n) | <1 ms per series |
  | Metric onset | robust-z run + CUSUM refine | numpy | O(n) | <1 ms |
  | Metric onset (no baseline) | PELT `l2` / BinSeg | ruptures | O(n) to O(n²) worst case | ms at n ≤ 2k |
  | Univariate BOCPD (optional) | Adams–MacKay | hand-rolled or `bayesian_changepoint_detection` | O(n·R) | tens of ms |
  | Baseline vs incident | Mann–Whitney, KS, Cliff's δ | scipy.stats | O(n log n) | <1 ms |
  | Log templates | Drain3 + masking | drain3 | about O(L·tokens) | about 1 s per 10–50k lines (estimate) |
  | Trace stats | self time, LFC critical path, error origin | pure Python | O(S log S) | ms per 1k spans |

  River (`river.anomaly`, `river.drift` ADWIN/PageHinkley) and statsmodels (STL, Holt-Winters) fit long-running streaming detectors rather than the per-tool-call middleware. STL needs ≥2 seasonal periods.
- **Testability:** each function is pure (arrays in, dataclass out), so golden tests can use synthetic step, spike, ramp and noise series with known onset indexes. Assert onset error ≤ 1–2 steps. This directly targets the masking failure documented in section 1.
- **Dependency footprint:** `ruptures` and `drain3` are small pure-Python/C-extension packages. `drain3` pulls `jsonpickle` and `cachetools` (background, not re-verified this session).

### Gaps
- No measured latencies were found for Drain3 or ruptures on comparable hardware. Figures in the table are estimates to be benchmarked locally.
- River and statsmodels docs were not fetched this session. Their suitability claims are background knowledge.
