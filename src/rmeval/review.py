"""The person's checks, in the terminal.

- `review-key` (before the key is locked): for each commit the key judges decided, the person first says whether it
  fixes a bug, THEN sees the judges' decision, and settles any difference. Only the key is shown, never results.
- `review` (after judging): a stratified, recorded sample of judge decisions. The person answers BLIND (their own
  verdict first), then sees the pipeline's. Agreement and Cohen's kappa go on the scoreboard, and the person's
  verdicts override the judges on the items they reviewed.
"""

from __future__ import annotations

import random
import textwrap

from . import gitops
from . import judges as J
from .assess import Variant
from .stats import cohen_kappa
from .version import REVIEW_RANDOM_RATE
from .workspace import read_json, utcnow, variant_names, write_json

def _ask(ask, prompt: str, allowed: dict[str, str]) -> str:
    keys = "/".join(allowed)
    while True:
        a = (ask(f"{prompt} [{keys}] ") or "").strip().lower()
        if a in allowed:
            return allowed[a]


# =============================================================== key review

def review_key(ws, ask=input, say=print) -> dict:
    from .key import is_locked

    if is_locked(ws):
        raise RuntimeError("the key is already locked; it can no longer be reviewed")
    key = read_json(ws / "key.json")
    progress = read_json(ws / "judgments" / "key_progress.json")
    draft = {c["commit"]: c for c in read_json(ws / "key.draft.json")["commits"]}
    path = ws / "key_review.json"
    rv = read_json(path) if path.exists() else {"started_at": utcnow(), "commits": {}}
    hist = ws / "history"
    todo = [sha for sha, p in progress.items() if p.get("decided_by") != "rule" and sha not in rv["commits"]]
    say(f"Key review: {len(todo)} commit(s). Answer from the commit alone; RepoMedic's results are not shown.\n")
    for sha in todo:
        c, p = draft[sha], progress[sha]
        diff = gitops.git(["show", "--no-color", "--format=", "--unified=2", sha], cwd=hist)[:3500]
        say("=" * 78 + f"\n{sha[:12]}  {c['subject']}\n{textwrap.shorten(c['body'] or '', 600)}\n\n{diff}\n")
        say("Functions it changed: " + ", ".join(t["unit_id_in_release"] for t in c["functions_touched"] if t["unit_id_in_release"]))
        mine = _ask(ask, "Does this commit fix a bug that existed in the scanned release?", {"y": "bug", "n": "not a bug"})
        theirs = "bug" if p["is_known_bug"] else "not a bug"
        say(f"Key judges: {theirs}{' (DISPUTED between the judges)' if p.get('disputed') else ''}"
            + (": " + "; ".join(b["wrong_behavior"] for b in p.get("bugs", [])) if p["is_known_bug"] else
               f" ({p.get('exclusion_reason')})"))
        final = theirs
        if mine != theirs:
            final = _ask(ask, "You and the judges differ. Which is right?", {"m": mine, "j": theirs})
        entry = {"person": mine, "judges": theirs, "final": final, "disputed_by_judges": p.get("disputed", False)}
        if final == "bug" and not p["is_known_bug"]:
            units = [t["unit_id_in_release"] for t in c["functions_touched"] if t["unit_id_in_release"]]
            wb = ""
            while len(wb.strip()) < 10:
                wb = ask("Describe the wrong behavior of the OLD code in one sentence: ")
            entry["bugs"] = [{"units": units, "wrong_behavior": wb.strip()}]
        rv["commits"][sha] = entry
        write_json(path, rv)

    # apply: rebuild key.json from the reviewed decisions
    bugs, excluded = [], []
    for c in read_json(ws / "key.draft.json")["commits"]:
        sha, p = c["commit"], progress[c["commit"]]
        r = rv["commits"].get(sha)
        is_bug = (r["final"] == "bug") if r else p["is_known_bug"]
        if is_bug:
            for b in (r or {}).get("bugs") or p.get("bugs", []):
                bugs.append({"id": f"B{len(bugs) + 1}", "commit": sha, "units": b["units"], "wrong_behavior": b["wrong_behavior"],
                             "evidence": c["subject"], "disputed": False,
                             "decided_by": "person" if r and r["final"] != r["judges"] else p["decided_by"] + (" + person" if r else "")})
        else:
            excluded.append({"commit": sha, "subject": c["subject"], "reason": p.get("exclusion_reason") or "person: not a bug fix",
                             "decided_by": "person" if r and r["final"] != r["judges"] else p["decided_by"]})
    key.update(bugs=bugs, excluded=excluded, reviewed_by_person=True, reviewed_at=utcnow())
    rv["finished_at"] = utcnow()
    rv["changed_by_person"] = sum(1 for r in rv["commits"].values() if r["final"] != r["judges"])
    write_json(path, rv)
    write_json(ws / "key.json", key)
    say(f"\nKey reviewed: {len(bugs)} known bug(s), {len(excluded)} excluded; you changed {rv['changed_by_person']}.")
    return rv


# =============================================================== blind review of judge decisions

