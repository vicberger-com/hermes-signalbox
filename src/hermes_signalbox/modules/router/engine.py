"""Deterministic routing decisions. Pure functions: no I/O, no clock, no randomness.

A request is sized (estimated tokens, tools, images) and given a tier T1 to T5. Candidates come from the
resource registry in the consumer's pool order; the engine filters them (state, capability tags, context
window, cool-down, paid gating) and orders them free first, keeping pool order within each cost class.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

TIERS = ("T1", "T2", "T3", "T4", "T5")
TIER_CEILINGS = (2_000, 8_000, 32_000, 128_000)  # estimated tokens; T5 is everything above
OUTPUT_RESERVE = 1_024  # tokens left for the answer when checking a context window
_COST_RANK = {"free": 0, "self-hosted": 0, "subscribed": 0, "paid": 1}


@dataclass(frozen=True)
class Need:
    tokens: int
    tools: bool
    vision: bool
    tier: str


@dataclass(frozen=True)
class Candidate:
    id: str
    model: str
    cost_class: str
    state: str
    tags: frozenset[str]
    context: int | None
    priced: bool = True  # a price is known (an operator price or a non-zero catalogue price)


def tier_for(tokens: int) -> str:
    for tier, ceiling in zip(TIERS, TIER_CEILINGS, strict=False):
        if tokens <= ceiling:
            return tier
    return TIERS[-1]


# Top-level keys that carry prompt text in the request shapes Hermes sends (H1 C-8): chat completions and
# Anthropic/Bedrock ``messages`` (+ ``system``), Responses ``input`` (+ ``instructions``), legacy ``prompt``,
# Gemini ``contents``. Inside them, these keys carry text or nested parts.
TEXT_KEYS = ("messages", "input", "system", "instructions", "prompt", "contents")
_NESTED_TEXT = frozenset({"content", "text", "parts", "output", "input", "instructions", "system"})
_MAX_DEPTH = 32
_LIST_ONLY = frozenset({"messages", "contents"})


def _walk(value: Any, depth: int = 0) -> tuple[int, bool]:
    """Characters of prompt text under ``value`` and whether it holds an image part."""
    if isinstance(value, str):
        return len(value), False
    if depth > _MAX_DEPTH:
        return 0, False
    size, image = 0, False
    if isinstance(value, list):
        items: Iterable[Any] = value
    elif isinstance(value, dict):
        image = "image" in str(value.get("type", ""))
        items = (v for k, v in value.items() if k in _NESTED_TEXT)
    else:
        return 0, False
    for item in items:
        part, has_image = _walk(item, depth + 1)
        size += part
        image = image or has_image
    return size, image


def need_for(request: Mapping[str, Any]) -> Need:
    """Size a provider request from every text-bearing key (``TEXT_KEYS``) and ``tools``. A request with
    none of them in a usable form is an unknown shape and gets the largest tier. Never keeps any text."""
    chars, vision, known = 0, False, False
    for key in TEXT_KEYS:
        value = request.get(key)
        if isinstance(value, list) or (isinstance(value, str) and key not in _LIST_ONLY):
            known = True
            size, image = _walk(value)
            chars += size
            vision = vision or image
    tools = request.get("tools")
    has_tools = isinstance(tools, list) and bool(tools)
    if has_tools:
        chars += len(json.dumps(tools, default=str))
    if not known:
        return Need(tokens=TIER_CEILINGS[-1] + 1, tools=has_tools, vision=vision, tier=TIERS[-1])
    tokens = chars // 4 + 1
    return Need(tokens=tokens, tools=has_tools, vision=vision, tier=tier_for(tokens))


def _catalogue_priced(row: Mapping[str, Any]) -> bool:
    """models.dev lists 0 / 0 for free models; for a paid one that means "unknown", not "costless"."""
    price = row.get("catalogue_price")
    return isinstance(price, Mapping) and bool(price.get("input") or price.get("output"))


def candidates_from(
    resources: Iterable[Mapping[str, Any]], provider: str, priced_ids: Collection[str] = ()
) -> list[Candidate]:
    """Registry rows (``resources.resolve``) of the active provider, as candidates, in pool order.
    ``priced_ids`` are the models the operator gave a price."""
    out = []
    prefix = provider + "/"
    for row in resources:
        rid = row.get("id")
        if row.get("kind") != "model" or row.get("provider") != provider:
            continue
        if not isinstance(rid, str) or not rid.startswith(prefix) or len(rid) == len(prefix):
            continue
        raw_limits, raw_tags = row.get("limits"), row.get("tags")
        limits: Mapping[str, Any] = raw_limits if isinstance(raw_limits, dict) else {}
        context = limits.get("context")
        tags: list[Any] = raw_tags if isinstance(raw_tags, list) else []
        out.append(
            Candidate(
                id=rid,
                model=rid[len(prefix) :],
                cost_class=str(row.get("cost_class", "paid")),
                state=str(row.get("state", "")),
                tags=frozenset(t for t in tags if isinstance(t, str)),
                context=context if isinstance(context, int) and not isinstance(context, bool) else None,
                priced=rid in priced_ids or _catalogue_priced(row),
            )
        )
    return out


def unfit(
    c: Candidate, need: Need, *, cooling: Mapping[str, Any], paid_ok: bool, priced_only: bool = False
) -> str | None:
    """Why ``c`` cannot serve ``need`` (``None`` if it can). State is checked by the caller. ``priced_only``
    (a dollar limit is set): a paid model with no known price cannot be counted against it, so it is unfit."""
    if c.id in cooling:
        return "cooling down"
    if c.cost_class not in _COST_RANK:
        return "unknown cost class"
    if c.cost_class == "paid" and not paid_ok:
        return "paid not allowed"
    if c.cost_class == "paid" and priced_only and not c.priced:
        return "no known price"
    if need.tools and "tools" not in c.tags:
        return "no tool calling"
    if need.vision and "vision" not in c.tags:
        return "no image input"
    if c.context is not None and c.context < need.tokens + OUTPUT_RESERVE:
        return "context too small"
    return None


def rank(
    candidates: Sequence[Candidate],
    need: Need,
    *,
    cooling: Mapping[str, Any],
    paid_ok: bool,
    priced_only: bool = False,
) -> tuple[list[Candidate], dict[str, str]]:
    """Usable automatic candidates (state ``auto``) ordered free first, then pool order; plus skip reasons."""
    usable: list[Candidate] = []
    skipped: dict[str, str] = {}
    for c in candidates:
        reason = (
            "not automatic (state manual)"
            if c.state != "auto"
            else unfit(c, need, cooling=cooling, paid_ok=paid_ok, priced_only=priced_only)
        )
        if reason is None:
            usable.append(c)
        else:
            skipped[c.id] = reason
    usable.sort(key=lambda c: _COST_RANK[c.cost_class])  # stable: pool order within a cost class
    return usable, skipped
