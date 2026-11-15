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


def load_case(ws: Path) -> Case:
    p = ws / "case.json"
    if not p.is_file():
        raise FileNotFoundError(f"{ws} is not an rmeval workspace (no case.json); run `rmeval init` first")
    return Case(**json.loads(p.read_text(encoding="utf-8")))


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


RULES_TEMPLATE = """# Evaluation rules: {name}

Written **before** RepoMedic runs and committed, so they can't be bent to fit the results.

- Repository: {repo}
- Scanned release ("before"): `{before_ref}` ({before_sha})
- Known bugs come from: non-merge commits after `{before_ref}` up to and including `{until_ref}` ({until_sha})

## What counts as a known bug
A commit in that range whose message, linked issue or changelog says it **fixes a bug**, AND whose fix
changes logic **inside a function that already existed** in the scanned release.

Excluded (listed in `key.json` with the reason, never silently dropped):
docs and comments, typos in strings, new features, refactors, performance-only changes,
config/build/CI/packaging files, dependency bumps, test-only or flaky-test fixes, and fixes whose
bug needs several files together to be understood.

## Who writes the key, and when
- The answer key (`key.json`) is written **after** the RepoMedic run, by someone who has **not seen
  the results**, from `history/` only.
- It is locked with `rmeval lock-key` (a commit) **before** anyone compares it with the results.
- Nobody changes RepoMedic between the run and the scoring.

## What counts as a match
A RepoMedic finding **in the same function** as a known bug that describes **the same wrong
behavior**. A nearby line, or a different problem in the same function, is not a match. Matches are
judged in `matches.json`, one decision per pair, with a short note.

## Scoreboard
- Known bugs found, out of N; how many of those were **Proven** (and Proven* separately).
- Known bugs missed, each with the reason (not inventoried / not inspected / no finding / a
  different finding in that function).
- Every other finding, triaged against the repository's **latest** version (`{latest_sha}`):
  `still_present` (real, unfixed), `fixed_later` (real, fixed after the scanned release),
  `not_a_bug` (false alarm) or `unsure`.
- Precision: real findings / judged findings, overall and for Proven findings only. False alarms
  among Proven findings are the strictest number and are reported on their own.
"""


def create(ws: Path, repo: str, before_ref: str, until_ref: str, name: str | None, indexer) -> tuple[Case, dict]:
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

    case = Case(name or Path(repo.rstrip("/")).name.removesuffix(".git"), repo, before_ref, until_ref,
                before_sha, until_sha, latest_sha, utcnow(), notes)
    write_json(ws / "case.json", asdict(case))
    (ws / ".gitignore").write_text("\n".join(IGNORED) + "\n", encoding="utf-8")
    (ws / "rules.md").write_text(RULES_TEMPLATE.format(**asdict(case)), encoding="utf-8")

    inventory = indexer(target)
    write_json(ws / "inventory.json", inventory)

    gitops.ws_init(ws)
    gitops.ws_commit(ws, f"[rmeval] init: {case.name} @ {before_ref} (rules written before the run)",
                     [".gitignore", "case.json", "rules.md", "inventory.json"])
    return case, {"files": files, "functions": len(inventory.get("units", []))}


def _all_decided(ws: Path) -> bool:
    m, t = ws / "matches.json", ws / "triage.json"
    if not (m.exists() and t.exists()):
        return False
    return all(p.get("same_bug") in (True, False) for p in read_json(m)["pairs"]) and \
        all(i.get("verdict") for i in read_json(t)["items"])


def _spot_done(ws: Path) -> bool:
    p = ws / "spotcheck.json"
    return p.exists() and all(i.get("person_agrees") in (True, False) for i in read_json(p)["items"])


def step_status(ws: Path) -> list[tuple[str, bool, str]]:
    """What has been done so far, in order."""
    def committed(p: str) -> bool:
        return (ws / ".git").exists() and gitops.is_committed_and_clean(ws, p)

    steps = [
        ("init: case, rules, inventory", committed("case.json") and committed("rules.md"), "rmeval init"),
        ("run: RepoMedic results saved", committed("results/run.json"), "rmeval run"),
        ("key: draft made", (ws / "key.draft.json").exists(), "rmeval draft-key"),
        ("key: written and locked", committed("key.json"), "rmeval build-key (or write key.json), then rmeval lock-key"),
        ("replay (optional, needs Docker)", (ws / "replays.json").exists(), "rmeval replay"),
        ("matches + triage decided", _all_decided(ws), "rmeval judge (or fill matches.json / triage.json)"),
        ("scored", committed("score.md"), "rmeval score"),
        ("spot-check by a person", _spot_done(ws), "rmeval spot-check, fill person_agrees, rmeval score"),
    ]
    return steps
