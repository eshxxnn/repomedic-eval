"""Append-only results ledger and version-to-version comparison.

Every `score` appends one line per RepoMedic run. `compare` lines up two RepoMedic commits on the cases both were
scored on (same eval version), bug by bug: which known bugs one found and the other didn't. That paired view is far
more sensitive than comparing two percentages, and it lists regressions explicitly.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path

from .stats import mcnemar_exact, wilson
from .workspace import read_json, utcnow


def ledger_path(ws: Path | None = None) -> Path:
    env = os.environ.get("RMEVAL_LEDGER")
    if env:
        return Path(env)
    return (ws.parent if ws else Path.cwd()) / "ledger.jsonl"


def append(ws: Path, s: dict, path: Path | None = None) -> Path:
    path = path or ledger_path(ws)
    rm = (s["provenance"].get("repomedic") or {})
    from .workspace import key_fingerprint

    key_fp = key_fingerprint(read_json(ws / "key.json")) if (ws / "key.json").exists() else None
    lines = []
    for run in s["runs"]:
        lines.append({
            "logged_at": utcnow(), "case": s["case"], "split": s["split"], "kind": s["kind"],
            "eval_version": s["eval_version"], "judge_version": s["judge_version"], "key": key_fp,
            "repomedic_commit": rm.get("commit"), "repomedic_dirty": rm.get("dirty"), "run": run["variant"],
            "model": s["provenance"].get("model"),
            "key_reviewed": s["provenance"].get("key_reviewed_by_person"), "review": s["review"]["status"],
            "bugs_total": run["known_bugs"]["total"],
            "bugs_found": sorted(b["id"] for b in run["known_bugs"]["bugs"] if b["found"]),
            "memorized": s.get("memory_probe", {}).get("memorized_bugs", []),
            "findings": run["precision"]["findings"], "credited": run["precision"]["credited"],
            "worth_fixing": run["precision"]["worth_fixing"],
            "precision_headline": run["precision"]["headline"], "precision_basis": run["precision"]["headline_basis"],
            "false_proven": run["precision"]["false_proven"], "cost_usd": run["cost"].get("notional_usd"),
            "baselines": {k: {"bugs_found": b["known_bugs"]["found"], "precision_headline": b["precision"]["headline"],
                              "worth_fixing": b["precision"]["worth_fixing"]} for k, b in s["baselines"].items()},
        })
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for rec in lines:
            fh.write(json.dumps(rec) + "\n")
    return path


def read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    # latest entry per (case, commit, run, eval version)
    latest = {}
    for r in out:
        latest[(r["case"], r.get("repomedic_commit"), r["run"], r["eval_version"])] = r
    return list(latest.values())


def _select(rows: list[dict], commit: str) -> dict[str, list[dict]]:
    by_case = defaultdict(list)
    for r in rows:
        if (r.get("repomedic_commit") or "").startswith(commit):
            by_case[r["case"]].append(r)
    return by_case


def compare(path: Path, a: str, b: str) -> dict:
    rows = read(path)
    A, B = _select(rows, a), _select(rows, b)
    shared = sorted(set(A) & set(B))
    if not shared:
        raise ValueError(f"no case was scored for both {a} and {b}")
    for c in shared:  # bug B7 must mean the same bug on both sides
        keys = {r.get("key") for r in A[c] + B[c]}
        if None in keys:
            raise ValueError(f"case {c}: a score predates answer-key fingerprints; re-run `rmeval score` on it")
        if len(keys) > 1:
            raise ValueError(f"case {c} was scored against different answer keys; recall can't be compared bug by bug "
                             "(use `rmeval init --key-from` to reuse one key)")
    versions = {r["eval_version"] for c in shared for r in A[c] + B[c]}
    if len(versions) > 1:
        raise ValueError(f"cases were scored with different eval versions {sorted(versions)}; re-score them under one")
    only_a, only_b, both, neither = [], [], 0, 0
    tot = {"a_found": 0.0, "b_found": 0.0, "bugs": 0, "a_prec": [], "b_prec": []}
    per_case = []
    for c in shared:
        ra, rb = A[c], B[c]
        holdout = ra[0]["split"] == "holdout"
        bugs = [f"B{i + 1}" for i in range(ra[0]["bugs_total"])]
        fa = {x: sum(x in r["bugs_found"] for r in ra) / len(ra) for x in bugs}  # share of runs that found it
        fb = {x: sum(x in r["bugs_found"] for r in rb) / len(rb) for x in bugs}
        for x in bugs:
            ga, gb = fa[x] >= 0.5, fb[x] >= 0.5
            if ga and not gb:
                only_a.append(f"{c}:{x}" if not holdout else f"{c}:(holdout)")
            elif gb and not ga:
                only_b.append(f"{c}:{x}" if not holdout else f"{c}:(holdout)")
            elif ga and gb:
                both += 1
            else:
                neither += 1
        tot["a_found"] += sum(fa.values())
        tot["b_found"] += sum(fb.values())
        tot["bugs"] += len(bugs)
        tot["a_prec"] += [r["precision_headline"] for r in ra if r["precision_headline"] is not None]
        tot["b_prec"] += [r["precision_headline"] for r in rb if r["precision_headline"] is not None]
        per_case.append({"case": c, "split": ra[0]["split"], "a_found": round(sum(fa.values()), 2),
                         "b_found": round(sum(fb.values()), 2), "bugs": len(bugs)})

    def mean(xs):
        return round(sum(xs) / len(xs), 3) if xs else None

    return {"a": a, "b": b, "eval_version": versions.pop(), "cases": per_case,
            "recall_a": round(tot["a_found"] / tot["bugs"], 3) if tot["bugs"] else None,
            "recall_a_ci": wilson(round(tot["a_found"]), tot["bugs"]),
            "recall_b": round(tot["b_found"] / tot["bugs"], 3) if tot["bugs"] else None,
            "recall_b_ci": wilson(round(tot["b_found"]), tot["bugs"]),
            "precision_a": mean(tot["a_prec"]), "precision_b": mean(tot["b_prec"]),
            "found_only_by_a": only_a, "found_only_by_b": only_b, "found_by_both": both, "found_by_neither": neither,
            "mcnemar_p": mcnemar_exact(len(only_a), len(only_b))}


def render_compare(c: dict) -> str:
    pct = lambda x: "n/a" if x is None else f"{x * 100:.0f}%"  # noqa: E731
    L = [f"Comparing RepoMedic {c['a']} (A) with {c['b']} (B), eval {c['eval_version']}",
         f"  recall    A {pct(c['recall_a'])} {c['recall_a_ci']}   B {pct(c['recall_b'])} {c['recall_b_ci']}",
         f"  precision A {pct(c['precision_a'])}   B {pct(c['precision_b'])}",
         f"  bugs found by both {c['found_by_both']}, neither {c['found_by_neither']}",
         f"  only A ({len(c['found_only_by_a'])}): {', '.join(c['found_only_by_a']) or '-'}",
         f"  only B ({len(c['found_only_by_b'])}): {', '.join(c['found_only_by_b']) or '-'}",
         f"  paired test (exact McNemar) p = {c['mcnemar_p']}"
         + ("  -> no evidence of a real difference" if c["mcnemar_p"] is None or c["mcnemar_p"] > 0.05 else "")]
    for pc in c["cases"]:
        L.append(f"  {pc['case']} [{pc['split']}]: A {pc['a_found']} / B {pc['b_found']} of {pc['bugs']}")
    return "\n".join(L)
