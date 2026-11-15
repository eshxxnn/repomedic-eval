"""Score findings against the locked answer key.

Two decision files per variant ("repomedic" in the workspace root, "baseline" in baseline/), and every
decision records who made it (`decided_by`):
- matches.json: for each known bug, every finding in the same function: is it the SAME bug?
- triage.json: every other finding: how real is it (verdict) and is it still there (status)?

Verdicts (strictest useful scale):
  real_significant  a real bug a caller would hit in normal use (wrong result, crash, hang, data loss, security)
  real_minor        a real defect with low impact (annotations, repr/log text, dev tooling, cosmetic)
  design_choice     deliberate or reasonable behavior, even if debatable
  not_a_bug         the claim is wrong or misreads the code
  unsure            undecided, or the judges disagreed
Status: still_present / fixed_later / unknown.

Evidence order: replay (mechanical) > judges (two independent votes) > person. Scoring never guesses:
anything undecided stops it with NeedsInput.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from . import gitops
from .workspace import load_case, read_json, utcnow, write_json

PROVEN = {"reproduced", "confirmed"}
DISPROVEN = {"not_reproduced"}
REAL = {"real_significant", "real_minor"}
FALSE = {"design_choice", "not_a_bug"}
VERDICTS = REAL | FALSE | {"unsure"}
STATUSES = {"still_present", "fixed_later", "unknown"}


class NeedsInput(Exception):
    """Scoring paused: a judgment file needs filling in."""


def label(f: dict) -> str:
    if f.get("status") in PROVEN:
        return "Proven*" if f.get("proof_qualifier") else "Proven"
    if f.get("status") in DISPROVEN:
        return "Disproven"
    return "Not yet proven"


def _latest_inspections(results: Path) -> dict[str, dict]:
    latest = {}
    p = results / "inspections.jsonl"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            latest[rec["unit_id"]] = rec
    return latest


def snippet_hint(hist: Path, latest_sha: str, f: dict) -> str:
    text = gitops.show_file(hist, latest_sha, f["file_path"])
    if text is None:
        return "file no longer exists in the latest version"
    lines = {ln.strip() for ln in text.splitlines()}
    snippet = [ln.strip() for ln in f.get("code_snippet", "").splitlines() if ln.strip()]
    if snippet and all(s in lines for s in snippet):
        return "flagged code is still present, unchanged, in the latest version"
    return "flagged code has changed or gone in the latest version"


def _missed_reason(units: list[str], snapshot: dict, inspections: dict, unit_findings: dict) -> str:
    inventoried = {u["unit_id"] for u in snapshot.get("units", [])}
    selected = set(snapshot.get("selected_unit_ids") or inventoried)
    reasons = []
    for u in units:
        if u not in inventoried:
            reasons.append("not inventoried")
        elif u not in selected:
            reasons.append("outside the scan's scope (--max-units)")
        elif u not in inspections or inspections[u].get("inspection_status") != "completed":
            status = inspections.get(u, {}).get("inspection_status", "never checked")
            reasons.append(f"function not inspected ({status})")
        elif unit_findings.get(u):
            reasons.append("inspected; flagged a different problem in this function")
        else:
            reasons.append("inspected; no finding in this function")
    return "; ".join(sorted(set(reasons)))


# ---------------------------------------------------------------- loading one variant

class Loaded:
    """Everything needed to judge/score one variant: 'repomedic' (results/) or 'baseline' (baseline/)."""

    def __init__(self, ws: Path, variant: str = "repomedic"):
        self.ws, self.variant = ws, variant
        self.case = load_case(ws)
        if not gitops.is_committed_and_clean(ws, "key.json"):
            raise RuntimeError("the answer key isn't locked; run `rmeval lock-key` first (and don't edit it afterwards)")
        self.key = read_json(ws / "key.json")
        if variant == "repomedic":
            if not gitops.is_committed_and_clean(ws, "results/run.json"):
                raise RuntimeError("no saved, committed RepoMedic results; run `rmeval run` first")
            results = ws / "results"
            self.findings = read_json(results / "findings.json")
            self.snapshot = read_json(results / "snapshot.json")
            self.inspections = _latest_inspections(results)
            self.out = ws
            rp = ws / "replays.json"
            self.replays = read_json(rp) if rp.exists() else {"fix": {}, "latest": {}}
        elif variant == "baseline":
            bp = ws / "baseline" / "findings.json"
            if not bp.exists():
                raise RuntimeError("no baseline findings; run `rmeval baseline` first")
            self.findings = read_json(bp)
            self.snapshot = read_json(ws / "inventory.json")
            self.inspections = {u["unit_id"]: {"inspection_status": "completed"} for u in self.snapshot.get("units", [])}
            self.out = ws / "baseline"
            self.replays = {"fix": {}, "latest": {}}
        else:
            raise ValueError(variant)
        self.by_id = {f["finding_id"]: f for f in self.findings}
        self.units = {u["unit_id"]: u for u in self.snapshot.get("units", [])}
        self.unit_findings: dict[str, list[dict]] = {}
        for f in self.findings:
            self.unit_findings.setdefault(f["unit_id"], []).append(f)


def ensure_matches(d: Loaded) -> dict:
    """One pair per (known bug, finding in the same function). Replay decides a pair mechanically when the
    saved experiment shows the maintainers' fix changed exactly the flagged behavior."""
    path = d.out / "matches.json"
    m = read_json(path) if path.exists() else {
        "instructions": "For each pair set same_bug to true only if the finding describes the SAME wrong behavior as "
                        "the known bug (rules.md). Record who decided in decided_by and add a short note.",
        "pairs": [],
    }
    have = {(p["bug_id"], p["finding_id"]) for p in m["pairs"]}
    for b in d.key["bugs"]:
        for u in b["units"]:
            for f in d.unit_findings.get(u, []):
                if (b["id"], f["finding_id"]) not in have:
                    m["pairs"].append({
                        "bug_id": b["id"], "bug_commit": b["commit"], "bug_wrong_behavior": b["wrong_behavior"],
                        "finding_id": f["finding_id"], "finding": f["description"], "finding_trigger": f.get("trigger", ""),
                        "where": f"{f['file_path']}:{f['line_number']}", "finding_label": label(f),
                        "same_bug": None, "note": "", "decided_by": None,
                    })
    for p in m["pairs"]:
        rec = d.replays["fix"].get(f"{p['bug_id']}:{p['finding_id']}")
        p["replay_against_fix"] = rec["outcome"] if rec else None
        if p["same_bug"] is None and rec and rec["outcome"] == "fixed":
            p.update(same_bug=True, decided_by="replay",
                     note=f"saved experiment re-run on the fix commit: bug input now behaves correctly ({rec.get('bug_observed', '')})")
    write_json(path, m)
    return m


