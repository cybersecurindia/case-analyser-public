"""Artifact parsers: browser history, chat exports, phone message databases."""
from __future__ import annotations

from ...core.categories import ARTIFACT_TYPES


def art(type_: str, ts, title: str, data: dict, locator: str | None = None) -> dict:
    return {"type": type_, "category": ARTIFACT_TYPES.get(type_, "Unknown"), "ts": ts,
            "title": (title or "")[:300], "data": data, "locator": locator}


def comm_fanout(comms: list, channel: str, sender: str, others, ts, idx, chat: str | None = None,
                max_fanout: int = 10) -> None:
    others = [o for o in others if o and o != sender]
    if not sender:
        return
    if len(others) > max_fanout:
        others = [f"group:{chat}" if chat else "group"]
    for o in others:
        comms.append({"channel": channel, "sender": sender, "recipient": o, "ts": ts, "artifact_index": idx})
