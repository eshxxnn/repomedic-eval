"""Score a case under eval v2: adversarial defaults, conservative numbers, failures first.

- Credit only with evidence (see assess.py). Unsure, disputed, vague and unverified findings count AGAINST the
  variant: precision is credited unique defects / ALL findings.
- A false Proven label (failed audit) counts twice in the denominator.
- Judge leniency, measured on planted items, is charged against judge-credited findings using the upper
  confidence bound of the false-acceptance rate.
- Coverage and misses use rmeval's own inventory, not RepoMedic's.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from . import gitops
from . import judges as J
from .assess import Variant, apply_review_and_credit, calibration_summary, label
from .inventory import containing
from .stats import corrected_true_count, wilson
from .version import EVAL_VERSION, judge_version
from .workspace import load_case, own_units, read_json, results_dir, utcnow, variant_names, write_json


class NeedsInput(Exception):
    """Scoring paused: decisions are missing."""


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


def coverage(ws: Path, results: Path) -> dict:
    """Map rmeval's units to RepoMedic's inventory and inspections. Returns per-unit status + counts."""
    units = own_units(ws)["units"]
    snap = read_json(results / "snapshot.json")
    rm_units = snap.get("units", [])
    selected = set(snap.get("selected_unit_ids") or [u["unit_id"] for u in rm_units])
    insp = _latest_inspections(results)
    status = {}
    for u in units:
        hits = [r for r in rm_units if r["source_path"] == u["source_path"]
                and r["start_line"] <= u["def_line"] <= r["end_line"]]
        hits.sort(key=lambda r: (r.get("kind") == "chunk", r["end_line"] - r["start_line"]))
        if not hits:
            status[u["unit_id"]] = "not inventoried by RepoMedic"
        elif hits[0]["unit_id"] not in selected:
            status[u["unit_id"]] = "outside RepoMedic's scan scope"
        elif insp.get(hits[0]["unit_id"], {}).get("inspection_status") != "completed":
            status[u["unit_id"]] = f"not inspected ({insp.get(hits[0]['unit_id'], {}).get('inspection_status', 'never checked')})"
        else:
            status[u["unit_id"]] = "inspected"
    c = Counter(status.values())
    return {"units": len(units), "inspected": c.get("inspected", 0),
            "not_inventoried": c.get("not inventoried by RepoMedic", 0),
            "not_inspected": sum(n for s, n in c.items() if s.startswith("not inspected") or s.startswith("outside")),
            "status": status}


def _review(ws: Path) -> dict | None:
    p = ws / "review.json"
    return read_json(p) if p.exists() else None


def summarize(ws: Path, v: Variant, cal: dict, review: dict | None, memorized: set[str]) -> dict:
    sample = v.d.get("sample")
    pool = set(sample["ids"]) if sample else {f["finding_id"] for f in v.findings}
    undecided = [fid for fid, r in v.d["findings"].items() if fid in pool and r.get("gate") and r.get("claim") is None]
    if len(v.d["findings"]) < len(v.findings) or undecided or "dedup" not in v.d:
        raise NeedsInput(f"{v.name}: not fully assessed; run `rmeval judge`")
    apply_review_and_credit(v, review)
    v.save()
    recs_all = {f["finding_id"]: v.rec(f["finding_id"]) for f in v.findings}
    recs = {fid: r for fid, r in recs_all.items() if fid in pool}  # precision is measured on the judged pool
    audit = v.replays.get("audit", {})
    false_proven = sorted(fid for fid, a in audit.items() if a.get("result") == "failed")
    n = len(v.findings)
    factor = n / len(pool) if pool else 1.0  # sampled baselines: counts are estimates scaled to all findings
    denom = len(pool) + len(false_proven)  # a false Proven counts twice

    credited = [fid for fid, r in recs.items() if r.get("credited")]
    groups = Counter(r["evidence"]["group"] for r in recs.values() if r.get("credited"))
    worth = [fid for fid in credited if recs[fid].get("worth_fixing")]
    worth_groups = Counter(recs[fid]["evidence"]["group"] for fid in worth)

    # leniency correction
    fa = (cal.get("false_accept") or {}).get("ci", (None, None))[1] if cal.get("status") == "done" else None
    fi = (cal.get("intended") or {}).get("ci", (None, None))[1] if cal.get("status") == "done" else None
    if cal.get("status") == "done" and fi is None:
        fi = fa
    judged_claims = [fid for fid, r in recs.items() if r.get("gate") and str(r.get("final_claim_by", "")).startswith("judges")]
    judged_defects_sb = [fid for fid, r in recs.items()
                         if r.get("final_claim_by") == "sandbox (audited)" and str(r.get("final_defect_by", "")).startswith("judges")]
    rj = corrected_true_count(groups.get("judges", 0), len(judged_claims), fa)
    rs = corrected_true_count(groups.get("sandbox+judges", 0), len(judged_defects_sb), fi)
    hard = groups.get("mechanical", 0) + groups.get("person", 0)
    corrected = None if rj is None or rs is None else round(hard + rj + rs, 2)

    def scale(count: int, r: float | None, a: int) -> float:
        return 0.0 if not a or r is None else count * r / a

    worth_corrected = None if corrected is None else round(
        worth_groups.get("mechanical", 0) + worth_groups.get("person", 0)
        + scale(worth_groups.get("judges", 0), rj, groups.get("judges", 0))
        + scale(worth_groups.get("sandbox+judges", 0), rs, groups.get("sandbox+judges", 0)), 2)

    def pct(k):
        return None if k is None or not denom else round(k / denom, 3)

    def est(x):
        return None if x is None else (round(x * factor, 1) if sample else x)

    precision = {
        "findings": n, "false_proven": len(false_proven), "denominator": denom,
        "sampled": {"judged": len(pool), "of": n, "seed": sample["seed"]} if sample else None,
        "credited": est(len(credited)), "credited_by": dict(groups), "worth_fixing": est(len(worth)),
        "raw": pct(len(credited)), "raw_ci": wilson(len(credited), denom),
        "corrected": pct(corrected), "corrected_count": est(corrected),
        "evidence_only": pct(groups.get("mechanical", 0)),
        "worth_fixing_raw": pct(len(worth)), "worth_fixing_corrected": pct(worth_corrected),
        "worth_fixing_corrected_count": est(worth_corrected),
        "headline": pct(corrected) if corrected is not None else pct(groups.get("mechanical", 0)),
        "headline_basis": "leniency-corrected" if corrected is not None else "mechanical evidence only (judges uncalibrated)",
    }

    # known bugs
    cov = coverage(ws, v.results) if v.is_rm else None
    bugs = []
    for b in v.key["bugs"]:
        ms = [m for m in v.d["matches"].values() if m["bug_id"] == b["id"] and m.get("final_same_bug")
              and recs_all[m["finding_id"]].get("gate") and recs_all[m["finding_id"]].get("final_claim") != "false"]
        found = bool(ms)
        hits = [v.by_id[m["finding_id"]] for m in ms]
        by = "replay" if any(m["final_by"] == "replay:differential" for m in ms) else (ms[0]["final_by"] if ms else None)
        reason = None
        if not found:
            reason = _missed_reason(ws, v, b, cov)
        bugs.append({"id": b["id"], "units": b["units"], "wrong_behavior": b["wrong_behavior"], "commit": b["commit"],
                     "disputed": b.get("disputed", False), "memorized": b["id"] in memorized,
                     "found": found, "found_by": by, "finding_ids": [h["finding_id"] for h in hits],
                     "best_label": next((lab for lab in ("Proven", "Proven*", "Not yet proven", "Disproven")
                                         if lab in [label(h) for h in hits]), None) if v.is_rm and hits else None,
                     "missed_reason": reason})
    total = len(bugs)
    nfound = sum(1 for b in bugs if b["found"])
    clean = [b for b in bugs if not b["memorized"]]
    known = {"total": total, "found": nfound, "recall": round(nfound / total, 3) if total else None,
             "recall_ci": wilson(nfound, total),
             "found_by_replay": sum(1 for b in bugs if b["found_by"] == "replay"),
             "disputed": sum(1 for b in bugs if b["disputed"]),
             "recall_without_memorized": round(sum(b["found"] for b in clean) / len(clean), 3) if clean else None,
             "memorized": sum(1 for b in bugs if b["memorized"]), "bugs": bugs}

    # failures, worst first
    false_alarms = []
    for f in v.findings:
        if f["finding_id"] not in pool:
            continue
        r = recs[f["finding_id"]]
        if r.get("credited") or r.get("duplicate_of") or not r.get("gate"):
            continue
        if r.get("final_claim") == "false" or (r.get("final_claim") == "true" and r.get("final_defect") not in J.REAL):
            false_alarms.append(_brief(f, r, v))
    false_alarms.sort(key=lambda x: (x["label"] != "Proven", x["where"]))
    failures = {
        "missed_known_bugs": [b for b in bugs if not b["found"]],
        "false_proven": [{**_brief(v.by_id[fid], recs[fid], v), "audit": audit[fid]["why"]} for fid in false_proven],
        "false_alarms": false_alarms,
        "unverified": [_brief(f, recs_all[f["finding_id"]], v) for f in v.findings if f["finding_id"] in pool
                       and recs_all[f["finding_id"]].get("gate") and recs_all[f["finding_id"]].get("final_claim") == "unknown"],
        "vague": [_brief(f, recs_all[f["finding_id"]], v) for f in v.findings if not recs_all[f["finding_id"]].get("gate")],
        "duplicates": [_brief(f, recs_all[f["finding_id"]], v) for f in v.findings if recs_all[f["finding_id"]].get("duplicate_of")],
        "discarded_real_bugs": [_brief(f, recs_all[f["finding_id"]], v) for f in v.findings
                                if v.is_rm and label(f) == "Disproven" and recs_all[f["finding_id"]].get("credited")],
    }
    audits = Counter(a.get("result") for a in audit.values())
    out = {"variant": v.name, "known_bugs": known, "precision": precision, "failures": failures,
           "proof_audit": {"proven": sum(1 for f in v.findings if label(f).startswith("Proven")), **dict(audits),
                           "function_removal_checked": sum(1 for a in audit.values() if a.get("sentinel_checked"))}
           if v.is_rm else None,
           "coverage": {k: cov[k] for k in ("units", "inspected", "not_inventoried", "not_inspected")} if cov else None,
           "cost": _cost(ws, v)}
    return out


def _brief(f: dict, r: dict, v: Variant) -> dict:
    return {"finding_id": f["finding_id"], "where": f"{f['file_path']}:{f.get('line_number')}",
            "label": label(f) if v.is_rm else "baseline", "claim": (f.get("description") or "")[:240],
            "why": r.get("uncredited_reason") or "", "claim_by": r.get("final_claim_by"), "defect": r.get("final_defect")}


def _missed_reason(ws: Path, v: Variant, b: dict, cov: dict | None) -> str:
    units = own_units(ws)["units"]
    in_units = [f for f in v.findings
                if {u["unit_id"] for u in containing(units, f["file_path"], int(f.get("line_number") or 0))} & set(b["units"])]
    reasons = []
    for u in b["units"]:
        st = cov["status"].get(u, "unknown") if cov else "n/a"
        if cov and st != "inspected":
            reasons.append(st)
        elif in_units:
            reasons.append("a different (or uncredited) finding in this function: wrong cause in the right place")
        else:
            reasons.append("inspected; no finding in this function" if cov else "no finding in this function")
    return "; ".join(sorted(set(reasons)))


def _cost(ws: Path, v: Variant) -> dict:
    if v.is_rm:
        run = read_json(v.results / "run.json")
        return {"notional_usd": run.get("notional_cost_usd"), "basis": "RepoMedic run.json (scan + verification)"}
    meta = read_json(v.dir / "meta.json") if (v.dir / "meta.json").exists() else {}
    return {"notional_usd": meta.get("cost_usd"), "calls": meta.get("calls"), "basis": "baseline meta.json"}


def _judge_version(ws: Path) -> tuple[str, list[str]]:
    models = set()
    for p in (ws / "judgments").rglob("*.json") if (ws / "judgments").exists() else []:
        if "archive" in p.parts:
            continue
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        j = rec.get("judge") or {}
        for m in j.get("resolved") or [j.get("model")]:
            if m:
                models.add(m)
    prompts = {k: getattr(J, k) for k in dir(J) if k.endswith(("_SYSTEM", "_SCHEMA"))}
    prompts = {k: v if isinstance(v, str) else json.dumps(v, sort_keys=True) for k, v in prompts.items()}
    return judge_version(prompts, sorted(models)), sorted(models)


def _compare(rm_runs: list[dict], baselines: dict[str, dict]) -> dict | None:
    if not baselines or not rm_runs:
        return None
    worst = min(rm_runs, key=lambda s: (s["precision"]["worth_fixing_corrected_count"] or s["precision"]["worth_fixing"],
                                        s["known_bugs"]["found"]))

    def worth(s):
        p = s["precision"]
        return p["worth_fixing_corrected_count"] if p["worth_fixing_corrected_count"] is not None else p["worth_fixing"]

    def prec(s):
        return s["precision"]["headline"] or 0.0

    def cost_per(s):
        c, w = s["cost"].get("notional_usd"), worth(s)
        return None if c is None or not w else round(c / w, 3)

    best_name = max(baselines, key=lambda k: (worth(baselines[k]), prec(baselines[k])))
    best = baselines[best_name]
    rows = []
    for metric, a, b, higher_better in (
            ("known bugs found", worst["known_bugs"]["found"], best["known_bugs"]["found"], True),
            ("worth-fixing defects (credited, corrected)", worth(worst), worth(best), True),
            ("precision (headline)", prec(worst), prec(best), True),
            ("notional cost per worth-fixing defect (USD)", cost_per(worst), cost_per(best), False)):
        if a is None or b is None:
            res = "n/a"
        elif a == b:
            res = "tie"
        else:
            res = "RepoMedic" if (a > b) == higher_better else best_name
        rows.append({"metric": metric, "repomedic": a, "baseline": b, "winner": res})
    wins = sum(1 for r in rows if r["winner"] == "RepoMedic")
    return {"repomedic_run": worst["variant"], "best_baseline": best_name, "rows": rows, "repomedic_wins": wins,
            "of": sum(1 for r in rows if r["winner"] != "n/a")}


def score(ws: Path, append_ledger: bool = True) -> dict:
    case = load_case(ws)
    from .key import is_locked

    if not is_locked(ws):
        raise RuntimeError("the answer key isn't locked; run `rmeval lock-key` first")
    key = read_json(ws / "key.json")
    cal = calibration_summary(ws)
    review = _review(ws)
    mem = read_json(ws / "memory_probe.json") if (ws / "memory_probe.json").exists() else None
    memorized = set(mem["memorized_bugs"]) if mem else set()

    rm_runs, baselines = [], {}
    for name in variant_names(ws):
        s = summarize(ws, Variant(ws, name), cal, review, memorized)
        (rm_runs.append(s) if name.startswith("repomedic") else baselines.__setitem__(name, s))
    if not rm_runs:
        raise NeedsInput("no RepoMedic run has been assessed")

    run_log = read_json(ws / "run_log.json")
    attempts = [a for a in run_log.get("attempts", []) if a.get("status") == "completed"]
    result_commits = [gitops.first_commit_adding(ws, f"{results_dir(ws, i).relative_to(ws).as_posix()}/run.json")
                      for i in range(1, case.runs + 1)]
    key_commit = gitops.first_commit_adding(ws, "key.json")
    order_ok = None
    if key_commit and all(result_commits):
        order_ok = all(rc != key_commit and gitops.is_ancestor(ws, rc, key_commit) for rc in result_commits)
    jv, models = _judge_version(ws)
    rv = review or {}
    review_status = {"status": "not done"} if not review else {
        "status": "complete" if all(i.get("done") for i in rv["items"]) else "partial",
        "sampled": len(rv["items"]), "done": sum(1 for i in rv["items"] if i.get("done")),
        "agreement": rv.get("agreement"), "kappa": rv.get("kappa")}

    def agg(key_fn):
        vals = [key_fn(s) for s in rm_runs if key_fn(s) is not None]
        return {"mean": round(sum(vals) / len(vals), 3) if vals else None, "worst": min(vals) if vals else None,
                "runs": vals}

    out = {
        "case": case.name, "scored_at": utcnow(), "eval_version": EVAL_VERSION, "judge_version": jv,
        "split": case.split, "kind": case.kind,
        "provenance": {
            "repo": case.repo, "release": f"{case.before_ref} ({case.before_sha[:12]})",
            "fixes_until": f"{case.until_ref} ({case.until_sha[:12]})" if case.until_sha else case.until_ref,
            "latest": case.latest_sha[:12],
            "runs_declared": case.runs, "runs_scored": len(rm_runs),
            "run_ids": run_log.get("final_run_ids") or {"1": run_log.get("final_run_id")},
            "repomedic": attempts[-1].get("repomedic") if attempts else None,
            "model": attempts[-1].get("model") if attempts else None,
            "fake_run": any(a.get("fake") for a in run_log.get("attempts", [])),
            "key_written_after_all_runs": order_ok, "key_written_by": key.get("generated_by") or "person",
            "key_reviewed_by_person": bool(key.get("reviewed_by_person")),
            "judge_models": models,
        },
        "excluded_commits": len(key.get("excluded", [])),
        "calibration": cal, "review": review_status,
        "memory_probe": {"memorized_bugs": sorted(memorized), "remembers_anything": (mem or {}).get("answer", {}).get("remembers_anything")}
        if mem else {"status": "not done"},
        "runs": rm_runs, "baselines": baselines,
        "aggregate": {"recall": agg(lambda s: s["known_bugs"]["recall"]),
                      "precision": agg(lambda s: s["precision"]["headline"])},
        "versus_best_baseline": _compare(rm_runs, baselines),
    }
    write_json(ws / "score.json", out)
    from .report import render

    (ws / "score.md").write_text(render(out), encoding="utf-8")
    paths = ["score.json", "score.md"] + [p for p in ("calibration.json", "review.json", "memory_probe.json", "judgments")
                                          if (ws / p).exists()]
    for name in variant_names(ws):
        d = Variant(ws, name).path
        if d.exists():
            paths.append(d.relative_to(ws).as_posix())
    gitops.ws_commit(ws, "[rmeval] scored (eval v2)", paths)
    if append_ledger and not out["provenance"]["fake_run"]:
        from .ledger import append

        append(ws, out)
    return out
