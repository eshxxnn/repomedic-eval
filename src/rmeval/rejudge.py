"""Changing the EVALUATOR is fair at any time, but it must be visible. Old decisions are archived and committed
before anything is re-decided.

- `archive_triage`: re-judge with the same key (keeps the key, replays and RepoMedic's results).
- `upgrade_to_v2`: re-score an older case under eval v2. The v1 key, matches, triage, replays and scores are
  archived; the key is rebuilt by v2's blind key judges (they never see results) on rmeval's own inventory.
  RepoMedic's run and the v1 baseline findings are kept unchanged.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from . import gitops
from .workspace import load_case, own_units, rules_text, save_case, utcnow

TRIAGE_FILES = ["triage.json", "decoys.json", "spotcheck.json", "score.json", "score.md", "baseline/triage.json",
                "baseline/matches.json", "calibration.json", "review.json", "decisions.json", "baseline/decisions.json",
                "baseline-matched/decisions.json", "baseline-agent/decisions.json", "matches.json"]
V1_FILES = TRIAGE_FILES + ["key.json", "key.draft.json", "key.template.json", "replays.json", "replays",
                           "judgments/key_progress.json", "key_review.json", "memory_probe.json"]


def _archive(ws: Path, files: list[str], reason: str) -> Path:
    stamp = utcnow().replace(":", "").replace("-", "")
    dest = ws / "judgments" / "archive" / stamp
    moved = []
    for rel in files:
        src = ws / rel
        if src.exists():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(target))
            moved.append(rel)
    (dest / "REASON.txt").parent.mkdir(parents=True, exist_ok=True)
    (dest / "REASON.txt").write_text(f"{reason}\nArchived: {', '.join(moved) or 'nothing'}\n", encoding="utf-8")
    tracked = set(gitops.git(["ls-files", "--", *moved], cwd=ws).split()) if moved else set()
    if tracked:
        gitops.git(["rm", "-r", "--cached", "--quiet", "--", *sorted(tracked)], cwd=ws)
    gitops.ws_commit(ws, f"[rmeval] archived before re-judging: {reason}", ["judgments"])
    return dest


def archive_triage(ws: Path, reason: str) -> Path:
    return _archive(ws, TRIAGE_FILES, reason)


def upgrade_to_v2(ws: Path, reason: str = "upgrade to eval v2") -> Path:
    from .version import EVAL_VERSION

    case = load_case(ws)
    if case.eval_version == EVAL_VERSION:
        raise RuntimeError(f"this case is already on eval {EVAL_VERSION}")
    old_judgments = [f"judgments/{d.name}" for d in (ws / "judgments").iterdir() if d.name != "archive"]         if (ws / "judgments").is_dir() else []
    dest = _archive(ws, V1_FILES + ["rules.md"] + old_judgments, reason)
    case.notes.append(f"{utcnow()}: upgraded from eval {case.eval_version} to {EVAL_VERSION}; v1 key and decisions "
                      f"archived in {dest.relative_to(ws).as_posix()}; key rebuilt blind after the run.")
    case.eval_version = EVAL_VERSION
    save_case(ws, case)
    (ws / "rules.md").write_text(rules_text(case), encoding="utf-8")
    own_units(ws)
    gitops.ws_commit(ws, f"[rmeval] upgraded to eval {EVAL_VERSION} (rules v2, own inventory)",
                     ["case.json", "rules.md", "units.json"])
    return dest


def clean(ws: Path) -> list[str]:
    """Delete the large, re-creatable folders (history clone, exported trees, RepoMedic's working runs). target/ is
    kept: the triage judges read it."""
    removed = []
    for d in ("history", "trees", "runs"):
        if (ws / d).exists():
            shutil.rmtree(ws / d, ignore_errors=True)
            removed.append(d)
    return removed
