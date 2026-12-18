"""Example parser plugin: the JSON log of the fictional "FictChat" app.

Input (JSON Lines, or one JSON array) - one event per line / element:
    {"time": "2024-03-05T10:15:02Z", "event": "message", "from": "asha", "to": ["bob"], "chat": "c1", "text": "hi"}
    {"time": 1709633760, "event": "login", "user": "asha", "ip": "192.0.2.10", "device": "Pixel Fict"}
"""
import json

from analyser.plugins import api


def match(item):
    # optional refinement after plugin.json "match": skip empty files
    return item["size"] > 2


def _events(stream):
    raw = stream.read()
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if text.startswith("["):
        for n, ev in enumerate(json.loads(text), 1):
            yield n, ev
        return
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if line:
            try:
                yield n, json.loads(line)
            except ValueError:
                yield n, {"event": "unparsed", "raw": line[:500]}


def parse(item, stream, ctx):
    app = ctx.params.get("app_name") or "FictChat"
    r = api.Result()
    texts = []
    for n, ev in _events(stream):
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("event") or "unknown")
        ts = ev.get("time")
        loc = f"line={n}"
        if kind == "message":
            sender = str(ev.get("from") or "")
            to = ev.get("to") or []
            to = [to] if isinstance(to, str) else [str(x) for x in to]
            body = str(ev.get("text") or "")
            i = r.add_artifact(api.artifact(
                "chat.message", f"{sender}: {body[:120]}",
                {"app": app, "chat": str(ev.get("chat") or ""), "sender": sender, "recipients": to, "text": body,
                 "direction": "unknown"}, ts=ts, locator=loc))
            r.add_comms_fanout(i, "chat", sender, to, ts=ts, chat=str(ev.get("chat") or ""))
            if body:
                texts.append(body)
        elif kind == "login":
            r.add_artifact(api.artifact(
                "plugin.fictchat.login", f"{app} login: {ev.get('user')} from {ev.get('ip')}",
                {"app": app, "user": ev.get("user"), "ip": ev.get("ip"), "device": ev.get("device")},
                ts=ts, locator=loc, category="Log"))
        else:
            r.add_artifact(api.artifact("plugin.fictchat.event", f"{app} event: {kind}", dict(ev), ts=ts,
                                        locator=loc, category="Log"))
    if texts:
        r.add_text("\n".join(texts), locator="messages", title=f"{app} message text")
    ctx.log(f"{item['name']}: {len(r.artifacts)} record(s)")
    return r
