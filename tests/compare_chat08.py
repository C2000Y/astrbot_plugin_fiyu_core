"""Classify CHAT-08 replay differences and reject changes outside the gap gate."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from sys import argv


def check_timestamp(row: dict) -> bool:
    # The replay submits one text part with a frozen clock. Media and wait
    # notices use separate paths even when the simulated target was ordinary.
    events = row["events"]
    ordinary = any(e[0] == "selected" and not e[2] for e in events)
    submitted = any(e[0] == ["REPLY", "submitted_to_adapter"] for e in events)
    ack = any(e[0] == ["WEB", "ack_submitted"] for e in events)
    state = row["state"]
    expected = state["last_reply"] if ordinary and submitted and not ack else None
    if state.pop("last_ordinary_reply") != expected:
        raise ValueError(f"Unexpected ordinary timestamp in case {row['case']}")
    return expected is not None


def classify(before: dict, after: dict, no_gap: dict, prior: dict) -> str:
    case = before["case"]
    started = check_timestamp(after)
    prior["state"].pop("last_ordinary_reply")
    # Full comparisons include payloads, events, target metadata, state and RNG.
    if before != prior or after != no_gap:
        raise ValueError(f"Non-gap change in case {case}")
    if before == after:
        return "timestamp_only" if started else "unchanged"

    events = before["events"]
    prefix = events[:-1]
    if events[-1][0] != ["DECISION", "ordinary_gap"] or prefix != after["events"][:len(prefix)]:
        raise ValueError(f"Unexpected first divergence in case {case}")
    stage = "post" if "observe" in events else "pre"
    selected = next((e for e in after["events"] if e[0] == "selected"), None)
    if selected:
        if selected[2]:
            raise ValueError(f"New direct reply in case {case}")
        if started:
            outcome = "ordinary_text"
        elif after["events"][-1][0] == ["WEB", "ack_submitted"]:
            outcome = "ack"
        elif after["events"][-1][0][-2:] == ["sent_parts", 1]:
            outcome = "media"
        else:
            raise ValueError(f"Unknown submission in case {case}")
    else:
        decision, details = after["events"][-1]
        outcome = decision[1]
        if outcome == "silent":
            outcome += "/" + details["reason"]
        elif outcome not in ("stale_batch", "attention_cooldown"):
            raise ValueError(f"Unexpected filter in case {case}")
    return f"{stage}/{outcome}"


def compare(directory: Path) -> Counter:
    def rows(name: str):
        with (directory / f"{name}.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                yield json.loads(line)

    counts = Counter()
    samples = zip(rows("before"), rows("after"), rows("no-gap"), rows("prior-ordinary"), strict=True)
    for index, group in enumerate(samples):
        if any(row["case"] != index for row in group):
            raise ValueError(f"Case order mismatch at {index}")
        counts[classify(*group)] += 1
    if sum(counts.values()) != 2048:
        raise ValueError("Expected 2048 cases per replay")
    return counts


if __name__ == "__main__":
    print(json.dumps(compare(Path(argv[1])), sort_keys=True, indent=2))