def ensure_triage(d: Loaded, matched: set[str]) -> dict:
    """Every finding that isn't a known bug. Replay against the latest code marks `replay_fixed` (the bug input
    now behaves as the finding said it should): evidence the defect was real and was fixed later."""
    path = d.out / "triage.json"
    t = read_json(path) if path.exists() else {
        "instructions": "verdict: real_significant | real_minor | design_choice | not_a_bug | unsure; status: "
                        "still_present | fixed_later | unknown. Judge from the code; hints are only clues.",
        "items": [],
    }
    t["items"] = [i for i in t["items"] if i["finding_id"] not in matched]
    have = {i["finding_id"] for i in t["items"]}
    hist = d.ws / "history"
    for f in d.findings:
        if f["finding_id"] in matched or f["finding_id"] in have:
            continue
        t["items"].append({
            "finding_id": f["finding_id"], "where": f"{f['file_path']}:{f['line_number']}",
            "finding": f["description"], "trigger": f.get("trigger", ""),
            "expected": f.get("expected_behavior", ""), "actual": f.get("predicted_actual_behavior", ""),
            "finding_label": label(f),
            "hint": snippet_hint(hist, d.case.latest_sha, f) if hist.is_dir() else "history/ missing",
            "verdict": None, "status": None, "note": "", "decided_by": None,
        })
    for i in t["items"]:
        rec = d.replays["latest"].get(i["finding_id"])
        i["replay_against_latest"] = rec["outcome"] if rec else None
        i["replay_fixed"] = bool(rec and rec["outcome"] == "fixed")
        if i["replay_fixed"]:
            i["status"] = "fixed_later"
    write_json(path, t)
    return t