def make_sample(ws, seed: int | None = None, everything: bool = False) -> dict:
    """What the person reviews, sized by what can change the score (not by time):
    - EVERY decision where judges gave credit (a lenient judge inflates RepoMedic's score; each one is checked),
    - EVERY decision where the judges disagreed,
    - a recorded random sample of judge rejections (a harsh judge only hurts RepoMedic; the sample measures it).
    `everything=True` reviews every judge decision."""
    path = ws / "review.json"
    if path.exists():
        return read_json(path)
    from .assess import apply_review_and_credit

    seed = seed if seed is not None else random.SystemRandom().randrange(1_000_000)
    rng = random.Random(seed)
    must, rest = [], []
    for name in variant_names(ws):
        v = Variant(ws, name)
        apply_review_and_credit(v, None)
        for k, m in v.d["matches"].items():
            if not str(m["decided_by"]).startswith("judges"):
                continue
            item = {"variant": name, "ref": f"match:{k}", "kind": "match"}
            if m["same_bug"]:
                must.append({**item, "stratum": "judges gave credit"})
            elif m.get("judges_disagreed"):
                must.append({**item, "stratum": "judges disagreed"})
            else:
                rest.append({**item, "stratum": "judges rejected"})
        for fid, r in v.d["findings"].items():
            judged = str(r.get("claim_by", "")).startswith("judges") or str(r.get("defect_by", "")).startswith("judges")
            if not judged:
                continue
            item = {"variant": name, "ref": f"finding:{fid}", "kind": "finding"}
            dis = (r.get("claim_detail") or {}).get("judges_disagreed") or (r.get("defect_detail") or {}).get("judges_disagreed")
            if r.get("credited") and (r.get("evidence") or {}).get("group") in ("judges", "sandbox+judges"):
                must.append({**item, "stratum": "judges gave credit"})
            elif dis:
                must.append({**item, "stratum": "judges disagreed"})
            else:
                rest.append({**item, "stratum": "judges rejected"})
    picked = rest if everything else rng.sample(rest, min(len(rest), max(5, round(len(rest) * REVIEW_RANDOM_RATE))))
    data = {"what": "Blind review: answer first, then see the pipeline's decision. Every judge credit and disagreement "
                    "is included; rejections are sampled.", "seed": seed, "everything": everything,
            "credit_and_disagreements": len(must), "rejections": len(rest), "rejections_sampled": len(picked),
            "created_at": utcnow(), "items": [{**s, "done": False} for s in must + picked]}
    write_json(path, data)
    return data


def review(ws, ask=input, say=print) -> dict:
    data = make_sample(ws)
    key = read_json(ws / "key.json")
    bugs = {b["id"]: b for b in key["bugs"]}
    variants = {}
    todo = [i for i in data["items"] if not i["done"]]
    say(f"Blind review: {len(todo)} item(s) left. Give YOUR verdict first; the pipeline's is shown afterwards.\n")
    for it in todo:
        v = variants.setdefault(it["variant"], Variant(ws, it["variant"]))
        say("=" * 78)
        if it["kind"] == "match":
            k = it["ref"].split(":", 1)[1]
            m = v.d["matches"][k]
            from .assess import fix_diff

            say(J.match_prompt(bugs[m["bug_id"]], fix_diff(ws, bugs[m["bug_id"]])[:4000], v.by_id[m["finding_id"]]))
            same = _ask(ask, "Same bug (same root cause AND trigger)?", {"y": True, "n": False})
            it.update(person_same_bug=same, pipeline=m["same_bug"], done=True)
            say(f"Pipeline said: {'same bug' if m['same_bug'] else 'different'} ({m['decided_by']}). {m.get('note', '')[:300]}")
        else:
            fid = it["ref"].split(":", 1)[1]
            f, r = v.by_id[fid], v.d["findings"][fid]
            say(J.claim_prompt(ws, f))
            claim = _ask(ask, "Is the claimed actual behavior what really happens?",
                         {"y": "true", "n": "false", "?": "unknown"})
            defect = None
            if claim == "true":
                defect = _ask(ask, "Is it a defect? significant / minor / not a defect",
                              {"s": "real_significant", "m": "real_minor", "n": "not_a_bug"})
            it.update(person_claim=claim, person_defect=defect, done=True,
                      pipeline_claim=r.get("claim"), pipeline_defect=r.get("defect"))
            say(f"Pipeline said: claim {r.get('claim')} ({r.get('claim_by')}); defect {r.get('defect')} ({r.get('defect_by', '')})")
        write_json(ws / "review.json", data)
    _agreement(data)
    write_json(ws / "review.json", data)
    say(f"\nAgreement {data.get('agreement')}, kappa {data.get('kappa')}")
    return data


def _credited(claim, defect) -> str:
    return "credit" if claim == "true" and defect in J.REAL else "no credit"


def _agreement(data: dict) -> None:
    pairs = []
    for i in data["items"]:
        if not i.get("done"):
            continue
        if i["kind"] == "match":
            pairs.append((str(i["person_same_bug"]), str(i["pipeline"])))
        else:
            pairs.append((_credited(i["person_claim"], i["person_defect"]), _credited(i["pipeline_claim"], i["pipeline_defect"])))
    data["agreement"] = round(sum(a == b for a, b in pairs) / len(pairs), 3) if pairs else None
    data["kappa"] = cohen_kappa(pairs)
