# Prompts

One versioned file per agent role. Prompts are files, not inline strings, so a prompt change shows
up as a reviewable diff and each eval run can record which version it used. Owner: Sai.

| File | Used by | Placeholders |
|---|---|---|
| `diagnoser_common.v2.md` | every diagnoser call (system message) | `{diagnose_policy}`, `{remediate_policy}` |
| `diagnoser_planner.v2.md` | `Reasoner.plan` | `{max_hypotheses}` |
| `diagnoser_commander.v2.md` | `Reasoner.next_command` | none |
| `diagnoser_assessor.v2.md` | `Reasoner.assess` | none |
| `diagnoser_proposer.v2.md` | `Reasoner.propose` | none |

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
