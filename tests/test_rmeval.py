"""rmeval tests. The end-to-end test drives the REAL RepoMedic CLI (fake provider: no AI calls)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from rmeval import gitops
from rmeval.blackbox import RepoMedic, BlackBoxError
from rmeval.key import validate_key, lock_key
from rmeval.runner import RunRefused, run_case
from rmeval.score import NeedsInput, score
from rmeval.workspace import create, step_status


def test_parse_diff_ranges():
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -5 +5 @@ def f():
-    return x > 50
+    return x >= 50
@@ -9,0 +10,2 @@ def g():
+    pass
+    pass
@@ -20,3 +22,0 @@
diff --git a/new.py b/new.py
--- /dev/null
+++ b/new.py
@@ -0,0 +1,2 @@
"""
    h = gitops.parse_diff(diff)
    assert [(x.old_path, x.old_range) for x in h] == [("a.py", (5, 5)), ("a.py", (9, 9)), ("a.py", (20, 22)), (None, (1, 1))]
    assert h[-1].new_path == "new.py"


def test_validate_key_catches_bad_entries():
    inv = {"units": [{"unit_id": "m.py::f"}]}
    good = {"bugs": [{"id": "B1", "commit": "abcdef1", "units": ["m.py::f"], "wrong_behavior": "returns False for exactly 50"}]}
    assert validate_key(good, inv) == []
    bad = {"bugs": [{"id": "B1", "commit": "nope", "units": ["m.py::g"], "wrong_behavior": "<x>"},
                    {"id": "B1", "commit": "abcdef1", "units": [], "wrong_behavior": "returns the wrong total"}],
           "excluded": [{"commit": "abc1234", "reason": ""}]}
    problems = " | ".join(validate_key(bad, inv))
    for expected in ("sha", "not a function in the scanned release", "describe the wrong behavior", "duplicate id",
                     "at least one function", "give a reason"):
        assert expected in problems


# ---------------------------------------------------------------- end to end

def _repomedic() -> RepoMedic:
    try:
        return RepoMedic.locate()
    except BlackBoxError as e:
        pytest.skip(f"RepoMedic not available: {e}")


def _g(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                          capture_output=True, text=True, check=True).stdout


V1 = '''def is_passing(score):
    """A score of 50 or more passes."""
    return score > 50


def average(xs):
    """Mean of xs."""
    return sum(xs) / len(xs)


def greet(name):
    return "hi " + name
'''


def make_upstream(tmp: Path) -> Path:
    up = tmp / "upstream"
    (up / "src").mkdir(parents=True)
    _g(up, "init", "-q", "-b", "main")
    (up / "src" / "grades.py").write_text(V1, encoding="utf-8")
    (up / "README.md").write_text("demo\n", encoding="utf-8")
    _g(up, "add", "-A"); _g(up, "commit", "-qm", "initial"); _g(up, "tag", "v1.0.0")
    (up / "README.md").write_text("demo\nmore docs\n", encoding="utf-8")
    _g(up, "commit", "-qam", "Docs: expand readme")
    (up / "src" / "grades.py").write_text(V1.replace("score > 50", "score >= 50"), encoding="utf-8")
    _g(up, "commit", "-qam", "Fix boundary: 50 should pass (#12)")
    _g(up, "tag", "v1.0.1")
    (up / "src" / "grades.py").write_text(V1.replace("score > 50", "score >= 50").replace('"hi "', '"hello "'), encoding="utf-8")
    _g(up, "commit", "-qam", "Friendlier greeting")  # after the fix release: not in the key range
    return up


