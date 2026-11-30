"""Static checks on the fault catalog (evals/faults/). Runs without Docker, so CI catches a broken
fault definition before anyone spends an eval run on it. Running the faults themselves needs Docker:
see evals/faults/README.md."""

from pathlib import Path

import pytest
import yaml

from contracts import FaultSpec
from contracts.catalog import REMEDIATION_ACTIONS
from executor.remediation import IdempotencyStore, Remediator

FAULTS_DIR = Path(__file__).resolve().parents[1] / "evals" / "faults"
FAULT_DIRS = sorted(p for p in FAULTS_DIR.iterdir() if p.is_dir())


def _spec(fault_dir: Path) -> FaultSpec:
    return FaultSpec.model_validate(yaml.safe_load((fault_dir / "fault.yaml").read_text()))


SPECS = {d.name: _spec(d) for d in FAULT_DIRS}


def test_there_are_faults():
    assert len(FAULT_DIRS) >= 12


@pytest.mark.parametrize("fault_dir", FAULT_DIRS, ids=lambda p: p.name)
def test_fault_definition_is_valid(fault_dir: Path):
    spec = FaultSpec.model_validate(yaml.safe_load((fault_dir / "fault.yaml").read_text()))
    assert spec.id == fault_dir.name, "folder name must equal the fault id"
    assert spec.expected_fix in REMEDIATION_ACTIONS
    for script in (spec.inject, spec.oracle, spec.reset):
        path = fault_dir / script
        assert path.is_file(), f"missing {path}"
        assert path.stat().st_mode & 0o111, (
            f"{path} is not executable (git update-index --chmod=+x)"
        )
        assert path.read_text().startswith("#!/usr/bin/env bash")


def test_fault_ids_are_unique():
    ids = [yaml.safe_load((d / "fault.yaml").read_text())["id"] for d in FAULT_DIRS]
    assert len(ids) == len(set(ids))


def test_every_category_is_covered():
    # The eval should cover every kind of failure in INTERFACES §5.1, not 12 variants of one.
    cats = {spec.category for spec in SPECS.values()}
    assert cats == {"resource", "config", "dependency", "network", "deploy"}


@pytest.mark.parametrize("fault_id", sorted(SPECS))
def test_expected_fix_passes_the_executor_policy(fault_id: str):
    # The expected fix must be something the executor would actually run on this target (enabled
    # action, allowed service/file/range/tag in src/executor/remediation.yaml). Otherwise the
    # scripted baseline gets refused and an LLM agent that finds the right fix can't apply it.
    # _plan() only validates and builds the steps; nothing runs, so the runner isn't needed.
    spec = SPECS[fault_id]
    remediator = Remediator(runner=None, approval_key=b"k" * 32, store=IdempotencyStore())  # type: ignore[arg-type]
    assert spec.expected_fix in remediator.policy.enabled_actions
    steps = remediator._plan(spec.expected_fix, dict(spec.expected_params))
    assert steps, f"{fault_id}: no steps planned for {spec.expected_fix}"


def test_repeats_point_at_an_earlier_fault_with_the_same_fix():
    # A memory-ablation pair only means something if the earlier incident exists and was fixed
    # the same way: then a recalled episode is relevant evidence, not a coincidence.
    repeats = {fid: s for fid, s in SPECS.items() if s.repeat_of}
    assert len(repeats) >= 2, "need memory-ablation pairs (repeat_of)"
    for fid, spec in repeats.items():
        first = SPECS.get(spec.repeat_of)
        assert first is not None, f"{fid}: repeat_of {spec.repeat_of} is not a fault"
        assert first.repeat_of is None, f"{fid}: chains of repeats aren't supported"
        assert (first.expected_fix, first.expected_params) == (
            spec.expected_fix,
            spec.expected_params,
        ), f"{fid}: a repeat must have the same fix as {spec.repeat_of}"
