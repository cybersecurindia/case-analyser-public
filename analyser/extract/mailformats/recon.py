"""'Mail sources' reconciliation record stored in the meta of every mail store / container item."""
from __future__ import annotations


def reconciliation(source: str, expected: int | None, extracted: int, failed: int = 0,
                   extra: dict | None = None) -> dict:
    """expected: messages the store says it holds (None when the format has no index/count)."""
    r = {"count_source": source, "expected": expected, "extracted": extracted, "failed": failed}
    if expected is None:
        r["status"] = "no store count available"
    elif extracted == expected and not failed:
        r["status"] = "complete"
    elif extracted >= expected:
        r["status"] = "complete (more items than counted: recovered/deleted items included)"
    else:
        r["status"] = f"incomplete: {expected - extracted} item(s) not extracted"
    if extra:
        r.update({k: v for k, v in extra.items() if v not in (None, [], {})})
    return r