def test_end_to_end_with_fake_run(tmp_path):
    rm = _repomedic()
    up = make_upstream(tmp_path)
    ws = tmp_path / "ws"

    case, info = create(ws, str(up), "v1.0.0", "v1.0.1", "demo", rm.index)
    assert info["functions"] == 3 and not (ws / "target" / ".git").exists()
    assert "score > 50" in (ws / "target" / "src" / "grades.py").read_text(encoding="utf-8")  # the OLD release
    assert "v1.0.0" in (ws / "rules.md").read_text(encoding="utf-8")

    # the key can't come before the run
    from rmeval.draft import draft_key
    with pytest.raises(RuntimeError, match="AFTER the run"):
        draft_key(ws, rm.index)

    out = run_case(ws, rm, fake=True)
    assert out["saved"] and (ws / "results" / "findings.json").exists()
    with pytest.raises(RunRefused, match="one run per case"):
        run_case(ws, rm, fake=True)

    d = draft_key(ws, rm.index)
    subjects = {c["subject"]: c for c in d["commits"]}
    assert set(subjects) == {"Docs: expand readme", "Fix boundary: 50 should pass (#12)"}  # range is v1.0.0..v1.0.1
    fix = subjects["Fix boundary: 50 should pass (#12)"]
    assert fix["message_looks_like_fix"] and not subjects["Docs: expand readme"]["message_looks_like_fix"]
    [touched] = fix["functions_touched"]
    assert touched["unit_id_in_release"] == "src/grades.py::is_passing"
    assert subjects["Docs: expand readme"]["unmapped_changes"][0]["file"] == "README.md"

    key = {"bugs": [{"id": "B1", "commit": fix["commit"], "units": ["src/grades.py::is_passing"],
                     "wrong_behavior": "is_passing(50) returns False although 50 should pass"}],
           "excluded": [{"commit": subjects["Docs: expand readme"]["commit"], "reason": "docs only"}]}
    (ws / "key.json").write_text(json.dumps(key), encoding="utf-8")
    with pytest.raises(RuntimeError, match="isn't locked"):
        score(ws)
    lock_key(ws)

    with pytest.raises(NeedsInput, match="matches.json: 1 pair"):
        score(ws)
    m = json.loads((ws / "matches.json").read_text(encoding="utf-8"))
    assert {p["bug_id"] for p in m["pairs"]} == {"B1"}
    for p in m["pairs"]:
        p["same_bug"] = True
    (ws / "matches.json").write_text(json.dumps(m), encoding="utf-8")

    s = score(ws)  # the fake provider's only finding is the known bug, so nothing is left to triage
    assert s["known_bugs"]["total"] == 1 and s["known_bugs"]["found"] == 1
    assert s["provenance"]["key_written_after_run"] is True and s["provenance"]["fake_run"] is True
    assert s["other_findings"]["total"] == 0
    md = (ws / "score.md").read_text(encoding="utf-8")
    assert "PLUMBING TEST ONLY" in md and "1 of 1" in md
    done = {name: ok for name, ok, _ in step_status(ws)}
    assert done["scored"] and done["matches + triage decided"] and not done["spot-check by a person"]
    with pytest.raises(RuntimeError, match="no longer be changed"):
        lock_key(ws)


def test_missed_bug_reason(tmp_path):
    rm = _repomedic()
    up = make_upstream(tmp_path)
    ws = tmp_path / "ws"
    create(ws, str(up), "v1.0.0", "v1.0.1", "demo", rm.index)
    run_case(ws, rm, fake=True)
    findings = json.loads((ws / "results" / "findings.json").read_text(encoding="utf-8"))
    # simulate "no finding in this function" by recording a bug in a function with findings removed
    kept = [f for f in findings if f["unit_id"] != "src/grades.py::average"]
    (ws / "results" / "findings.json").write_text(json.dumps(kept), encoding="utf-8")
    gitops.ws_commit(ws, "test: edit results", ["results/findings.json"])
    key = {"bugs": [{"id": "B1", "commit": "abcdef1", "units": ["src/grades.py::average"],
                     "wrong_behavior": "average([]) divides by zero"}]}
    (ws / "key.json").write_text(json.dumps(key), encoding="utf-8")
    lock_key(ws)
    with pytest.raises(NeedsInput):
        score(ws)  # triage of the other findings
    t = json.loads((ws / "triage.json").read_text(encoding="utf-8"))
    [item] = t["items"]  # the fake finding on is_passing's `score > 50`, which upstream later fixed
    assert item["hint"] == "flagged code has changed or gone in the latest version"
    for i in t["items"]:
        i.update(verdict="real_minor", status="fixed_later")
    (ws / "triage.json").write_text(json.dumps(t), encoding="utf-8")
    s = score(ws)
    assert s["known_bugs"]["found"] == 0
    assert s["other_findings"]["status_of_real"] == {"fixed_later": len(t["items"])}
    assert s["precision_all_findings"]["precision_any_defect"] == 1.0 and s["precision_all_findings"]["precision_worth_fixing"] == 0.0
    assert s["bugs"][0]["missed_reason"] == "inspected; no finding in this function"
