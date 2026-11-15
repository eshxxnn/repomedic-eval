"""Mechanical evidence: re-run RepoMedic's saved experiments against later versions of the code.

- For a finding in the same function as a known bug: replay against the FIX commit. If the bug input
  now behaves correctly, the maintainers' fix changed exactly the behavior RepoMedic flagged, so the
  finding is that bug, with no judge involved.
- For every executed finding: replay against the LATEST version. "fixed" means the behavior was
  later corrected (a real bug, fixed later). "still_buggy" is only a clue: a false alarm also stays
  "still buggy", so that case still goes to a judge.

Runs after the key is locked (it needs the fix commits) and makes no AI calls.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import gitops
from .workspace import load_case, read_json, write_json


def _executed(results: Path, fid: str) -> bool:
    v = results / "verifications" / fid / "verdict.json"
    return v.is_file() and bool(json.loads(v.read_text(encoding="utf-8")).get("executed"))


def _tree(ws: Path, sha: str) -> Path:
    dest = ws / "trees" / sha[:12]
    if not dest.exists():
        gitops.export_tree(ws / "history", sha, dest)
    return dest


def replay_all(ws: Path, rm, log=print) -> dict:
    case = load_case(ws)
    if not gitops.is_committed_and_clean(ws, "key.json"):
        raise RuntimeError("lock the answer key first (replay needs the fix commits)")
    results = ws / "results"
    key = read_json(ws / "key.json")
    findings = read_json(results / "findings.json")
    by_unit: dict[str, list[dict]] = {}
    for f in findings:
        by_unit.setdefault(f["unit_id"], []).append(f)

    path = ws / "replays.json"
    data = read_json(path) if path.exists() else {"fix": {}, "latest": {}}

    for b in key["bugs"]:
        for u in b["units"]:
            for f in by_unit.get(u, []):
                k = f"{b['id']}:{f['finding_id']}"
                if k in data["fix"] or not _executed(results, f["finding_id"]):
                    continue
                tree = _tree(ws, gitops.rev(ws / "history", b["commit"]))
                rec = rm.replay(results, f["finding_id"], tree, ws / "replays" / f"fix-{b['id']}" / f["finding_id"],
                                f"fix commit {b['commit'][:12]} ({b['id']})")
                data["fix"][k] = rec
                write_json(path, data)
                log(f"  {b['id']} x {f['finding_id']} vs fix: {rec['outcome']}")

    latest = _tree(ws, case.latest_sha)
    for f in findings:
        fid = f["finding_id"]
        if fid in data["latest"] or not _executed(results, fid):
            continue
        rec = rm.replay(results, fid, latest, ws / "replays" / "latest" / fid, f"latest {case.latest_sha[:12]}")
        data["latest"][fid] = rec
        write_json(path, data)
        log(f"  {fid} vs latest: {rec['outcome']}")

    write_json(path, data)
    paths = ["replays.json"] + (["replays"] if (ws / "replays").exists() else [])
    gitops.ws_commit(ws, "[rmeval] replays of saved experiments (fix commits, latest)", paths)
    return data
