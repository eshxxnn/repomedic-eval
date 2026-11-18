"""Audit RepoMedic's own "Proven" claims, mechanically.

A Proven label is RepoMedic's word. rmeval checks it three ways, using RepoMedic's saved experiment unchanged:
1. repeat: re-run the experiment several times on the scanned release; it must show the bug every time
   (otherwise the proof is flaky);
2. sentinel: re-run it with the target function's body replaced by `raise RuntimeError(...)` (Python only for
   now); it must then stop showing the bug, otherwise the experiment wasn't testing that function;
3. static: the experiment must not mock, patch or reassign the code under test.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
from pathlib import Path

SENTINEL = 'raise RuntimeError("rmeval-sentinel: function body removed")'
PATCH_RE = re.compile(r"\bmock\b|unittest\.mock|MagicMock|\bpatch\s*\(|patch\.object|monkeypatch|\bsetattr\s*\(", re.I)
INFRA = {"environment_failed", "sandbox_unavailable", "timeout", "replay_failed"}


def static_issues(spec_text: str, qualified_name: str) -> list[str]:
    issues = []
    if PATCH_RE.search(spec_text):
        issues.append("the experiment mocks or patches code")
    short = qualified_name.rsplit(".", 1)[-1]
    if short and not short.startswith("<") and re.search(rf"[\w.]*\b{re.escape(short)}\s*=(?!=)", spec_text):
        issues.append(f"the experiment reassigns `{short}`")
    return issues


def sentinel_tree(target: Path, source_path: str, def_line: int, dest: Path) -> tuple[Path | None, str]:
    """Copy of `target` with the Python function defined at `def_line` gutted. (None, why) if not possible."""
    if not source_path.endswith(".py"):
        return None, "function-removal check only implemented for Python"
    src = target / source_path
    try:
        text = src.read_text(encoding="utf-8")
        tree = ast.parse(text)
    except (OSError, SyntaxError, ValueError) as e:
        return None, f"cannot parse {source_path}: {e}"
    node = next((n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and (n.lineno == def_line or min([d.lineno for d in n.decorator_list] + [n.lineno]) == def_line)), None)
    if node is None or not node.body:
        return None, "function not found at its recorded line"
    first = node.body[0].lineno
    if first == node.lineno:
        return None, "one-line function"
    lines = text.splitlines(keepends=True)
    body_line = lines[first - 1]
    indent = body_line[: len(body_line) - len(body_line.lstrip())]
    new = lines[: first - 1] + [f"{indent}{SENTINEL}\n"] + lines[(node.end_lineno or first):]
    candidate = "".join(new)
    try:
        ast.parse(candidate)
    except SyntaxError as e:
        return None, f"could not rewrite safely: {e}"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(target, dest)
    (dest / source_path).write_text(candidate, encoding="utf-8")
    return dest, ""


def verdict_of(repeats: list[str], sentinel: str | None, sentinel_why: str, issues: list[str]) -> dict:
    """passed / failed / not_audited, with the reason. Infrastructure failures are 'not_audited', never 'failed'."""
    if any(o in INFRA for o in repeats) or not repeats:
        return {"result": "not_audited", "why": f"sandbox problem during repeats: {repeats}"}
    reasons = []
    if any(o != "still_buggy" for o in repeats):
        reasons.append(f"flaky: repeats gave {repeats}")
    if sentinel in ("still_buggy", "fixed"):
        reasons.append(f"not testing the function: with its body removed the experiment still says {sentinel}")
    reasons += issues
    if reasons:
        return {"result": "failed", "why": "; ".join(reasons)}
    if sentinel is None or sentinel in INFRA:
        return {"result": "passed", "why": "repeats consistent; function-removal check not done ("
                + (sentinel_why or sentinel or "n/a") + ")", "sentinel_checked": False}
    return {"result": "passed", "why": "repeats consistent; stops showing the bug when the function is removed",
            "sentinel_checked": True}


def spec_text(vdir: Path) -> str:
    texts = []
    for p in sorted(vdir.glob("probe_spec*.json")):
        try:
            texts.append(json.dumps(json.loads(p.read_text(encoding="utf-8"))))
        except ValueError:
            continue
    return "\n".join(texts[-1:])
