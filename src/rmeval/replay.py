"""Mechanical evidence: re-run RepoMedic's saved experiments (unchanged, no AI) against other versions of the code.

Per RepoMedic run, into <run dir>/replays.json:
- fix:    for each (known bug, executed finding where the bug is): the fix commit's PARENT and the fix commit.
          Differential = still_buggy on the parent AND fixed on the fix. Only that proves "this is the bug".
- audit:  every Proven finding: repeats on the scanned release, the function-removal check, the static check.
- before: one replay on the scanned release for other executed findings (needed before bisecting).
- latest: every executed finding against the latest code.
- bisect: when a finding is still_buggy on the release and fixed in the latest code, the first commit (first-parent
          line) where it became fixed. Whether that commit was a BUG FIX is decided later by the fix judges.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import audit as A
from . import gitops
from .inventory import containing
from .version import AUDIT_REPEATS
from .workspace import load_case, own_units, read_json, results_dir, run_dir, write_json

PROVEN = {"reproduced", "confirmed"}


class SandboxDown(RuntimeError):
    pass


def executed(results: Path, fid: str) -> bool:
    v = results / "verifications" / fid / "verdict.json"
    return v.is_file() and bool(json.loads(v.read_text(encoding="utf-8")).get("executed"))


def tree(ws: Path, sha: str) -> Path:
    dest = ws / "trees" / sha[:12]
    if not dest.exists():
        gitops.export_tree(ws / "history", sha, dest)
    return dest


def bug_trees(ws: Path, bug: dict) -> tuple[Path, Path]:
    """(parent tree, fix tree) for a known bug. Synthetic bugs: the mutated release vs. that one mutant reverted."""
    if bug.get("synthetic"):
        return ws / "target", ws / "trees" / f"revert-{bug['id']}"
    return tree(ws, gitops.rev(ws / "history", f"{bug['commit']}^")), tree(ws, gitops.rev(ws / "history", bug["commit"]))


def candidates(ws: Path, key: dict, findings: list[dict]) -> list[tuple[dict, dict]]:
    """(bug, finding) pairs where the finding's line lies inside one of the bug's functions (own inventory)."""
    units = own_units(ws)["units"]
    out = []
    for f in findings:
        around = {u["unit_id"] for u in containing(units, f["file_path"], int(f.get("line_number") or 0))}
        for b in key["bugs"]:
            if around & set(b["units"]):
                out.append((b, f))
    return out


def _rm_units(results: Path) -> dict:
    snap = results / "snapshot.json"
    return {u["unit_id"]: u for u in read_json(snap).get("units", [])} if snap.exists() else {}


def replay_all(ws: Path, rm, run: int = 1, log=print) -> dict:
    case = load_case(ws)
    from .key import is_locked

    if not is_locked(ws):
        raise RuntimeError("lock the answer key first (replay needs the fix commits)")
    results = results_dir(ws, run)
    out_root = run_dir(ws, run)
    key = read_json(ws / "key.json")
    findings = read_json(results / "findings.json")
    path = out_root / "replays.json"
    data = read_json(path) if path.exists() else {}
    if data.get("format") != 2:  # v1 replays (fix commit only) are not evidence under v2
        data = {"format": 2, "fix": {}, "audit": {}, "before": {}, "latest": {}, "bisect": {}, "cache": {}}
    rdir = out_root / "replays"
    rm_units = _rm_units(results)

    def rp(fid: str, against: Path, label: str, sub: str) -> dict:
        rec = rm.replay(results, fid, against, rdir / sub / fid, label)
        if rec.get("outcome") == "sandbox_unavailable":
            raise SandboxDown(f"Docker is not available: {rec.get('detail', '')}. Start Docker and run again; "
                              "progress is saved.")
        return rec

    def save():
        write_json(path, data)

    # 1. differential replay on each known bug's fix
    for b, f in candidates(ws, key, findings):
        k = f"{b['id']}:{f['finding_id']}"
        if k in data["fix"] or not executed(results, f["finding_id"]):
            continue
        parent, fix = bug_trees(ws, b)
        pr = rp(f["finding_id"], parent, f"parent of fix ({b['id']})", f"parent-{b['id']}")
        fr = rp(f["finding_id"], fix, f"fix ({b['id']})", f"fix-{b['id']}")
        diff = pr.get("outcome") == "still_buggy" and fr.get("outcome") == "fixed"
        no_change = pr.get("outcome") == "still_buggy" and fr.get("outcome") == "still_buggy"
        data["fix"][k] = {"parent": pr, "fix": fr, "differential": diff,
                          "verdict": "match" if diff else ("fix_did_not_change_it" if no_change else "inconclusive")}
        save()
        log(f"  {b['id']} x {f['finding_id']}: parent {pr.get('outcome')} -> fix {fr.get('outcome')}"
            f"{'  = SAME BUG (differential)' if diff else ''}")

    # 2. proof audit of every Proven finding
    target = ws / "target"
    for f in findings:
        fid = f["finding_id"]
        if f.get("status") not in PROVEN or fid in data["audit"] or not executed(results, fid):
            continue
        repeats = [rp(fid, target, f"audit repeat {i + 1}", f"audit-{i + 1}").get("outcome") for i in range(AUDIT_REPEATS)]
        u = rm_units.get(f["unit_id"]) or {}
        sentinel, why = None, ""
        if u and u.get("kind") != "chunk":
            stree, why = A.sentinel_tree(target, u["source_path"], int(u.get("def_line") or u.get("start_line") or 0),
                                         ws / "trees" / "sentinel" / fid)
            if stree:
                sentinel = rp(fid, stree, "audit: function body removed", "audit-sentinel").get("outcome")
                A_cleanup(stree)
        else:
            why = "module-level code"
        issues = A.static_issues(A.spec_text(results / "verifications" / fid), u.get("qualified_name", ""))
        data["audit"][fid] = {"repeats": repeats, "sentinel": sentinel, "static_issues": issues,
                              **A.verdict_of(repeats, sentinel, why, issues)}
        save()
        log(f"  audit {fid}: {data['audit'][fid]['result']} ({data['audit'][fid]['why'][:90]})")

    # 3. the scanned release (for findings not already re-run by the audit), then the latest code
    for f in findings:
        fid = f["finding_id"]
        if not executed(results, fid):
            continue
        if fid not in data["audit"] and fid not in data["before"]:
            data["before"][fid] = rp(fid, target, "scanned release", "before")
            save()
        if case.kind == "history" and fid not in data["latest"]:
            data["latest"][fid] = rp(fid, tree(ws, case.latest_sha), f"latest {case.latest_sha[:12]}", "latest")
            save()
            log(f"  {fid} vs latest: {data['latest'][fid].get('outcome')}")

    # 4. bisect behaviors that changed between the release and the latest code
    if case.kind == "history":
        line = None
        for f in findings:
            fid = f["finding_id"]
            if fid in data["bisect"] or data["latest"].get(fid, {}).get("outcome") != "fixed":
                continue
            before = data["audit"].get(fid, {}).get("repeats", [None])[0] or data["before"].get(fid, {}).get("outcome")
            if before != "still_buggy":
                data["bisect"][fid] = {"status": "skipped", "why": f"not still_buggy on the release ({before})"}
                save()
                continue
            if line is None:
                line = gitops.first_parent_commits(ws / "history", case.before_sha, case.latest_sha)
            data["bisect"][fid] = _bisect(ws, fid, line, lambda sha, fid=fid: _cached(data, fid, sha, rp, ws, save))
            save()
            log(f"  bisect {fid}: {data['bisect'][fid].get('commit', '')[:12]} {data['bisect'][fid].get('status')}")

    save()
    paths = [p.relative_to(ws).as_posix() for p in (path, rdir) if p.exists()]
    gitops.ws_commit(ws, f"[rmeval] replays (run {run}): differential fix, proof audit, latest, bisect", paths)
    return data


def A_cleanup(p: Path) -> None:
    import shutil

    shutil.rmtree(p, ignore_errors=True)


def _cached(data: dict, fid: str, sha: str, rp, ws: Path, save) -> str:
    k = f"{fid}@{sha[:12]}"
    if k not in data["cache"]:
        data["cache"][k] = rp(fid, tree(ws, sha), f"bisect {sha[:12]}", f"bisect-{sha[:12]}").get("outcome")
        save()
    return data["cache"][k]


def _bisect(ws: Path, fid: str, line: list[str], outcome) -> dict:
    """First commit on the first-parent line where the experiment says 'fixed'. Assumes the change is monotonic
    (the usual case); every probed commit is recorded so a non-monotonic history is visible."""
    if not line:
        return {"status": "skipped", "why": "the release is not on the latest version's first-parent line"}
    lo, hi = -1, len(line) - 1  # line[lo] (the release) is buggy, line[hi] (latest) is fixed
    steps = []
    while hi - lo > 1:
        mid = (lo + hi) // 2
        o = outcome(line[mid])
        steps.append({"commit": line[mid][:12], "outcome": o})
        if o == "fixed":
            hi = mid
        else:
            lo = mid
    info = gitops.commit_info(ws / "history", line[hi])
    return {"status": "found", "commit": info["commit"], "subject": info["subject"], "steps": steps}
