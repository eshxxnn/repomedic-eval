"""Draft the answer key: every commit after the old release, with the functions it touched.

This is an AID for the key-builder, not the key. It never decides what is a bug: it lists all
commits, flags the ones whose message looks like a fix, and maps each changed line to the function
it was in, using rmeval's OWN inventory (never RepoMedic's), so RepoMedic can't shrink the scale it's scored on.

Line numbers in a fix are relative to the commit's PARENT, which can differ from the old release
(earlier commits may have shifted lines). So each commit's parent version of the changed files is
inventoried separately, and functions are then matched to the old release by file + name.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import gitops
from .inventory import TEST_PATH_RE, file_units, innermost
from .workspace import load_case, own_units, utcnow, write_json

FIX_RE = re.compile(r"\b(fix(e[sd])?|bug(fix)?|crash(es|ing)?|error|exception|incorrect(ly)?|wrong|broken|"
                    r"regression|resolve[sd]?|closes?|fault|mistake|off[- ]by[- ]one)\b|#\d+", re.I)


def all_runs_saved(ws: Path) -> bool:
    from .runner import next_run_index

    return gitops.is_committed_and_clean(ws, "results/run.json") and next_run_index(ws) is None


def draft_key(ws: Path, indexer=None) -> dict:
    """`indexer` is ignored (kept for older callers): functions come from rmeval's own inventory."""
    case = load_case(ws)
    if not all_runs_saved(ws):
        raise RuntimeError("not all RepoMedic runs are saved yet; the answer key (and its draft) must come AFTER the run")
    hist = ws / "history"
    before_by_name = {(u["source_path"], u["qualified_name"]): u for u in own_units(ws)["units"]}

    commits_out = []
    for c in gitops.commits_between(hist, case.before_sha, case.until_sha):
        hunks = gitops.diff_hunks(hist, c.sha)
        old_paths = sorted({h.old_path for h in hunks if h.old_path})
        parent_units: list[dict] = []
        for p in old_paths:
            text = gitops.show_file(hist, f"{c.sha}^", p)
            if text is not None:
                parent_units += file_units(p, text)

        touched: dict[str, dict] = {}
        unmapped = []
        for h in hunks:
            path = h.old_path or h.new_path or "?"
            if h.old_path is None:
                unmapped.append({"file": path, "reason": "file added by this commit"})
                continue
            lo, hi = h.old_range
            hit = None
            for line in range(lo, hi + 1):
                hit = innermost(parent_units, h.old_path, line)
                if hit:
                    break
            if not hit:
                unmapped.append({"file": path, "lines": [lo, hi], "reason": "outside any inspectable function "
                                 "(module-level code, test, docs, config or non-code file)"})
                continue
            in_before = before_by_name.get((hit["source_path"], hit["qualified_name"]))
            key = hit["unit_id"]
            entry = touched.setdefault(key, {
                "function": hit["qualified_name"], "file": hit["source_path"],
                "unit_id_in_release": in_before["unit_id"] if in_before else None,
                "lines_in_release": [in_before["start_line"], in_before["end_line"]] if in_before else None,
                "changed_lines_in_parent": [],
                "note": "" if in_before else "function did not exist in the scanned release (not a known bug by the rules)",
            })
            entry["changed_lines_in_parent"].append([lo, hi])

        files = sorted({h.old_path or h.new_path for h in hunks if (h.old_path or h.new_path)})
        commits_out.append({
            "commit": c.sha, "date": c.date, "subject": c.subject,
            "body": c.body[:600],
            "message_looks_like_fix": bool(FIX_RE.search(f"{c.subject}\n{c.body}")),
            "test_only": bool(files) and all(TEST_PATH_RE.search(f) for f in files),
            "files": files,
            "functions_touched": list(touched.values()),
            "unmapped_changes": unmapped,
        })

    draft = {
        "generated_by": "rmeval draft-key", "generated_at": utcnow(),
        "case": case.name, "range": f"{case.before_ref}..{case.until_ref}",
        "how_to_use": "Decide for EACH commit, using rules.md, whether it fixes a known bug. Write key.json "
                      "(see key.template.json): bugs[] with the function(s) and the wrong behavior in one "
                      "sentence, excluded[] with a reason. Do not open results/ until `rmeval lock-key`.",
        "commits": commits_out,
    }
    write_json(ws / "key.draft.json", draft)
    write_json(ws / "key.template.json", KEY_TEMPLATE)
    return draft


KEY_TEMPLATE = {
    "bugs": [
        {
            "id": "B1",
            "commit": "<sha of the fixing commit>",
            "units": ["<unit_id_in_release from key.draft.json, e.g. src/app/cart.py::Cart.total>"],
            "wrong_behavior": "<one sentence: what the old code did wrong, e.g. 'total() ignores the discount for exactly 10 items'>",
            "evidence": "<link or reference: issue, PR, changelog line>",
        }
    ],
    "excluded": [
        {"commit": "<sha>", "reason": "<one of the exclusions in rules.md, e.g. 'docs only', 'new feature', 'test-only'>"}
    ],
}
