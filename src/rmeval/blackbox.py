"""RepoMedic as a black box: we only call its command line and read the files it writes.

Nothing in rmeval imports RepoMedic. That keeps the evaluation honest: it measures what a user of
the tool would get, and it can't be tuned to RepoMedic's internals.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PROJECT = Path(__file__).resolve().parents[3] / "repomedic"  # sibling checkout: repos/repomedic


class BlackBoxError(RuntimeError):
    pass


def cache_root() -> Path:
    return Path(os.environ.get("RMEVAL_CACHE") or (Path.home() / ".cache" / "rmeval"))


@dataclass
class RepoMedic:
    cmd: list[str]  # how to invoke the `repomedic` CLI
    project: Path | None  # its checkout, if known (to record the exact commit that was evaluated)
    pinned: str | None = None  # the commit actually run (a clean export), when pinned

    @classmethod
    def locate(cls, project: Path | None = None, commit: str | None = None, pinned: bool = True) -> "RepoMedic":
        """RMEVAL_REPOMEDIC_CMD (a full command) wins. Otherwise RepoMedic is run from a CLEAN EXPORT of one commit
        (default: the checkout's HEAD), never from its working folder, so edits in progress can't break or silently
        change an evaluation. `pinned=False` runs the working folder as-is (recorded as dirty if it is)."""
        override = os.environ.get("RMEVAL_REPOMEDIC_CMD")
        if override:
            return cls(shlex.split(override, posix=os.name != "nt"), project)
        project = Path(project or os.environ.get("RMEVAL_REPOMEDIC") or DEFAULT_PROJECT)
        if not (project / "pyproject.toml").is_file():
            raise BlackBoxError(f"RepoMedic checkout not found at {project}; pass --repomedic or set RMEVAL_REPOMEDIC")
        uv = os.environ.get("RMEVAL_UV") or shutil.which("uv")
        if not uv:
            raise BlackBoxError("uv not found; set RMEVAL_UV to its full path")
        run_from, sha = project, None
        if pinned and (project / ".git").exists():
            from . import gitops

            try:
                sha = gitops.rev(project, commit or "HEAD")
            except gitops.GitError as e:
                raise BlackBoxError(f"RepoMedic commit {commit or 'HEAD'} not found: {e}") from e
            run_from = cache_root() / f"repomedic-{sha[:12]}"
            if not (run_from / "pyproject.toml").is_file():
                tmp = run_from.with_name(run_from.name + ".partial")
                shutil.rmtree(tmp, ignore_errors=True)
                gitops.export_tree(project, sha, tmp)
                shutil.rmtree(run_from, ignore_errors=True)
                tmp.rename(run_from)
        return cls([uv, "run", "--quiet", "--project", str(run_from), "repomedic"], project, sha)

    @staticmethod
    def _env() -> dict[str, str]:
        env = dict(os.environ)
        env.pop("VIRTUAL_ENV", None)  # let uv use RepoMedic's own environment, not ours
        return env

    def run(self, args: list[str], cwd: Path | None = None) -> int:
        """Run with output streamed to the terminal (scans are long)."""
        return subprocess.call([*self.cmd, *args], cwd=cwd, env=self._env())

    def index(self, folder: Path) -> dict:
        """Inventory only (no AI calls). Returns RepoMedic's snapshot JSON, or an empty one if the
        folder has no eligible code."""
        with tempfile.TemporaryDirectory(prefix="rmeval-idx-") as d:
            out = Path(d) / "snapshot.json"
            proc = subprocess.run([*self.cmd, "index", str(folder), "--out", str(out)],
                                  capture_output=True, text=True, env=self._env(), timeout=900)
            if proc.returncode != 0 or not out.is_file():
                msg = (proc.stderr or proc.stdout).strip()[-500:]
                if "no eligible" in msg.lower() or "no code" in msg.lower():
                    return {"units": [], "selected_unit_ids": []}
                raise BlackBoxError(f"repomedic index failed: {msg}")
            return json.loads(out.read_text(encoding="utf-8"))

    def replay(self, run_dir: Path, finding_id: str, against: Path, out: Path, label: str) -> dict:
        """Re-run one finding's saved experiment against another tree (RepoMedic `replay`; no AI calls)."""
        proc = subprocess.run([*self.cmd, "replay", str(run_dir), "--against", str(against), "--finding", finding_id,
                               "--out", str(out), "--label", label, "--json"],
                              capture_output=True, text=True, env=self._env(), timeout=1800)
        try:
            records = json.loads(proc.stdout)
            return records[0]
        except (ValueError, IndexError):
            return {"finding_id": finding_id, "outcome": "replay_failed",
                    "detail": (proc.stderr or proc.stdout).strip()[-400:]}

    def version(self) -> dict:
        """The exact RepoMedic code under test (commit + whether it had uncommitted changes)."""
        if self.pinned:
            return {"commit": self.pinned, "dirty": False, "pinned": True}
        if not self.project or not (self.project / ".git").exists():
            return {"commit": None, "dirty": None}
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.project, capture_output=True, text=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=self.project, capture_output=True, text=True).stdout.strip())
        return {"commit": sha or None, "dirty": dirty}


def units_by_name(snapshot: dict) -> dict[tuple[str, str], dict]:
    return {(u["source_path"], u["qualified_name"]): u for u in snapshot.get("units", [])}
