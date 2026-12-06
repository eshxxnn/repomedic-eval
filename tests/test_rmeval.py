"""rmeval unit tests (no AI, no Docker) plus the upstream fixture used by the end-to-end tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from rmeval import gitops
from rmeval.assess import gate
from rmeval.audit import sentinel_tree, static_issues, verdict_of
from rmeval.inventory import build, file_units
from rmeval.judges import combine_claim, combine_defect, combine_key_votes
from rmeval.key import validate_key
from rmeval.ledger import compare
from rmeval.stats import cohen_kappa, corrected_true_count, mcnemar_exact, wilson
from rmeval.synthetic import plan_mutations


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


# ------------------------------------------------------------------ git + key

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


def test_validate_key_uses_own_inventory():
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
    synthetic = {"bugs": [{"id": "B1", "commit": "synthetic-B1", "synthetic": True, "units": ["m.py::f"],
                           "wrong_behavior": "injected comparison mutation"}]}
    assert validate_key(synthetic, inv) == []


# ------------------------------------------------------------------ statistics

def test_statistics():
    assert wilson(0, 0) == (None, None)
    lo, hi = wilson(8, 10)
    assert 0.44 < lo < 0.5 and 0.94 < hi < 0.97
    assert wilson(0, 8)[1] > 0.3  # zero errors in 8 tries still allows a high error rate
    assert mcnemar_exact(0, 0) is None and mcnemar_exact(5, 5) == 1.0 and mcnemar_exact(10, 0) < 0.01
    assert cohen_kappa([("a", "a"), ("b", "b")]) == 1.0 and cohen_kappa([("a", "b"), ("b", "a")]) < 0
    assert corrected_true_count(10, 20, None) is None
    assert corrected_true_count(10, 20, 0.0) == 10.0
    assert corrected_true_count(10, 20, 0.5) == 0.0  # judges that accept half of everything prove nothing
    assert corrected_true_count(10, 20, 0.25) == pytest.approx(6.67, abs=0.01)


# ------------------------------------------------------------------ inventory

def test_own_inventory_is_independent_and_complete(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text(
        "class A:\n    @staticmethod\n    def f(x):\n        def g():\n            return 1\n        return g()\n\n"
        "def h():\n    pass\n", encoding="utf-8")
    (tmp_path / "pkg" / "broken.py").write_text("def (:\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_m.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("function f(){}\n", encoding="utf-8")
    inv = build(tmp_path)
    ids = {u["unit_id"]: u for u in inv["units"]}
    assert set(ids) == {"pkg/m.py::A.f", "pkg/m.py::A.f.g", "pkg/m.py::h", "pkg/broken.py::<file>"}
    assert ids["pkg/m.py::A.f"]["start_line"] == 2 and ids["pkg/m.py::A.f"]["def_line"] == 3  # decorator included
    assert inv["test_files_skipped"] == 1
    js = file_units("a.ts", "class C { m(): number { return 1 } }\nfunction top() {}\n")
    assert {u["qualified_name"] for u in js} >= {"C.m", "top"}


# ------------------------------------------------------------------ decision rules

def test_gate_requires_a_concrete_claim():
    ok = {"trigger": "is_passing(50)", "expected_behavior": "True", "predicted_actual_behavior": "False"}
    assert gate(ok) == (True, "")
    assert not gate({**ok, "trigger": "n/a"})[0]
    assert not gate({**ok, "predicted_actual_behavior": ""})[0]
    assert not gate({**ok, "predicted_actual_behavior": "true"})[0]  # same as expected
    assert not gate({**ok, "expected_behavior": "n/a (fake)"})[0]  # placeholder
    assert gate({**ok, "expected_behavior": "0", "predicted_actual_behavior": "ZeroDivisionError"})[0]


def test_votes_need_unanimity():
    assert combine_claim([{"answer": "yes"}, {"answer": "yes"}]) == "true"
    assert combine_claim([{"answer": "yes"}, {"answer": "cant_tell"}]) == "unknown"
    assert combine_claim([{"answer": "yes"}, {"answer": "no"}]) == "false"  # one dissent denies credit
    assert combine_defect([{"verdict": "real_significant"}, {"verdict": "real_minor"}]) == ("real_minor", False)
    assert combine_defect([{"verdict": "real_significant"}, {"verdict": "design_choice"}]) == ("design_choice", True)
    assert combine_defect([{"verdict": "unsure"}, {"verdict": "not_a_bug"}]) == ("not_a_bug", False)
    units = ["m.py::f"]
    yes = {"is_bug_fix": True, "bugs": [{"units": units, "wrong_behavior": "returns False for 50"}], "exclusion_reason": ""}
    no = {"is_bug_fix": False, "bugs": [], "exclusion_reason": "feature"}
    assert combine_key_votes([yes, yes], units)["disputed"] is False
    assert combine_key_votes([no, no], units) == {"is_known_bug": False, "exclusion_reason": "feature", "disputed": False}
    split = combine_key_votes([no, yes], units)
    assert split["is_known_bug"] and split["disputed"]  # kept, so a miss still counts; the person settles it


def test_proof_audit(tmp_path):
    assert verdict_of(["still_buggy"] * 3, "unsound", "", [])["result"] == "passed"
    assert verdict_of(["still_buggy"] * 3, "unsound", "", [])["sentinel_checked"] is True
    assert verdict_of(["still_buggy", "fixed", "still_buggy"], "unsound", "", [])["result"] == "failed"  # flaky
    assert verdict_of(["still_buggy"] * 3, "still_buggy", "", [])["result"] == "failed"  # not testing the function
    assert verdict_of(["still_buggy", "environment_failed"], None, "", [])["result"] == "not_audited"
    assert verdict_of(["still_buggy"] * 3, None, "Python only", [])["sentinel_checked"] is False
    assert static_issues('{"setup": "from unittest import mock"}', "f")
    assert static_issues('{"setup": "mod.is_passing = lambda s: False"}', "is_passing")
    assert not static_issues('{"call": "is_passing(50)"}', "is_passing")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "grades.py").write_text(V1, encoding="utf-8")
    dest, why = sentinel_tree(tmp_path, "src/grades.py", 1, tmp_path.parent / "sentinel")
    text = (dest / "src" / "grades.py").read_text(encoding="utf-8")
    assert "rmeval-sentinel" in text and "score > 50" not in text and "def average" in text
    assert (tmp_path / "src" / "grades.py").read_text(encoding="utf-8") == V1  # original untouched
    assert sentinel_tree(tmp_path, "src/x.js", 1, tmp_path.parent / "s2")[0] is None


# ------------------------------------------------------------------ synthetic bugs

SRC = '''def clamp(x, lo, hi):
    """Clamp x into [lo, hi]."""
    if x < lo:
        return lo
    if x > hi and not lo > hi:
        return hi
    return x


def first(items):
    """First item, or None."""
    if len(items) == 0:
        return None
    return items[0]
'''


def test_mutations_are_valid_one_per_function(tmp_path):
    (tmp_path / "m.py").write_text(SRC, encoding="utf-8")
    units = build(tmp_path)["units"]
    muts = plan_mutations(tmp_path, units, count=5, seed=3)
    assert len(muts) == 2 and len({m["unit"] for m in muts}) == 2
    for m in muts:
        assert m["old_line"] != m["new_line"]
        assert SRC.splitlines()[m["line"] - 1] == m["old_line"]


# ------------------------------------------------------------------ ledger

def test_compare_is_paired_by_bug(tmp_path):
    rows = []
    for commit, found in (("aaa", ["B1", "B2"]), ("bbb", ["B2", "B3"])):
        for run in ("repomedic#1", "repomedic#2"):
            rows.append({"case": "c1", "split": "dev", "eval_version": "2.0", "repomedic_commit": commit, "run": run,
                         "bugs_total": 4, "bugs_found": found, "precision_headline": 0.5, "key": "k-c1"})
    rows.append({"case": "h1", "split": "holdout", "eval_version": "2.0", "repomedic_commit": "bbb", "run": "repomedic#1",
                 "bugs_total": 2, "bugs_found": ["B1"], "precision_headline": 0.4, "key": "k-h1"})
    p = tmp_path / "ledger.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    c = compare(p, "aaa", "bbb")
    assert c["found_only_by_a"] == ["c1:B1"] and c["found_only_by_b"] == ["c1:B3"] and c["found_by_both"] == 1
    assert [x["case"] for x in c["cases"]] == ["c1"]  # only cases scored for both
    rows.append({**rows[0], "eval_version": "3.0", "case": "c1", "run": "repomedic#3"})
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    with pytest.raises(ValueError, match="different eval versions"):
        compare(p, "aaa", "bbb")
    old = [{k: v for k, v in r.items() if k != "key"} for r in rows[:4]]  # scored before key fingerprints
    p.write_text("\n".join(json.dumps(r) for r in old), encoding="utf-8")
    with pytest.raises(ValueError, match="predates answer-key fingerprints"):
        compare(p, "aaa", "bbb")
