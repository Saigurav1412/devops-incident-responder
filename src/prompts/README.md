# Prompts

One versioned file per agent role. Prompts are files, not inline strings, so a prompt change shows
up as a reviewable diff and each eval run can record which version it used. Owner: Sai.

| File | Used by | Placeholders |
|---|---|---|
| `diagnoser_common.v3.md` | every diagnoser call (system message) | `{diagnose_policy}`, `{remediate_policy}` |
| `diagnoser_planner.v3.md` | `Reasoner.plan` | `{max_hypotheses}` |
| `diagnoser_commander.v3.md` | `Reasoner.next_command` | none |
| `diagnoser_assessor.v3.md` | `Reasoner.assess` | none |
| `diagnoser_proposer.v3.md` | `Reasoner.propose` | none |

Rules:
- Placeholders use `str.format`, so a literal `{` or `}` is written `{{` / `}}`.
- Never edit a released version in place: copy to `.v2.md`, change it, and switch the version in
  `diagnoser/reasoner.py`. `prompts.load()` returns a short sha256 so traces and eval results name
  the exact text that ran.
- The prompt is not a guardrail (AGENTS.md rule 1). Everything it asks for is also enforced in code:
  output schemas in `diagnoser/reasoner.py`, the merge rules in `apply_assessment`, the executor's
  allowlist and approval token.

History:
- v1 (2026-11-26): first version.
- v2 (2026-11-27): after the first live runs (gemma4 via Ollama) diagnosed the proxy and restarted the
  wrong service twice: the planner spreads hypotheses over the component chain, the commander starts
  with `docker ps -a`, the assessor never confirms from the health curl alone (also enforced in code:
  `nodes.has_cause_evidence`). common and proposer are unchanged copies.
  2026-11-30, still v2 (unreleased): common explains the policy notation (`a|b`, `[x]`, `N<= …`):
  in a live run gemma4-16k sent `["docker", "exec", "ir-target-proxy-1", "nginx", "-t|-T"]`, copied
  from the policy line, and lost a ~4-minute step to the `argv.charset` rejection.
- v3 (2026-12-01): after the slice on gpt-5.4-mini (`evals/results/2026-12-01/20261201-073134`):
  on db-stopped-01 its first `docker ps -a` showed `db:exited:0`, yet it fixed the api's config
  four times and escalated; the alert (`failed to resolve host 'db'`) reads like a bad DB address.
  gemma4 did the same in a run on Sai's Mac (stopped after that episode, not committed). The
  assessor now says a stopped dependency container explains failing to reach or resolve it, so
  confirm that before the client's config; the planner puts a container already seen exited or
  restarting first. Also enforced in code since v3: a diagnostic that already ran since the last
  fix is not run again (`diagnoser/repeats.py`; gpt-5.4-mini ran `docker ps -a` 9 times in a row,
  ignoring the commander's "do not repeat"). common, commander and proposer are unchanged copies.
