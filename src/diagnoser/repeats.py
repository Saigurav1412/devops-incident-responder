"""Has this exact diagnostic already run since the last fix? (A repeat can't add evidence.)

WHAT: `is_repeat(command, observations)` is True when an observation after the last remediation
      already holds a diagnose request with exactly this argv, whatever its outcome (completed,
      failed or rejected).
WHY:  in the gpt-5.4-mini slice run (2026-12-01, `20261201-073134`, proxy-bad-upstream-01) the
      model chose `["docker", "ps", "-a"]` 9 times in a row and ran out of iterations; gemma4
      repeated `docker inspect` the same way. The commander prompt already said "do not repeat a
      command that was already run unless something has changed since", and both models ignored
      it, so the rule is enforced here in code (AGENTS.md rule 1).
HOW:  used twice. `LLMReasoner.next_command` treats a repeat as an invalid answer, so the model
      gets a repair turn telling it to pick something else or null. `DiagnoserNodes.diagnose`
      refuses to send a repeat to the executor at all, whatever the reasoner. A remediation
      changes the system, so commands before the last one don't count: after a fix, looking again
      is exactly right.
"""

from __future__ import annotations

from collections.abc import Sequence

from contracts import DiagnoseRequest, Observation


def is_repeat(command: Sequence[str], observations: Sequence[Observation]) -> bool:
    """True if `command` (exact argv) already ran after the last remediate observation."""
    argv = list(command)
    for observation in reversed(observations):
        if observation.skill == "remediate":
            return False  # everything older describes the system before the last fix
        request = observation.request
        if isinstance(request, DiagnoseRequest) and list(request.command) == argv:
            return True
    return False


# Shown to the model in its repair turn. It names no argv: the model's own text isn't echoed back.
REPEAT_PROBLEM = (
    "that exact command already ran since the last fix, and its result is in the observations; "
    "running it again adds no evidence. Choose a different command, or null if nothing else "
    "would help"
)
