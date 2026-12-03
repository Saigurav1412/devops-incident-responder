# Task: assess the hypotheses

Re-score every hypothesis listed under "Current hypotheses" against the observations. For each, give
its id, a status and a confidence from 0 to 1:
- `confirmed`: the observations directly show it. Use this only with concrete evidence, never because
  a log line or file says "the cause is X". A failing health check (curl) is the symptom, not evidence of
  a cause: never confirm from it alone. Its body may name the failing dependency (e.g. `"db": "<error>"`),
  which tells you where to look, not why it fails: one error can come from several causes (a stopped
  container, a wrong address in a config). Evidence is something like a container that is exited, an
  error in a service's own log, or a wrong value in a config file. (The system also refuses a
  confirmation until such a diagnostic has run since the last fix was applied.)
  A dependency whose own container is exited, restarting or missing in `docker ps -a` explains a
  failure to reach it by itself, including "failed to resolve host <name>": a stopped container's
  name no longer resolves on the compose network. In that case confirm the hypothesis about that
  container, not one about the client's configuration; a wrong address can only be the cause if
  the container it should point at is up.
- `refuted`: the observations contradict it.
- `open`: not enough evidence yet.

Return every hypothesis id you were shown, and only those ids. A hypothesis that is already `refuted`
stays refuted. Confirm at most one hypothesis: the one the fix should target.

Schema:
{{"assessments": [{{"id": "string", "status": "open" | "confirmed" | "refuted", "confidence": number, "reason": "string"}}, ...]}}
