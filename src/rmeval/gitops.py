"""Git helpers: clone, export a release without history, list commits, parse fix diffs.

Everything goes through the `git` CLI. Nothing here knows about RepoMedic.
"""

from __future__ import annotations

import io
import re
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path


class GitError(RuntimeError):
    pass


def git(args: list[str], cwd: Path | None = None, timeout: int = 900, binary: bool = False):
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace').strip()[-800:]}")
    return proc.stdout if binary else proc.stdout.decode("utf-8", "replace")


def clone(url: str, dest: Path) -> None:
    """Full clone (history is needed to find the later fixes)."""
    git(["clone", "--quiet", "--", url, str(dest)], timeout=1800)


def rev(repo: Path, ref: str) -> str:
    return git(["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=repo).strip()


def is_ancestor(repo: Path, a: str, b: str) -> bool:
    proc = subprocess.run(["git", "merge-base", "--is-ancestor", a, b], cwd=repo, capture_output=True)
    return proc.returncode == 0


def export_tree(repo: Path, ref: str, dest: Path) -> int:
    """Write the files of `ref` into `dest` with NO .git folder (no history, no commit messages).
    Returns the number of files written. Uses Python's safe tar extraction."""
    data = git(["archive", "--format=tar", ref], cwd=repo, binary=True)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        members = [m for m in tar.getmembers() if not m.name.startswith(".git/") and m.name != ".git"]
        tar.extractall(dest, members=members, filter="data")
        count = sum(1 for m in members if m.isfile())
    if (dest / ".git").exists():
        raise GitError("export unexpectedly contains a .git folder")
    return count


@dataclass
class Commit:
    sha: str
    subject: str
    body: str
    date: str


def commits_between(repo: Path, start: str, end: str) -> list[Commit]:
    """Non-merge commits reachable from `end` but not `start`, oldest first."""
    out = git(["log", "--no-merges", "--reverse", "--format=%H%x1f%s%x1f%b%x1f%cI%x1e", f"{start}..{end}"], cwd=repo)
    commits = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec.strip():
            continue
        sha, subject, body, date = (rec.split("\x1f") + ["", "", "", ""])[:4]
        commits.append(Commit(sha.strip(), subject.strip(), body.strip(), date.strip()))
    return commits


@dataclass
class Hunk:
    old_path: str | None  # None = file added by the commit
    new_path: str | None  # None = file deleted
    old_start: int
    old_len: int

    @property
    def old_range(self) -> tuple[int, int]:
        """Lines in the PARENT version touched by this hunk. Pure insertions (len 0) map to the
        line they were inserted after, so they still land inside the surrounding function."""
        if self.old_len == 0:
            line = max(self.old_start, 1)
            return line, line
        return self.old_start, self.old_start + self.old_len - 1


HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


def parse_diff(text: str) -> list[Hunk]:
    hunks: list[Hunk] = []
    old_path = new_path = None
    for line in text.splitlines():
        if line.startswith("--- "):
            p = line[4:].strip()
            old_path = None if p == "/dev/null" else p.removeprefix("a/")
        elif line.startswith("+++ "):
            p = line[4:].strip()
            new_path = None if p == "/dev/null" else p.removeprefix("b/")
        elif line.startswith("@@"):
            m = HUNK_RE.match(line)
            if m:
                old_len = int(m.group(2)) if m.group(2) is not None else 1
                hunks.append(Hunk(old_path, new_path, int(m.group(1)), old_len))
    return hunks


def diff_hunks(repo: Path, sha: str) -> list[Hunk]:
    text = git(["show", "--no-renames", "--format=", "--unified=0", "--no-color", sha], cwd=repo)
    return parse_diff(text)


def show_file(repo: Path, ref: str, path: str) -> str | None:
    proc = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=repo, capture_output=True)
    return proc.stdout.decode("utf-8", "replace") if proc.returncode == 0 else None


# ---- the workspace's own git history (proves the order of events)

def ws_init(ws: Path) -> None:
    if not (ws / ".git").exists():
        git(["init", "--quiet"], cwd=ws)


def ws_commit(ws: Path, message: str, paths: list[str]) -> str | None:
    git(["add", "--", *paths], cwd=ws)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ws).returncode == 0:
        return None  # nothing new
    git(["-c", "user.name=rmeval", "-c", "user.email=rmeval@localhost", "commit", "--quiet", "-m", message], cwd=ws)
    return git(["rev-parse", "HEAD"], cwd=ws).strip()


def is_committed_and_clean(ws: Path, path: str) -> bool:
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", path], cwd=ws, capture_output=True).returncode == 0
    if not tracked:
        return False
    return git(["status", "--porcelain", "--", path], cwd=ws).strip() == ""


def first_commit_adding(ws: Path, path: str) -> str | None:
    out = git(["log", "--diff-filter=A", "--format=%H", "--reverse", "--", path], cwd=ws).split()
    return out[0] if out else None


def first_parent_commits(repo: Path, start: str, end: str) -> list[str]:
    """Commits on the first-parent line from `start` (exclusive) to `end` (inclusive), oldest first.
    Used to bisect when a behavior changed: every commit on this line is a state the code was really in."""
    return git(["rev-list", "--first-parent", "--reverse", f"{start}..{end}"], cwd=repo).split()


def commit_info(repo: Path, sha: str) -> dict:
    out = git(["show", "-s", "--format=%H%x1f%s%x1f%b%x1f%cI", sha], cwd=repo)
    full, subject, body, date = (out.split("\x1f") + ["", "", "", ""])[:4]
    return {"commit": full.strip(), "subject": subject.strip(), "body": body.strip(), "date": date.strip()}
