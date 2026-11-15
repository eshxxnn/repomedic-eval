"""Re-judge a case's triage with a newer judge, keeping the old decisions on record.

Changing the EVALUATOR (not RepoMedic) is fair at any time, but it must be visible: the previous triage, decoys,
spot-check and scoreboard are archived and committed before anything is re-decided. Matches decided by replay
and the locked key are untouched.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from . import gitops
from .workspace import utcnow

ARCHIVED = ["triage.json", "decoys.json", "spotcheck.json", "score.json", "score.md", "baseline/triage.json"]


def archive_triage(ws: Path, reason: str) -> Path:
    stamp = utcnow().replace(":", "").replace("-", "")
    dest = ws / "judgments" / "archive" / stamp
    moved = []
    for rel in ARCHIVED:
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
        gitops.git(["rm", "--cached", "--quiet", "--", *sorted(tracked)], cwd=ws)  # stage the moves' deletions
    gitops.ws_commit(ws, f"[rmeval] archived previous triage before re-judging: {reason}", ["judgments"])
    return dest
