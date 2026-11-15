"""Score RepoMedic's saved results against the locked answer key.

Three stages, each needing a human (or an independent judge) decision the tool won't fake:
1. matches.json: for each known bug, every finding in the same function, marked same_bug true/false.
   Pairs are generated mechanically (same function); only the "same wrong behavior" call is judged.
2. triage.json: every finding that isn't a known bug, marked still_present / fixed_later / not_a_bug /
   unsure. A hint says whether the flagged code still exists in the repo's latest version.
3. score.json + score.md: computed only from those files, then committed.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from . import gitops
from .workspace import load_case, read_json, utcnow, write_json

PROVEN = {"reproduced", "confirmed"}
DISPROVEN = {"not_reproduced"}
VERDICTS = {"still_present", "fixed_later", "not_a_bug", "unsure"}
REAL = {"still_present", "fixed_later"}


class NeedsInput(Exception):
    """Scoring paused: a judgment file needs filling in."""


def label(f: dict) -> str:
    if f["status"] in PROVEN:
        return "Proven*" if f.get("proof_qualifier") else "Proven"
    if f["status"] in DISPROVEN:
        return "Disproven"
    return "Not yet proven"


def _latest_inspections(results: Path) -> dict[str, dict]:
    import json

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


def _snippet_hint(hist: Path, latest_sha: str, f: dict) -> str:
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
    selected = set(snapshot.get("selected_unit_ids", inventoried))
    reasons = []
    for u in units:
        if u not in inventoried:
            reasons.append("not inventoried by RepoMedic")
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


def score(ws: Path) -> dict:
    case = load_case(ws)
    results = ws / "results"
    if not gitops.is_committed_and_clean(ws, "results/run.json"):
        raise RuntimeError("no saved, committed RepoMedic results; run `rmeval run` first")
    if not gitops.is_committed_and_clean(ws, "key.json"):
        raise RuntimeError("the answer key isn't locked; run `rmeval lock-key` first (and don't edit it afterwards)")

    key = read_json(ws / "key.json")
    findings = read_json(results / "findings.json")
    snapshot = read_json(results / "snapshot.json")
    inspections = _latest_inspections(results)
    by_id = {f["finding_id"]: f for f in findings}
    unit_findings: dict[str, list[dict]] = {}
    for f in findings:
        unit_findings.setdefault(f["unit_id"], []).append(f)

    # ---- stage 1: matches
    mpath = ws / "matches.json"
    if not mpath.exists():
        pairs = []
        for b in key["bugs"]:
            for u in b["units"]:
                for f in unit_findings.get(u, []):
                    pairs.append({
                        "bug_id": b["id"], "bug_wrong_behavior": b["wrong_behavior"],
                        "finding_id": f["finding_id"], "finding": f["description"],
                        "finding_trigger": f.get("trigger", ""), "where": f"{f['file_path']}:{f['line_number']}",
                        "finding_label": label(f), "same_bug": None, "note": "",
                    })
        write_json(mpath, {"instructions": "For each pair set same_bug to true only if the finding describes the "
                           "SAME wrong behavior as the known bug (rules.md). Add a short note.", "pairs": pairs})
        if pairs:
            raise NeedsInput(f"matches.json created with {len(pairs)} pair(s) to judge (same_bug true/false)")
    matches = read_json(mpath)
    undecided = [p for p in matches["pairs"] if p.get("same_bug") not in (True, False)]
    if undecided:
        raise NeedsInput(f"matches.json: {len(undecided)} pair(s) still need same_bug true/false")

    matched_findings = {p["finding_id"] for p in matches["pairs"] if p["same_bug"] is True}

    # ---- stage 2: triage of every other finding
    tpath = ws / "triage.json"
    others = [f for f in findings if f["finding_id"] not in matched_findings]
    if not tpath.exists():
        hist = ws / "history"
        items = [{
            "finding_id": f["finding_id"], "where": f"{f['file_path']}:{f['line_number']}",
            "finding": f["description"], "trigger": f.get("trigger", ""),
            "expected": f.get("expected_behavior", ""), "actual": f.get("predicted_actual_behavior", ""),
            "finding_label": label(f),
            "hint": _snippet_hint(hist, case.latest_sha, f) if hist.is_dir() else "history/ missing",
            "verdict": None, "note": "",
        } for f in others]
        write_json(tpath, {"instructions": "verdict: still_present (real bug, unfixed) | fixed_later (real bug, fixed "
                           "after the scanned release) | not_a_bug (false alarm) | unsure. Judge from the code; the "
                           "hint is only a clue.", "items": items})
        if items:
            raise NeedsInput(f"triage.json created with {len(items)} other finding(s) to judge")
    triage = read_json(tpath)
    bad = [t for t in triage["items"] if t.get("verdict") not in VERDICTS]
    if bad:
        raise NeedsInput(f"triage.json: {len(bad)} finding(s) still need a verdict ({', '.join(sorted(VERDICTS))})")

    # ---- stage 3: compute
    bugs_out = []
    for b in key["bugs"]:
        hits = [by_id[p["finding_id"]] for p in matches["pairs"] if p["bug_id"] == b["id"] and p["same_bug"] is True]
        labels = [label(f) for f in hits]
        best = next((lab for lab in ("Proven", "Proven*", "Not yet proven", "Disproven") if lab in labels), None)
        bugs_out.append({
            "id": b["id"], "units": b["units"], "wrong_behavior": b["wrong_behavior"], "commit": b["commit"],
            "found": bool(hits), "best_label": best, "finding_ids": [f["finding_id"] for f in hits],
            "missed_reason": None if hits else _missed_reason(b["units"], snapshot, inspections, unit_findings),
        })

    n = len(bugs_out)
    found = [b for b in bugs_out if b["found"]]
    verdict_of = {t["finding_id"]: t["verdict"] for t in triage["items"]}
    other_counts = Counter(verdict_of.values())
    proven_others = [fid for fid in verdict_of if label(by_id[fid]).startswith("Proven")]

    def precision(fids: list[str]) -> dict:
        real = sum(1 for fid in fids if fid in matched_findings or verdict_of.get(fid) in REAL)
        false = sum(1 for fid in fids if verdict_of.get(fid) == "not_a_bug")
        judged = real + false
        return {"real": real, "false_alarms": false, "unsure": len(fids) - judged,
                "precision": round(real / judged, 3) if judged else None}

    all_ids = [f["finding_id"] for f in findings]
    proven_ids = [f["finding_id"] for f in findings if label(f).startswith("Proven")]

    run_log = read_json(ws / "run_log.json")
    order_ok = None
    results_commit, key_commit = gitops.first_commit_adding(ws, "results/run.json"), gitops.first_commit_adding(ws, "key.json")
    if results_commit and key_commit:
        order_ok = gitops.is_ancestor(ws, results_commit, key_commit) and results_commit != key_commit

    out = {
        "case": case.name, "scored_at": utcnow(),
        "provenance": {
            "repo": case.repo, "release": f"{case.before_ref} ({case.before_sha[:12]})",
            "fixes_until": f"{case.until_ref} ({case.until_sha[:12]})", "latest": case.latest_sha[:12],
            "run_id": run_log.get("final_run_id"),
            "repomedic": (run_log["attempts"][-1].get("repomedic") if run_log.get("attempts") else None),
            "model": (run_log["attempts"][-1].get("model") if run_log.get("attempts") else None),
            "fake_run": any(a.get("fake") for a in run_log.get("attempts", [])),
            "results_commit": results_commit, "key_commit": key_commit,
            "key_written_after_run": order_ok,
        },
        "known_bugs": {
            "total": n, "found": len(found),
            "found_proven": sum(1 for b in found if b["best_label"] == "Proven"),
            "found_proven_star": sum(1 for b in found if b["best_label"] == "Proven*"),
            "found_not_yet_proven": sum(1 for b in found if b["best_label"] == "Not yet proven"),
            "found_but_disproven": sum(1 for b in found if b["best_label"] == "Disproven"),
            "recall": round(len(found) / n, 3) if n else None,
        },
        "other_findings": {"total": len(others), **{v: other_counts.get(v, 0) for v in sorted(VERDICTS)},
                           "proven_false_alarms": sum(1 for fid in proven_others if verdict_of[fid] == "not_a_bug")},
        "precision_all_findings": precision(all_ids),
        "precision_proven_findings": precision(proven_ids),
        "excluded_commits": len(key.get("excluded", [])),
        "bugs": bugs_out,
        "coverage": {"units_inventoried": len(snapshot.get("units", [])),
                     "units_inspected": sum(1 for r in inspections.values() if r.get("inspection_status") == "completed")},
    }
    write_json(ws / "score.json", out)
    from .report import render

    (ws / "score.md").write_text(render(out, triage["items"], by_id), encoding="utf-8")
    gitops.ws_commit(ws, "[rmeval] scored", ["matches.json", "triage.json", "score.json", "score.md"])
    return out
