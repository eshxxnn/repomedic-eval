"""Human spot-check of the judges: a random, recorded sample of their decisions for a person to confirm.

The scoreboard reports the agreement rate. Low agreement means the judged numbers can't be trusted.
"""

from __future__ import annotations

import random
from pathlib import Path

from .workspace import read_json, write_json


def make_spotcheck(ws: Path, rate: float = 0.2, seed: int | None = None, minimum: int = 3) -> dict:
    path = ws / "spotcheck.json"
    if path.exists():
        return read_json(path)
    seed = seed if seed is not None else random.SystemRandom().randrange(1_000_000)
    pool = []
    key = read_json(ws / "key.json") if (ws / "key.json").exists() else {"bugs": [], "excluded": []}
    for b in key["bugs"]:
        if str(b.get("decided_by", "")).startswith("judge"):
            pool.append({"what": "key: counted as a known bug", "ref": b["commit"][:12], "decision": b["wrong_behavior"]})
    for e in key.get("excluded", []):
        if str(e.get("decided_by", "")).startswith("judge"):
            pool.append({"what": "key: excluded", "ref": e["commit"][:12], "decision": f"{e.get('subject', '')}: {e['reason']}"})
    if (ws / "matches.json").exists():
        for p in read_json(ws / "matches.json")["pairs"]:
            if str(p.get("decided_by", "")).startswith("judge"):
                pool.append({"what": "match", "ref": f"{p['bug_id']} x {p['finding_id']}",
                             "decision": f"same_bug={p['same_bug']}: {p['note']}"})
    for rel, what in (("triage.json", "triage"), ("baseline/triage.json", "baseline triage"),
                      ("baseline/matches.json", "baseline match")):
        if not (ws / rel).exists():
            continue
        data = read_json(ws / rel)
        for i in data.get("items", data.get("pairs", [])):
            if not str(i.get("decided_by", "")).startswith("judge"):
                continue
            if "verdict" in i:
                pool.append({"what": what, "ref": f"{i['finding_id']} at {i['where']}",
                             "decision": f"{i['verdict']} / {i.get('status')}: {i['note']}"})
            else:
                pool.append({"what": what, "ref": f"{i['bug_id']} x {i['finding_id']}",
                             "decision": f"same_bug={i['same_bug']}: {i['note']}"})
    k = min(len(pool), max(minimum, round(len(pool) * rate)))
    sample = random.Random(seed).sample(pool, k) if pool else []
    for s in sample:
        s.update(person_agrees=None, person_note="")
    data = {"instructions": "For each sampled judge decision, set person_agrees to true/false after checking it "
                            "yourself (key.json, matches.json, triage.json and judgments/ have the details).",
            "seed": seed, "rate": rate, "pool_size": len(pool), "items": sample}
    write_json(path, data)
    return data
