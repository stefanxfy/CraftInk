"""LangGraph node package — US5 / Step 3.

Each module in here is a single graph node: an async ``(state) -> dict``
function the StateGraph (Step 4) wires together. Nodes are intentionally
pure (no event emission, no checkpoint writes) — those concerns live in
the graph wrapper so the nodes stay unit-testable in isolation.
"""