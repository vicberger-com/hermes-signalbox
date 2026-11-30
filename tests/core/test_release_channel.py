"""#243: the release workflow publishes a Beta version as a GitHub pre-release by itself.

One source decides the channel: the ``Development Status`` classifier in ``pyproject.toml``. Below
``5 - Production/Stable`` the release is a pre-release. The README status line and the workflow must agree
with it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from release_channel import channel, main

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"


def _project(*classifiers: str) -> dict[str, object]:
    return {"classifiers": list(classifiers)}


def test_243_channel_follows_the_development_status() -> None:
    assert channel(_project("Development Status :: 4 - Beta")) == "prerelease"
    assert channel(_project("Development Status :: 3 - Alpha", "License :: OSI Approved")) == "prerelease"
    assert channel(_project("Development Status :: 5 - Production/Stable")) == "stable"
    assert channel(_project("Development Status :: 6 - Mature")) == "stable"


@pytest.mark.parametrize(
    "classifiers",
    [
        (),  # no status: refuse rather than guess
        ("Development Status :: 4 - Beta", "Development Status :: 5 - Production/Stable"),  # two answers
        ("Development Status :: Beta",),  # no number
    ],
)
def test_243_channel_refuses_a_missing_or_ambiguous_status(classifiers: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="Development Status"):
        channel(_project(*classifiers))


def test_243_cli_prints_the_channel_of_this_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert capsys.readouterr().out == "prerelease\n"  # 1.x is Beta (H1 D-14, operator decision 2026-11-27)
    assert main(["extra"]) == 2


def test_243_readme_status_line_agrees_with_the_channel(capsys: pytest.CaptureFixture[str]) -> None:
    main([])
    beta = capsys.readouterr().out.strip() == "prerelease"
    status = re.search(r"^\*\*Status:\*\*.*$", (ROOT / "README.md").read_text(encoding="utf-8"), re.M)
    assert status is not None
    assert ("**Beta**" in status.group(0)) is beta


def _step(text: str, name: str) -> str:
    """The text of one workflow step, from its ``- name:`` line to the next step or job."""
    match = re.search(rf"^      - name: {re.escape(name)}\n(.*?)(?=^      - |^  \S|\Z)", text, re.M | re.S)
    assert match is not None, f"release.yml has no step named {name!r}"
    return match.group(1)


def test_243_workflow_takes_the_flag_from_the_tool() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    # verify fails before anything is published when the status is missing or ambiguous
    verify = text.split("\n  release:\n", 1)[0]
    assert "python tools/release_channel.py" in _step(verify, "Release channel")
    # release reads the channel again and passes --prerelease only for that answer
    channel_step = _step(text.split("\n  release:\n", 1)[1], "Release channel")
    assert 'channel="$(python tools/release_channel.py)"' in channel_step
    assert '"channel=$channel" >> "$GITHUB_OUTPUT"' in channel_step
    publish = _step(text, "Publish GitHub release")
    assert "CHANNEL: ${{ steps.channel.outputs.channel }}" in publish  # via env, never inline in run:
    assert 'if [ "$CHANNEL" = prerelease ]; then flags+=(--prerelease); fi' in publish
    assert re.search(r'gh release create "\$GITHUB_REF_NAME" .*"\$\{flags\[@\]\}"', publish)
    run = publish.split("run: |", 1)[1]
    assert "${{" not in run
