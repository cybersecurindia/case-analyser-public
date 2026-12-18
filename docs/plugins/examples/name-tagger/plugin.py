"""Example enricher plugin: tag items whose names match a pattern."""
import re

from analyser.plugins import api  # noqa: F401  (not needed here; shown for completeness)


def enrich(ctx):
    pattern = re.compile(ctx.params.get("pattern") or r"(?i)invoice")
    tag = ctx.params.get("tag") or "Name pattern (plugin)"
    seen = tagged = 0
    for item in ctx.items():
        seen += 1
        if item["is_dir"]:
            continue
        m = pattern.search(item["name"] or "")
        if m:
            ctx.add_tag(item["id"], tag, note=f"file name matches {pattern.pattern!r} ({m.group(0)!r})")
            tagged += 1
        if seen % 1000 == 0:
            ctx.progress(seen)
    ctx.log(f"{tagged} of {seen} item(s) tagged {tag!r}")
    return {"items_seen": seen, "items_tagged": tagged}
