"""Evaluation of the #223 enhancement candidates (docs/qa/22-v12-enhancement-eval.md): every idea has a
class and a reason, and every kept or deferred idea says where it goes or what reopens it."""

from __future__ import annotations

import re
from pathlib import Path

EVAL = Path(__file__).resolve().parents[1] / "docs" / "qa" / "22-v12-enhancement-eval.md"
CLASSES = {"build", "defer", "drop"}


def _rows() -> dict[str, tuple[str, str]]:
    """Idea number -> (class, reason) from the per-idea table in section 2."""
    text = EVAL.read_text(encoding="utf-8")
    section = re.search(r"^## 2\. Per idea$(.*?)(?=^## 3\. )", text, re.M | re.S)
    assert section is not None
    rows: dict[str, tuple[str, str]] = {}
    for line in section.group(1).splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 6 and re.fullmatch(r"\d+[ab]?", cells[0]):
            klass = re.search(r"\*\*(\w+)\*\*", cells[4])
            assert klass is not None, f"idea {cells[0]} has no class"
            rows[cells[0]] = (klass.group(1), cells[5])
    return rows


def test_every_idea_of_223_has_a_class_and_a_reason() -> None:
    rows = _rows()
    numbers = {re.match(r"\d+", n).group(0) for n in rows}  # type: ignore[union-attr]
    assert numbers == {str(n) for n in range(1, 11)}
    for number, (klass, reason) in rows.items():
        assert klass in CLASSES, number
        assert len(reason) > 40, f"idea {number}: the reason must say why"


def test_kept_and_deferred_ideas_say_where_they_go_or_what_reopens_them() -> None:
    for number, (klass, reason) in _rows().items():
        if klass == "defer":
            assert re.search(r"[Rr]eopen|first|after|until|ADR-0012", reason), number
    result = re.search(r"^## 3\. Result$(.*?)(?=^## 4\. )", EVAL.read_text(encoding="utf-8"), re.M | re.S)
    assert result is not None
    for klass in CLASSES:
        assert f"| {klass} |" in result.group(1)
