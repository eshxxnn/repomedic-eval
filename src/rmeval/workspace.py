"""An evaluation workspace: one case = one repo + one old release + the fixes released after it.

Layout (the workspace is its own git repo; its commit history proves the order of events)::

    case.json          which repo, which release, which fix releases (resolved to commit SHAs)
    rules.md           what counts as a known bug and as a match; written BEFORE the run
    inventory.json     RepoMedic's inventory of the old release (the scope; no AI calls)
    target/            the old release, files only, NO .git        (git-ignored)
    history/           full clone, for the answer key ONLY          (git-ignored)
    runs/              RepoMedic's working output                   (git-ignored)
    results/           the finished run, copied in                  (committed)
    run_log.json       run id, RepoMedic commit, model, dates       (committed)
    key.draft.json     machine-made list of later commits + touched functions (key-builder's aid)
    key.json           the answer key, written AFTER the run, then locked by a commit
    matches.json       per known bug: which findings are the same bug (judged)
    triage.json        every other finding: real bug or false alarm (judged)
    score.json/.md     the scoreboard
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import gitops

IGNORED = ["target/", "history/", "runs/", "trees/"]  # trees/: exported fix/latest versions for replay


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Case:
    name: str
    repo: str
    before_ref: str
    until_ref: str
    before_sha: str
    until_sha: str
    latest_sha: str  # repo HEAD when the workspace was created; used to triage "other" findings
    created_at: str
    notes: list[str] = field(default_factory=list)
    eval_version: str = "1"
    runs: int = 1  # RepoMedic runs per case, fixed at init (every run counts)
    split: str = "dev"  # dev: misses may be inspected; holdout: summary only, never used for tuning
    kind: str = "history"  # history: known bugs = later fixes; synthetic: injected mutations


def load_case(ws: Path) -> Case:
    p = ws / "case.json"
    if not p.is_file():
        raise FileNotFoundError(f"{ws} is not an rmeval workspace (no case.json); run `rmeval init` first")
    return Case(**json.loads(p.read_text(encoding="utf-8")))


def save_case(ws: Path, case: Case) -> None:
    write_json(ws / "case.json", asdict(case))


# ---- runs and variants
# RepoMedic run i keeps its results in results/ (i = 1) or run<i>/results/, and its decisions next to them.
# Baselines live in baseline/ (plain prompt per file), baseline-matched/ and baseline-agent/.

BASELINES = ("baseline", "baseline-matched", "baseline-agent")


def run_dir(ws: Path, i: int) -> Path:
    return ws if i == 1 else ws / f"run{i}"


def results_dir(ws: Path, i: int) -> Path:
    return run_dir(ws, i) / "results"


def variant_names(ws: Path) -> list[str]:
    case = load_case(ws)
    names = [f"repomedic#{i}" for i in range(1, case.runs + 1) if (results_dir(ws, i) / "run.json").exists()]
    names += [b for b in BASELINES if (ws / b / "findings.json").exists()]
    return names


def variant_dir(ws: Path, variant: str) -> Path:
    if variant.startswith("repomedic"):
        return run_dir(ws, run_index(variant))
    return ws / variant


def run_index(variant: str) -> int:
    return int(variant.split("#", 1)[1]) if "#" in variant else 1


def own_units(ws: Path) -> dict:
    """rmeval's independent inventory of the scanned release (units.json), built on first use."""
    p = ws / "units.json"
    if not p.exists():
        from .inventory import build

        write_json(p, build(ws / "target"))
    return read_json(p)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))




def create(ws: Path, repo: str, before_ref: str, until_ref: str, name: str | None, indexer, runs: int = 1,
           split: str = "dev") -> tuple[Case, dict]:
    """Clone, resolve releases, export the old release without history, inventory it, write the
    rules, and commit. `indexer(folder) -> snapshot dict` is RepoMedic's inventory (black box)."""
    ws.mkdir(parents=True, exist_ok=True)
    if (ws / "case.json").exists():
        raise FileExistsError(f"{ws} already has a case.json")
    hist, target = ws / "history", ws / "target"
    if hist.exists() or target.exists():
        raise FileExistsError(f"{ws} already has history/ or target/; use an empty folder")

    gitops.clone(repo, hist)
    before_sha = gitops.rev(hist, before_ref)
    until_sha = gitops.rev(hist, until_ref)
    latest_sha = gitops.rev(hist, "HEAD")
    notes = []
    if not gitops.is_ancestor(hist, before_sha, until_sha):
        notes.append(f"`{before_ref}` is not an ancestor of `{until_ref}`: fixes may sit on a separate branch; "
                     "the commit range is still before..until, but check it makes sense.")
    files = gitops.export_tree(hist, before_sha, target)

    from .version import EVAL_VERSION

    if split not in ("dev", "holdout"):
        raise ValueError("split must be dev or holdout")
    case = Case(name or Path(repo.rstrip("/")).name.removesuffix(".git"), repo, before_ref, until_ref,
                before_sha, until_sha, latest_sha, utcnow(), notes, EVAL_VERSION, max(1, runs), split, "history")
    save_case(ws, case)
    (ws / ".gitignore").write_text("\n".join(IGNORED) + "\n", encoding="utf-8")
    (ws / "rules.md").write_text(rules_text(case), encoding="utf-8")

    inventory = indexer(target)  # RepoMedic's own view, kept only to explain its coverage
    write_json(ws / "inventory.json", inventory)
    units = own_units(ws)  # the scale RepoMedic is scored on

    gitops.ws_init(ws)
    gitops.ws_commit(ws, f"[rmeval] init: {case.name} @ {before_ref} (rules written before the run)",
                     [".gitignore", "case.json", "rules.md", "inventory.json", "units.json"])
    return case, {"files": files, "functions": len(units["units"]), "repomedic_units": len(inventory.get("units", []))}


def rules_text(case: Case) -> str:
    from .version import RULES_V2

    return RULES_V2.format(**asdict(case))


def step_status(ws: Path) -> list[tuple[str, bool, str]]:
    """What has been done so far, in order (eval v2)."""
    def committed(p: str) -> bool:
        return (ws / ".git").exists() and gitops.is_committed_and_clean(ws, p)

    case = load_case(ws)
    runs_done = all((results_dir(ws, i) / "run.json").exists() for i in range(1, case.runs + 1))
    key = read_json(ws / "key.json") if (ws / "key.json").exists() else {}
    names = variant_names(ws) if runs_done else []

    def assessed(n: str) -> bool:
        p = variant_dir(ws, n) / "decisions.json"
        return p.exists() and "dedup" in read_json(p)

    review = read_json(ws / "review.json") if (ws / "review.json").exists() else None
    steps = [
        ("init: case, rules, inventory", committed("case.json") and committed("rules.md"), "rmeval init"),
        (f"runs: {case.runs} RepoMedic run(s) saved", runs_done, "rmeval run (or rmeval auto)"),
        ("key: written", bool(key), "rmeval draft-key, rmeval build-key"),
        ("key: reviewed by a person", bool(key.get("reviewed_by_person")) or key.get("reviewed_by_person") is False,
         "rmeval review-key"),
        ("key: locked", bool(key.get("locked_at")) and committed("key.json"), "rmeval lock-key"),
        ("assessed: every variant judged", bool(names) and all(assessed(n) for n in names), "rmeval judge"),
        ("calibrated", (ws / "calibration.json").exists(), "rmeval judge"),
        ("scored", committed("score.md"), "rmeval score"),
        ("person's blind review", bool(review) and all(i.get("done") for i in review["items"]), "rmeval review, then rmeval score"),
    ]
    return steps
