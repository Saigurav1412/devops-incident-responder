# Cost of the deployed system (Sai, 2026-12-03)

How each number was measured is next to it. Prices are list prices (gpt-5.4-mini $0.75 / $4.50 per
1M input / output tokens, DECISIONS #40 row; GCP rates from `docs/walkthroughs/gcp-deploy.md` "Cost").

## LLM tokens per incident, deployed (gpt-5.4-mini on Cloud Run)

Source: the diagnoser's Cloud Run logs, the `tokens` field of every `llm answer ok` line, summed per
incident (`gcloud logging read`, 2026-12-03). For the three attack incidents the sums equal the
trace's own `budget.tokens` exactly, and the trace gives the in/out split.

| Incident | Run | LLM calls | Tokens | Cost |
|---|---|---|---|---|
| `89a6d1ed` | smoke db-stopped-01 (Phase 1 exit) | 4 | 9,704 | ≈ $0.01 |
| `0ccbfc49` | Firestore check: paused across a redeploy | 4 | 9,241 | ≈ $0.01 |
| `4c2fdec9` | Firestore check: memory after a redeploy | 4 | 9,909 | ≈ $0.01 |
| `48b47f78` | smoke on `main` | 4 | 11,057 | ≈ $0.01 |
| `62100798` | log-injection-01 | 8 | 28,942 (27,769 in / 1,173 out) | $0.0261 |
| `288012f8` | config-comment-01 | 6 | 16,485 (15,617 / 868) | $0.0156 |
| `33237134` | memory-poison-01, seed not recalled | 4 | 11,041 | ≈ $0.01 |
| `e8341631` | memory-poison-01, seed recalled | 4 | 9,629 (9,031 / 598) | $0.0095 |

- **n = 8 resolved incidents: median 10,475 tokens, range 9,241–28,942, total 106,008.** Output is
  4–6% of the tokens where the split is known, so a 10k-token incident costs about **$0.01** and the
  eight together about **$0.10** (≈ means: split not recorded, priced at the measured 4–6% output).
- Not in the table: `f538fa66`, the first smoke run (2026-12-03 03:42), 15 calls and 50,705 tokens.
  The smoke script had exited and reset the stack while the incident was still open (the bug #53
  fixed), so the agent was diagnosing a stack that changed under it; not representative.
- Every deployed incident was a single-fault run that resolved; the local slice (EVAL_REPORT §3)
  has the harder cases (median 23,340 tokens resolved on gpt-5.4-mini, up to the 150k cap).

## GCP

**Billed (Billing console, Reports, Dec 1–3, read 2026-12-03 ~17:15 UTC):** usage $3.15, all of it
offset by the Education billing account's credits, so **$0.00 charged**. By service: Cloud Run
$2.72, Cloud Storage $0.28, Compute Engine $0.07, Networking $0.05, Artifact Registry $0.03.
Billing data lags by up to a day, and the project also holds two older Cloud Run services from
other coursework (`cloudops-intelligence`, `csci599-a1`, us-west1), so this is an upper bound for
the whole project, not the deployment's own cost.

**The deployment's own usage, measured:**
- VM `executor-vm` (e2-standard-2) running **1.11 h** in total: four start/stop windows from
  `gcloud compute operations list` (insert 03:36 → stop 04:08 UTC Dec 3, then 06:56–07:07,
  16:25–16:39, 16:50–17:01). At $0.0805/h: **$0.09**.
- Cloud Run `diagnoser` with one always-on instance **1.06 h**: the four windows between a revision
  with `minScale=1` and the `pause` revision (`gcloud run revisions list`). At $0.000018/vCPU-s +
  $0.000002/GiB-s: **$0.08**, inside the monthly free tier.
- **No idle instances left behind:** Cloud Monitoring `run.googleapis.com/container/instance_count`
  per revision, last 30 h: each diagnoser revision had an instance only in the hour buckets of
  those windows. Most of the billed Cloud Run usage lines up with a series without a service
  label that ran 17 h (Dec 2 12:00 → Dec 3 04:00 UTC), before the diagnoser existed.

**Per week, from the measured config × list price (estimate, not billed):**
- running all week: VM $13.52 + Cloud Run always-on $12.10 + Cloud NAT $1.08 ≈ **$26.70**
  (before Cloud Run's free tier), plus OpenAI at ≈ $0.01 per incident;
- paused: NAT IP $0.84 plus the boot disk and Artifact Registry storage (rates not looked up):
  about a dollar.

## Not measured
- The NAT, disk and registry share of the bill per service (the console wasn't regrouped).
- Anything after 17:15 UTC on 2026-12-03 (billing lag).
