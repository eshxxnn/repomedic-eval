"""A suite: many cases scored the same way, so progress shows up as more than noise.

suite.toml (fixed before running; changing it means a new suite):

    [suite]
    name = "core"
    root = "C:/Users/me/evals"     # where case workspaces live (outside any repo)
    runs = 2                       # RepoMedic runs per case, declared up front; every run counts

    [[case]]
    name = "signalrcore-1.0.2"
    repo = "https://github.com/mandrewcito/signalrcore"
    before = "1.0.2"
    until = "1.1.0"
    split = "dev"                  # dev: misses may be inspected; holdout: summary only, never used for tuning

    [[case]]
    name = "mylib-synthetic"
    kind = "synthetic"
    repo = "https://github.com/owner/mylib"
    ref = "v2.0.0"
    mutants = 15
    seed = 1234
    split = "holdout"
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from .workspace import load_case, save_case


def load(path: Path) -> dict:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    s = data.get("suite") or {}
    if not s.get("root"):
        raise ValueError("suite.toml needs [suite] root = <folder for case workspaces>")
    cases = data.get("case") or []
    names = [c.get("name") for c in cases]
    if not cases or None in names or len(set(names)) != len(names):
        raise ValueError("every [[case]] needs a unique name")
    for c in cases:
        if c.get("split", "dev") not in ("dev", "holdout"):
            raise ValueError(f"{c['name']}: split must be dev or holdout")
        if c.get("kind", "history") == "history" and not all(c.get(k) for k in ("repo", "before", "until")):
            raise ValueError(f"{c['name']}: history cases need repo, before, until")
        if c.get("kind") == "synthetic" and not all(c.get(k) for k in ("repo", "ref")):
            raise ValueError(f"{c['name']}: synthetic cases need repo and ref")
    return {"name": s.get("name", Path(path).stem), "root": Path(s["root"]), "runs": int(s.get("runs", 1)), "cases": cases}


def workspace(suite: dict, case: dict) -> Path:
    return suite["root"] / case["name"]


def init_all(suite: dict, indexer, log=print) -> list[str]:
    from .synthetic import create_synthetic
    from .workspace import create

    made = []
    for c in suite["cases"]:
        ws = workspace(suite, c)
        if (ws / "case.json").exists():
            continue
        log(f"[suite] init {c['name']}")
        if c.get("kind") == "synthetic":
            create_synthetic(ws, c["repo"], c["ref"], int(c.get("mutants", 15)), c.get("seed"), c["name"], indexer,
                             runs=suite["runs"], split=c.get("split", "dev"))
        else:
            create(ws, c["repo"], c["before"], c["until"], c["name"], indexer, runs=suite["runs"], split=c.get("split", "dev"))
        made.append(c["name"])
    return made


def status(suite: dict) -> list[dict]:
    from .workspace import step_status

    out = []
    for c in suite["cases"]:
        ws = workspace(suite, c)
        if not (ws / "case.json").exists():
            out.append({"case": c["name"], "split": c.get("split", "dev"), "next": "rmeval suite init"})
            continue
        steps = step_status(ws)
        nxt = next(((name, how) for name, ok, how in steps if not ok), None)
        out.append({"case": c["name"], "split": load_case(ws).split, "next": f"{nxt[0]} ({nxt[1]})" if nxt else "done"})
    return out


def reveal(ws: Path, reason: str) -> None:
    """Turn a holdout case into a dev case FOR GOOD (e.g. before inspecting its misses)."""
    from . import gitops
    from .workspace import utcnow

    case = load_case(ws)
    if case.split != "holdout":
        raise ValueError("this case is not a holdout case")
    case.split = "dev"
    case.notes.append(f"{utcnow()}: revealed (holdout -> dev, permanent): {reason}")
    save_case(ws, case)
    gitops.ws_commit(ws, f"[rmeval] holdout case revealed; it is a dev case from now on: {reason}", ["case.json"])
