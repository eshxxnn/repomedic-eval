"""Run RepoMedic on the old release (black box) and save the finished run into the workspace.

Honesty rules enforced here:
- one run per case: once results are saved, another run is refused (no re-rolling for a better score);
  a paused run is RESUMED, not restarted, and every attempt is logged;
- the run must happen before the answer key exists.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from . import gitops
from .blackbox import RepoMedic
from .workspace import load_case, read_json, results_dir, utcnow, write_json


class RunRefused(RuntimeError):
    pass


def _run_dirs(runs: Path) -> set[str]:
    if not runs.is_dir():
        return set()
    return {d.name for d in runs.iterdir() if d.is_dir() and (d / "run.json").exists()}


def next_run_index(ws: Path) -> int | None:
    """The first of the case's pre-declared runs that has no saved results yet (None = all done)."""
    case = load_case(ws)
    for i in range(1, case.runs + 1):
        if not (results_dir(ws, i) / "run.json").exists():
            return i
    return None


def run_case(ws: Path, rm: RepoMedic, model: str = "sonnet", resume: str | None = None,
             verify: bool = True, fake: bool = False, run_index: int | None = None) -> dict:
    case = load_case(ws)
    nxt = next_run_index(ws)
    if nxt is None:
        raise RunRefused(f"this case already has all {case.runs} declared run(s) saved; one set of runs per case "
                         "(start a new case to run again)")
    i = run_index or nxt
    if i != nxt:
        raise RunRefused(f"runs are done in order; the next one is run {nxt}")
    if (ws / "key.json").exists():
        raise RunRefused("key.json already exists; the run must happen BEFORE the answer key is written")
    target, runs = ws / "target", ws / "runs"
    if not target.is_dir():
        raise RunRefused("target/ is missing; run `rmeval init` first")

    log_path = ws / "run_log.json"
    log = read_json(log_path) if log_path.exists() else {"case": case.name, "attempts": []}
    if not resume:
        done_ids = {a["run_id"] for a in log["attempts"] if a.get("status") == "completed"}
        unfinished = [a for a in log["attempts"] if a.get("status") not in ("completed", None) and a["run_id"] not in done_ids]
        if unfinished and not fake:
            last = unfinished[-1]["run_id"]
            raise RunRefused(f"run {last} did not finish ({unfinished[-1]['status']}); resume it with --resume {last}")

    before = _run_dirs(runs)
    if resume:
        args = ["scan", "--resume", resume, "--runs-dir", str(runs), "--no-cache"]
    else:
        # --no-cache: every eval run is independent; never reuse answers from an earlier run of this case
        args = ["scan", str(target), "--runs-dir", str(runs), "--model", model, "--no-cache"]
        args += ["--fake"] if fake else (["--verify"] if verify else [])
    started = utcnow()
    rc = rm.run(args)

    if resume:
        run_id = resume
    else:
        new = sorted(_run_dirs(runs) - before)
        if not new:
            raise RunRefused(f"RepoMedic exited with code {rc} and created no run")
        run_id = new[-1]
    manifest = read_json(runs / run_id / "run.json")
    status = manifest.get("status")

    log["attempts"].append({
        "run_index": i, "run_id": run_id, "resumed": bool(resume), "started_at": started, "finished_at": utcnow(),
        "exit_code": rc, "status": status, "status_detail": manifest.get("status_detail"),
        "model": manifest.get("model", model), "verify": verify and not fake, "fake": fake,
        "repomedic": rm.version(),
    })
    write_json(log_path, log)

    if status != "completed":
        gitops.ws_commit(ws, f"[rmeval] run {run_id} paused ({status})", ["run_log.json"])
        return {"run_id": run_id, "status": status, "detail": manifest.get("status_detail"), "saved": False, "run_index": i}

    dest = results_dir(ws, i)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(runs / run_id, dest, dirs_exist_ok=False)
    if i == 1:
        log["final_run_id"] = run_id
    log.setdefault("final_run_ids", {})[str(i)] = run_id
    write_json(log_path, log)
    rel = dest.relative_to(ws).as_posix()
    gitops.ws_commit(ws, f"[rmeval] results of run {i} ({run_id}) saved (before any answer key exists)", ["run_log.json", rel])
    return {"run_id": run_id, "status": status, "saved": True, "run_index": i, "counts": {
        k: manifest.get(k) for k in ("completed_units", "failed_units", "findings_total", "findings_by_status")}}


def run_commit(ws: Path, run: int = 1) -> str | None:
    """The RepoMedic commit that produced a saved run (replays must use the same code that wrote the experiment)."""
    log = read_json(ws / "run_log.json") if (ws / "run_log.json").exists() else {}
    done = [a for a in log.get("attempts", []) if a.get("status") == "completed" and a.get("run_index", 1) == run]
    return ((done[-1].get("repomedic") or {}).get("commit")) if done else None


def import_run(ws: Path, run_path: Path, commit: str | None, note: str = "") -> dict:
    """Bring in a RepoMedic run made outside rmeval (e.g. by the developer) as this case's next declared run.

    Refused unless the run is completed and scanned exactly this case's release (same snapshot hash as RepoMedic's
    inventory of target/ at init), and unless the key doesn't exist yet. The RepoMedic commit is recorded as given and
    marked as reported (rmeval didn't run it, so it can't vouch for uncommitted changes)."""
    case = load_case(ws)
    nxt = next_run_index(ws)
    if nxt is None:
        raise RunRefused(f"this case already has all {case.runs} declared run(s)")
    if (ws / "key.json").exists():
        raise RunRefused("key.json already exists; runs must come BEFORE the answer key is written")
    manifest = read_json(run_path / "run.json")
    if manifest.get("status") != "completed":
        raise RunRefused(f"run {manifest.get('run_id')} is {manifest.get('status')}, not completed")
    if manifest.get("provider_kind") == "fake":
        raise RunRefused("that run used the fake provider")
    expected = read_json(ws / "inventory.json").get("snapshot_hash")
    if not expected or manifest.get("snapshot_hash") != expected:
        raise RunRefused(f"that run scanned different code (snapshot {str(manifest.get('snapshot_hash'))[:12]}, "
                         f"this case's release is {str(expected)[:12]})")
    dest = results_dir(ws, nxt)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(run_path, dest, dirs_exist_ok=False)
    log_path = ws / "run_log.json"
    log = read_json(log_path) if log_path.exists() else {"case": case.name, "attempts": []}
    run_id = manifest["run_id"]
    log["attempts"].append({
        "run_index": nxt, "run_id": run_id, "imported": True, "imported_from": str(run_path), "imported_at": utcnow(),
        "started_at": manifest.get("started_at"), "finished_at": manifest.get("finished_at"), "status": "completed",
        "model": manifest.get("model"), "verify": manifest.get("verify_enabled"), "fake": False,
        "repomedic": {"commit": commit, "dirty": None, "pinned": False, "reported_not_verified": True}, "note": note,
    })
    if nxt == 1:
        log["final_run_id"] = run_id
    log.setdefault("final_run_ids", {})[str(nxt)] = run_id
    write_json(log_path, log)
    rel = dest.relative_to(ws).as_posix()
    gitops.ws_commit(ws, f"[rmeval] imported run {nxt} ({run_id}) made outside rmeval; snapshot verified", ["run_log.json", rel])
    return {"run_index": nxt, "run_id": run_id, "findings": manifest.get("findings_total")}
