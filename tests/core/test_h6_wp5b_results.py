"""H6 WP5b (V-9; ADR-0018): results and a stated standard for the other bundled modules. Part 1: activation,
inbox, secrets, trimmer and updates; part 2: offload, resources, scanner, supervisor and
workers; all counted with the shared daily tally in ``modkit``. Each module's own
results are tested on known fixtures in its test file under ``tests/modules``.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from hermes_signalbox.core import BUILTIN_MODULES, Core
from hermes_signalbox.modkit import Tally

REPORTING = {  # every bundled module (WP5, WP5b-1, WP5b-2; WP7 breaker, built with results)
    "breaker",
    "router",
    "meter",
    "activation",
    "inbox",
    "secrets",
    "trimmer",
    "updates",
    "offload",
    "resources",
    "scanner",
    "supervisor",
    "workers",
}


def test_h6_wp5b_every_bundled_module_states_a_standard_and_declares_results() -> None:
    bundled = {d.name for d in Path(BUILTIN_MODULES).iterdir() if (d / "module.toml").is_file()}
    assert bundled == REPORTING
    for module_id in sorted(REPORTING):
        doc = tomllib.loads((Path(BUILTIN_MODULES) / module_id / "module.toml").read_text(encoding="utf-8"))
        assert doc.get("results", {}).get("standard"), module_id
        assert "results" in doc["contributes"]["commands"], module_id
        spec = doc["actions"]["results"]
        assert spec["changes_state"] is False and spec["model"] is True, module_id
        assert set(spec["args"]) == {"since", "until"}, module_id


def _tally(tmp_path: Path) -> tuple[Core, Tally]:
    from hermes_signalbox.state import ModuleState

    core = Core(data_dir=tmp_path / "data", hosting=True)
    return core, Tally(ModuleState(core.store, "tallytest"), clock=lambda: 1_800_000_000.0)


def test_h6_wp5b_the_tally_counts_by_day_event_and_key(tmp_path: Path) -> None:
    core, tally = _tally(tmp_path)
    try:
        tally.add("notice", "high")
        tally.add("notice", "high")
        tally.add("notice", "low", 3)
        tally.add("checked")
        day = 1_800_000_000
        got = tally.between(day - 10, day + 10)
        assert got == {("notice", "high"): 2, ("notice", "low"): 3, ("checked", ""): 1}
        assert tally.total(got, "notice") == 5
        assert tally.between(day + 2 * 86400, day + 3 * 86400) == {}  # whole UTC days
    finally:
        core.close()


def test_h6_wp5b_the_tally_keeps_a_bounded_history(tmp_path: Path) -> None:
    core, tally = _tally(tmp_path)
    try:
        tally.add("old", n=1)
        later = Tally(tally.state, clock=lambda: 1_800_000_000.0 + (Tally.KEEP_DAYS + 2) * 86400)
        later.add("new")
        assert later.between(0, 4_000_000_000) == {("new", ""): 1}
    finally:
        core.close()