def matched_ids(m: dict) -> set[str]:
    return {p["finding_id"] for p in m["pairs"] if p["same_bug"] is True}


def is_real(i: dict) -> bool:
    return i.get("verdict") in REAL or bool(i.get("replay_fixed"))


def is_false(i: dict) -> bool:
    return i.get("verdict") in FALSE and not i.get("replay_fixed")


# ---------------------------------------------------------------- compute one variant

def compute(d: Loaded) -> tuple[dict, list[dict]]:
    m = ensure_matches(d)
    undecided = [p for p in m["pairs"] if p.get("same_bug") not in (True, False)]
    if undecided:
        raise NeedsInput(f"{d.variant} matches.json: {len(undecided)} pair(s) need same_bug true/false")
    matched = matched_ids(m)
    t = ensure_triage(d, matched)
    bad = [i for i in t["items"] if i.get("verdict") not in VERDICTS or i.get("status") not in STATUSES]
    if bad:
        raise NeedsInput(f"{d.variant} triage.json: {len(bad)} finding(s) need a verdict and status")

    bugs_out = []
    for b in d.key["bugs"]:
        pairs = [p for p in m["pairs"] if p["bug_id"] == b["id"] and p["same_bug"] is True]
        hits = [d.by_id[p["finding_id"]] for p in pairs]
        labels = [label(f) for f in hits]
        best = next((lab for lab in ("Proven", "Proven*", "Not yet proven", "Disproven") if lab in labels), None)
        bugs_out.append({
            "id": b["id"], "units": b["units"], "wrong_behavior": b["wrong_behavior"], "commit": b["commit"],
            "found": bool(hits), "best_label": best, "finding_ids": [f["finding_id"] for f in hits],
            "confirmed_by_replay": any(p.get("replay_against_fix") == "fixed" for p in pairs),
            "missed_reason": None if hits else _missed_reason(b["units"], d.snapshot, d.inspections, d.unit_findings),
        })
    n = len(bugs_out)
    found = [b for b in bugs_out if b["found"]]
    items = {i["finding_id"]: i for i in t["items"]}

    def precision(fids: list[str]) -> dict:
        real = [fid for fid in fids if fid in matched or is_real(items.get(fid, {}))]
        significant = [fid for fid in fids if fid in matched or items.get(fid, {}).get("verdict") == "real_significant"]
        false = [fid for fid in fids if fid not in matched and is_false(items.get(fid, {}))]
        judged = len(real) + len(false)
        return {"findings": len(fids), "real": len(real), "real_significant": len(significant), "false_alarms": len(false),
                "unsure": len(fids) - judged,
                "precision_any_defect": round(len(real) / judged, 3) if judged else None,
                "precision_worth_fixing": round(len(significant) / judged, 3) if judged else None}

    all_ids = [f["finding_id"] for f in d.findings]
    proven_ids = [f["finding_id"] for f in d.findings if label(f).startswith("Proven")]
    others = t["items"]
    summary = {
        "known_bugs": {
            "total": n, "found": len(found),
            "found_proven": sum(1 for b in found if b["best_label"] == "Proven"),
            "found_proven_star": sum(1 for b in found if b["best_label"] == "Proven*"),
            "found_not_yet_proven": sum(1 for b in found if b["best_label"] == "Not yet proven"),
            "found_but_disproven": sum(1 for b in found if b["best_label"] == "Disproven"),
            "confirmed_by_replay": sum(1 for b in found if b["confirmed_by_replay"]),
            "recall": round(len(found) / n, 3) if n else None,
        },
        "other_findings": {
            "total": len(others),
            "verdicts": dict(Counter(i["verdict"] for i in others)),
            "status_of_real": dict(Counter(i["status"] for i in others if is_real(i))),
            "fixed_later_confirmed_by_replay": sum(1 for i in others if i.get("replay_fixed")),
            "judges_disagreed": sum(1 for i in others if i.get("judges_disagreed")),
            "replay_contradicted_judges": sum(1 for i in others if i.get("replay_fixed") and i.get("verdict") in FALSE),
            "proven_false_alarms": sum(1 for fid in proven_ids if fid not in matched and is_false(items.get(fid, {}))),
        },
        "precision_all_findings": precision(all_ids),
        "precision_proven_findings": precision(proven_ids) if d.variant == "repomedic" else None,
        "decisions_by": dict(Counter([p.get("decided_by") or "unrecorded" for p in m["pairs"]]
                                     + [i.get("decided_by") or "unrecorded" for i in others])),
        "bugs": bugs_out,
    }
    return summary, others


