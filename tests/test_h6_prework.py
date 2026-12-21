"""H6 pre-work (docs/qa/21-h6-prework.md): every validation gap has a work package, and the phase answers the
validation question for what it adds itself (ADR-0016)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREWORK = ROOT / "docs" / "qa" / "21-h6-prework.md"
GAP = ROOT / "docs" / "qa" / "20-validation-gap.md"


def _section(text: str, number: int) -> str:
    match = re.search(rf"^## {number}\. .*?(?=^## \d+\. |\Z)", text, re.M | re.S)
    assert match is not None, f"section {number} missing"
    return match.group(0)


def test_h6_every_gap_finding_is_assigned_to_a_work_package() -> None:
    gaps = re.findall(r"^\| (V-\d+) \|", GAP.read_text(encoding="utf-8"), re.M)
    assert gaps == [f"V-{n}" for n in range(1, len(gaps) + 1)] and len(gaps) >= 11
    packages = _section(PREWORK.read_text(encoding="utf-8"), 4)
    assigned: set[str] = set()
    for row in re.findall(r"^\| WP\d+ \|.*$", packages, re.M):
        findings = row.rsplit("|", 2)[-2]
        for low, high in re.findall(r"V-(\d+)(?: to V-(\d+))?", findings):
            assigned.update(f"V-{n}" for n in range(int(low), int(high or low) + 1))
    assert set(gaps) <= assigned, sorted(set(gaps) - assigned)


def test_h6_answers_every_template_question_including_validation() -> None:
    questions = _section(PREWORK.read_text(encoding="utf-8"), 3)
    numbers = [int(n) for n in re.findall(r"^\| (\d+) \|", questions, re.M)]
    assert numbers == list(range(1, 14))
    assert "### Question 13: validation of what H6 itself adds" in questions
    assert "### Question 12: audience and presentation per surface" in questions


def test_h6_prework_is_linked_from_the_gap_analysis_and_the_roadmap() -> None:
    assert "(21-h6-prework.md)" in GAP.read_text(encoding="utf-8")
    assert "(qa/21-h6-prework.md)" in (ROOT / "docs" / "ROADMAP.md").read_text(encoding="utf-8")
    assert "(../adr/0016-trust-but-validate.md)" in PREWORK.read_text(encoding="utf-8")


def test_h6_scope_carries_the_two_kept_enhancement_ideas() -> None:
    """Operator decision 2026-11-29: both #223 ideas classed build ship in v1.2.0 (WP5 and WP7)."""
    prework = PREWORK.read_text(encoding="utf-8")
    packages = _section(prework, 4)
    assert re.search(r"^\| WP7 \| Loop and runaway-spend circuit breakers .*#249", packages, re.M)
    assert "Cache-hit reporting for the meter" in packages
    evaluation = (ROOT / "docs" / "qa" / "22-v12-enhancement-eval.md").read_text(encoding="utf-8")
    assert "| **build** (v1.2.0, H6 WP7) |" in evaluation
