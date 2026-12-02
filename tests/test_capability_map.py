"""README's Capability-to-Code Map (scripts/capability_map.py) points at code that exists.

Line numbers move with every edit before the freeze, so only the symbols are checked here; the
line numbers are regenerated with `uv run python scripts/capability_map.py` (and checked exact
with `--check` after the freeze).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "capability_map", REPO / "scripts" / "capability_map.py"
)
cmap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cmap)

FEATURES = {
    "Planning + self-correction",
    "Terminal control (sandboxed)",
    "Human-in-the-loop (Slack)",
    "Long-term memory",
    "Multi-agent (A2A)",
}


def test_every_symbol_in_the_map_exists():
    missing = [f"{p}::{s}" for _, p, s, line in cmap.resolve() if line is None]
    assert not missing, missing


def test_all_five_features_are_mapped():
    assert FEATURES <= {c for c, _, _ in cmap.ENTRIES}


def test_the_readme_has_the_generated_section_and_its_symbols():
    text = (REPO / "README.md").read_text()
    assert cmap.START in text and cmap.END in text
    for _, ref, _ in cmap.ENTRIES:
        path, symbol = ref.split("::")
        assert f"`{symbol}`" in text and path in text, ref


def test_a_renamed_symbol_is_reported(tmp_path):
    (tmp_path / "m.py").write_text("class A:\n    def b(self): ...\n")
    got = cmap.resolve(
        [("x", "m.py::A.b", ""), ("x", "m.py::A.gone", ""), ("x", "no.py::f", "")], tmp_path
    )
    assert [line for *_, line in got] == [2, None, None]


def test_table_cells_have_no_bare_pipe():
    # A "|" inside a cell splits the markdown table (found on the first draft).
    for _, _, what in cmap.ENTRIES:
        assert "|" not in what
