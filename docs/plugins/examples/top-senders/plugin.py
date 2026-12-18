"""Example report plugin: senders with the most communications."""
import collections

from analyser.plugins import api


def report(ctx):
    limit = int(ctx.params.get("limit") or 20)
    by_sender = collections.Counter()
    channels = collections.defaultdict(collections.Counter)
    recipients = collections.defaultdict(set)
    total = 0
    for c in ctx.comms():
        total += 1
        by_sender[c["sender"]] += 1
        channels[c["sender"]][c["channel"]] += 1
        recipients[c["sender"]].add(c["recipient"])
    # deterministic order: count desc, then sender name
    top = sorted(by_sender.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    rows = [[n, s, cnt, ", ".join(f"{ch} {k}" for ch, k in sorted(channels[s].items())), len(recipients[s])]
            for n, (s, cnt) in enumerate(top, 1)]
    return api.section("Top senders", [
        api.p("Senders ranked by the number of communication records (one record per sender-recipient pair) "
              "found in the case. Counts are computed by a plugin from the case's communication index; they are an "
              "overview to guide review, not a finding."),
        api.stats([("Communication records", total), ("Distinct senders", len(by_sender)),
                   ("Shown", len(rows))]),
        api.table(["#", {"label": "Sender", "mono": True}, {"label": "Records", "align": "right"}, "Channels",
                   {"label": "Distinct recipients", "align": "right"}], rows, empty="No communications in this case."),
    ], summary=f"Top {len(rows)} of {len(by_sender)} senders")