def score(ws: Path) -> dict:
    d = Loaded(ws, "repomedic")
    main, others = compute(d)

    baseline = None
    if (ws / "baseline" / "findings.json").exists():
        try:
            b_summary, _ = compute(Loaded(ws, "baseline"))
            meta = read_json(ws / "baseline" / "meta.json") if (ws / "baseline" / "meta.json").exists() else {}
            baseline = {"status": "scored", "meta": meta, **b_summary}
        except NeedsInput as e:
            baseline = {"status": f"not fully judged ({e})"}

    run_log = read_json(ws / "run_log.json")
    last = run_log["attempts"][-1] if run_log.get("attempts") else {}
    results_commit, key_commit = gitops.first_commit_adding(ws, "results/run.json"), gitops.first_commit_adding(ws, "key.json")
    order_ok = None
    if results_commit and key_commit:
        order_ok = gitops.is_ancestor(ws, results_commit, key_commit) and results_commit != key_commit

    out = {
        "case": d.case.name, "scored_at": utcnow(),
        "provenance": {
            "repo": d.case.repo, "release": f"{d.case.before_ref} ({d.case.before_sha[:12]})",
            "fixes_until": f"{d.case.until_ref} ({d.case.until_sha[:12]})", "latest": d.case.latest_sha[:12],
            "run_id": run_log.get("final_run_id"), "repomedic": last.get("repomedic"), "model": last.get("model"),
            "fake_run": any(a.get("fake") for a in run_log.get("attempts", [])),
            "results_commit": results_commit, "key_commit": key_commit, "key_written_after_run": order_ok,
            "key_written_by": d.key.get("generated_by") or "person",
            "triage_judges": _triage_judges(others),
        },
        **main,
        "excluded_commits": len(d.key.get("excluded", [])),
        "judge_calibration": decoy_summary(ws),
        "spot_check": _spotcheck_summary(ws),
        "baseline": baseline,
        "coverage": {"units_inventoried": len(d.snapshot.get("units", [])),
                     "units_inspected": sum(1 for r in d.inspections.values() if r.get("inspection_status") == "completed")},
    }
    write_json(ws / "score.json", out)
    from .report import render

    (ws / "score.md").write_text(render(out, others, d.by_id), encoding="utf-8")
    paths = ["matches.json", "triage.json", "score.json", "score.md"] + [
        p for p in ("spotcheck.json", "judgments", "replays.json", "replays", "decoys.json", "baseline") if (ws / p).exists()]
    gitops.ws_commit(ws, "[rmeval] scored", paths)
    return out


def _triage_judges(items: list[dict]) -> str:
    who = sorted({i.get("decided_by") for i in items if i.get("decided_by")})
    return ", ".join(who) or "n/a"


def decoy_summary(ws: Path) -> dict:
    p = ws / "decoys.json"
    if not p.exists():
        return {"status": "not done"}
    items = [i for i in read_json(p)["items"] if i.get("verdict")]
    if not items:
        return {"status": "not judged"}
    accepted = sum(1 for i in items if i["verdict"] in REAL)
    rejected = sum(1 for i in items if i["verdict"] in FALSE)
    return {"status": "done", "decoys": len(items), "accepted_as_real": accepted, "rejected": rejected,
            "unsure": len(items) - accepted - rejected, "acceptance_rate": round(accepted / len(items), 3)}


def _spotcheck_summary(ws: Path) -> dict:
    p = ws / "spotcheck.json"
    if not p.exists():
        return {"status": "not done"}
    items = read_json(p)["items"]
    done = [i for i in items if i.get("person_agrees") in (True, False)]
    agree = sum(1 for i in done if i["person_agrees"])
    return {"status": "complete" if len(done) == len(items) else "partial", "sampled": len(items), "checked": len(done),
            "agreed": agree, "agreement": round(agree / len(done), 3) if done else None}
