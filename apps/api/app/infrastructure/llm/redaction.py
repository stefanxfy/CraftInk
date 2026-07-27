"""LLM reasoning redaction — US5 / T127a / FR-013 + FR-025.

Real LLM providers sometimes echo internal chain-of-thought, tool-call
traces, or scratchpad text in their JSON output. FR-013 requires the
reflection to surface only: issues, suggestions, rewrite_summary,
ai_score, reflection_summary. FR-025 extends that to the reviewer UI:
no raw model reasoning may reach the browser.

This module is the canonical filter. It is:

  - **structural** — drops every key outside the FR-013 allowlist;
  - **content-level** — strips CoT / scratchpad markers from string
    fields (``<think>``, ``<reasoning>``, ``Thinking:``, `````tool`````
    fences, and lone ``<|...|>`` tokens) so even an allowlisted field
    cannot smuggle reasoning through;
  - **applied at the boundary** — ReflectNode runs the LLM payload
    through it before persisting, and the event-payload emitter runs it
    again as defence-in-depth.
"""
from __future__ import annotations

import re
from typing import Any


# FR-013 allowlist. Anything outside this set is dropped wholesale.
ALLOWED_REFLECTION_KEYS = frozenset(
    {"issues", "suggestions", "rewrite_summary", "ai_score", "reflection_summary"}
)

# Content-level CoT / tool-trace markers. Removed from every allowlisted
# string field. Order matters: block markers first (greedy across
# newlines), then inline markers.
_COT_PATTERNS = [
    re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<reasoning>.*?</reasoning>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<scratchpad>.*?</scratchpad>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<reflection_internal>.*?</reflection_internal>", re.DOTALL | re.IGNORECASE),
    # Fenced tool / code blocks that leak tool-chain raw text.
    re.compile(r"```(?:tool|json_tool|scratchpad).*?```", re.DOTALL | re.IGNORECASE),
    # Leading "Thinking:" / "内部推理:" preamble before the real content.
    re.compile(r"^\s*(?:Thinking|Internal Reasoning|内部推理|CoT)\s*:\s*", re.IGNORECASE),
    # Stray special-token fragments some providers leak.
    re.compile(r"<\|[^|]*\|>"),
]


def _redact_string(value: str) -> str:
    if not isinstance(value, str) or not value:
        return value
    out = value
    for pat in _COT_PATTERNS:
        out = pat.sub("", out)
    return out.strip()


def redact_reflection_output(body: dict[str, Any]) -> dict[str, Any]:
    """Filter a raw LLM reflection payload to the FR-013 allowlist, with
    content-level CoT stripping on every string field.

    Lists are redacted element-wise (each issue/suggestion is a string).
    ``ai_score`` passes through unchanged (it is an int). Unknown keys
    are dropped — that is the whole point.
    """
    if not isinstance(body, dict):
        return {}
    redacted: dict[str, Any] = {}
    for key in ALLOWED_REFLECTION_KEYS:
        if key not in body:
            continue
        value = body[key]
        if key == "ai_score":
            try:
                redacted[key] = max(0, min(100, int(value)))
            except (TypeError, ValueError):
                continue
        elif isinstance(value, list):
            redacted[key] = [_redact_string(v) for v in value if isinstance(v, str)]
        elif isinstance(value, str):
            redacted[key] = _redact_string(value)
        # Non-string / non-int values for allowlisted keys are dropped.
    return redacted


def redact_event_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Defence-in-depth for the WS / REST event surface.

    Most event payloads are benign (run_id, sequence, ...). The
    reflection-completed event, however, may carry an ``ai_score`` and a
    ``reflection_summary`` if a future emitter attaches them. We strip any
    field whose name suggests raw reasoning, and run string values through
    the CoT stripper. This is the boundary FR-025 enforces for the
    reviewer UI.
    """
    if not isinstance(payload, dict):
        return {}
    forbidden = re.compile(
        r"(raw_reasoning|cot|chain.of.thought|internal_|scratchpad|tool_trace)",
        re.IGNORECASE,
    )
    out: dict[str, Any] = {}
    for key, value in payload.items():
        if forbidden.search(str(key)):
            continue
        if isinstance(value, str):
            out[key] = _redact_string(value)
        elif isinstance(value, list):
            out[key] = [
                _redact_string(v) if isinstance(v, str) else v for v in value
            ]
        else:
            out[key] = value
    return out


__all__ = [
    "ALLOWED_REFLECTION_KEYS",
    "redact_reflection_output",
    "redact_event_payload",
]