"""End to end under eval v2: the REAL RepoMedic CLI (fake provider), scripted judges, scripted replay (no AI, no
Docker). Checks the adversarial defaults: unanimity, credit only with evidence, false-Proven penalty, leniency
correction, key review gate, several runs, baselines, synthetic bugs, blind review."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rmeval import gitops
from rmeval.auto import Waiter, auto
from rmeval.blackbox import BlackBoxError, RepoMedic
from rmeval.llm import LimitReached
from rmeval.review import review, review_key
from rmeval.score import score
from rmeval.workspace import create, load_case, read_json, results_dir, save_case, step_status

from test_rmeval import _g, make_upstream


class FakeJudge:
    """Answers by schema; records prompts. `claim`/`defect` set what it says about findings and calibration items."""

    def __init__(self, name="fake-a", claim="yes", defect="real_significant", same=True, key_bug=True, fix=True,
                 limit_once=False):
        self.name, self.claim, self.defect, self.same, self.key_bug, self.fix = name, claim, defect, same, key_bug, fix
        self.limit_once = limit_once
        self.calls: list[str] = []
        self.prompts: list[str] = []
        self.cost_usd = 0.0

    def describe(self):
        return {"kind": "fake", "model": self.name, "resolved": [self.name + "-1"]}

    def __call__(self, system, user, schema):
        props = schema["properties"]
        self.prompts.append(user)
        if self.limit_once:
            self.limit_once = False
            raise LimitReached("You've hit your limit")
        self.cost_usd += 0.01
        if "is_bug_fix" in props and "bugs" in props:
            self.calls.append("key")
            assert "FAKE finding" not in user and "is_passing(50)" not in user  # the key judges never see results
            if "Fix boundary" in user and self.key_bug:
                return {"is_bug_fix": True, "exclusion_reason": "", "reasoning": "fix",
                        "bugs": [{"units": ["src/grades.py::is_passing"], "wrong_behavior": "is_passing(50) returns False although 50 should pass"}]}
            return {"is_bug_fix": False, "exclusion_reason": "docs", "bugs": [], "reasoning": "no"}
        if "is_bug_fix" in props:
            self.calls.append("fix")
            return {"is_bug_fix": self.fix, "reasoning": "fix judge"}
        if "same_root_cause" in props:
            self.calls.append("match")
            assert "Proven" not in user and "reproduced" not in user
            return {"same_root_cause": self.same, "same_trigger": self.same, "reasoning": "m"}
        if "trace" in props:  # combined claim + defect judge
            self.calls.append("assess")
            assert "Proven" not in user and "FAKE" not in user  # structured claims only, no labels or free text
            return {"trace": "t", "claim": self.claim, "case_against": "x",
                    "verdict": self.defect if self.claim == "yes" else "unsure", "reasoning": "c"}
        if "case_against" in props:
            self.calls.append("defect")
            return {"case_against": "x", "verdict": self.defect, "reasoning": "d"}
        if "groups" in props:
            self.calls.append("dedup")
            refs = [ln.split()[0] for ln in user.splitlines() if ln.startswith("F") and " at line " in ln]
            return {"groups": [refs], "reasoning": "all one root cause"}
        if "remembers_anything" in props:
            self.calls.append("memory")
            return {"remembers_anything": True, "bugs": [{"function": "is_passing", "wrong_behavior": "50 fails"}]}
        if "describes" in props:
            self.calls.append("recall")
            return {"describes": True, "reasoning": "r"}
        if "bugs" in props:
            self.calls.append("baseline")
            if "grades.py" in user and "is_passing" in user:
                return {"bugs": [
                    {"line_number": 3, "description": "50 does not pass", "trigger": "is_passing(50)",
                     "expected_behavior": "True", "actual_behavior": "False", "impact": "students fail"},
                    {"line_number": 8, "description": "divides by zero", "trigger": "average([])",
                     "expected_behavior": "0", "actual_behavior": "ZeroDivisionError", "impact": "crash"},
                    {"line_number": 999, "description": "hallucinated", "trigger": "x" * 10, "expected_behavior": "a",
                     "actual_behavior": "b", "impact": ""}]}
            if "average" in user and "is_passing" not in user:
                return {"bugs": [{"line_number": 8, "description": "divides by zero", "trigger": "average([])",
                                  "expected_behavior": "0", "actual_behavior": "ZeroDivisionError", "impact": "crash"}]}
            return {"bugs": []}
        raise AssertionError(schema)


class ReplayStub:
    """Real RepoMedic for run/index; replay outcomes are scripted by label (no Docker)."""

    def __init__(self, rm: RepoMedic, outcomes: dict | None = None):
        self.rm = rm
        self.outcomes = {"parent of fix": "still_buggy", "fix (": "fixed", "audit repeat": "still_buggy",
                         "audit: function body removed": "unsound", "scanned release": "still_buggy",
                         "latest": "still_buggy", "bisect": "fixed", **(outcomes or {})}
        self.labels: list[str] = []

    def __getattr__(self, name):
        return getattr(self.rm, name)

    def replay(self, run_dir, finding_id, against, out, label):
        assert not (Path(against) / ".git").exists()
        self.labels.append(label)
        o = next(v for k, v in self.outcomes.items() if label.startswith(k))
        return {"finding_id": finding_id, "outcome": o, "detail": "stub", "bug_observed": "False"}


def _rm():
    try:
        return RepoMedic.locate()
    except BlackBoxError as e:
        pytest.skip(str(e))


SPEC = {"testable": True, "setup": "", "control": {"call": "is_passing(70)", "observe": "result",
                                                    "expected": {"kind": "value", "value": "True"}},
        "bug": {"call": "is_passing(50)", "observe": "result", "expected": {"kind": "value", "value": "True"},
                "predicted_actual": {"kind": "value", "value": "False"}}}


def concretize(ws: Path, run: int = 1, status: str = "reproduced") -> None:
    """The fake provider's finding is vague (trigger 'n/a'). Make it a concrete, executed, Proven claim."""
    res = results_dir(ws, run)
    findings = read_json(res / "findings.json")
    for f in findings:
        f.update(trigger="is_passing(50)", expected_behavior="True", predicted_actual_behavior="False",
                 impact="a score of exactly 50 fails", status=status)
        vd = res / "verifications" / f["finding_id"]
        vd.mkdir(parents=True, exist_ok=True)
        (vd / "probe_spec.json").write_text(json.dumps(SPEC), encoding="utf-8")
        (vd / "verdict.json").write_text(json.dumps({"executed": True, "verdict": status, "observations": {"probes": [
            {"name": "control", "outcome": "value", "repr": "True"}, {"name": "bug", "outcome": "value", "repr": "False"}]}}),
            encoding="utf-8")
    (res / "findings.json").write_text(json.dumps(findings), encoding="utf-8")
    gitops.ws_commit(ws, "test: concrete finding", [res.relative_to(ws).as_posix()])


def case(tmp_path, rm, runs=1) -> Path:
    ws = tmp_path / "ws"
    create(ws, str(make_upstream(tmp_path)), "v1.0.0", "v1.0.1", "demo", rm.index, runs=runs)
    return ws


def run_all(ws, rm, runs=1, status="reproduced"):
    from rmeval.runner import run_case

    for i in range(1, runs + 1):
        run_case(ws, rm, fake=True)
        concretize(ws, i, status)


# ------------------------------------------------------------------ the main path

def test_auto_stops_for_key_review_then_scores_with_mechanical_evidence(tmp_path):
    rm = _rm()
    ws = case(tmp_path, rm)
    run_all(ws, rm)
    a, b = FakeJudge("fake-a", limit_once=True), FakeJudge("fake-b")
    stub = ReplayStub(rm)
    slept = []
    out = auto(ws, stub, [a, b], fake_run=True, sleep=slept.append, poll_minutes=1, log=lambda *_: None)
    assert out == {"status": "needs_key_review"} and slept == [60]
    rmv = read_json(ws / "run_log.json")["attempts"][0]["repomedic"]
    assert rmv["pinned"] is True and rmv["dirty"] is False  # run from a clean export of a commit, never a working folder
    assert not (ws / "key.json").exists() or not read_json(ws / "key.json").get("locked_at")

    answers = iter(["y", "n"])  # the person agrees the fix commit is a bug fix; the docs commit isn't
    review_key(ws, ask=lambda _: next(answers), say=lambda *_: None)
    assert read_json(ws / "key.json")["reviewed_by_person"] is True

    s = auto(ws, stub, [a, b], fake_run=True, sleep=slept.append, log=lambda *_: None)
    run1 = s["runs"][0]
    kb = run1["known_bugs"]
    assert kb["found"] == 1 and kb["found_by_replay"] == 1  # differential: buggy on the parent, fixed on the fix
    assert any(lab.startswith("parent of fix") for lab in stub.labels) and any(lab.startswith("fix (") for lab in stub.labels)
    assert "match" not in a.calls  # replay decided the match mechanically
    fid = run1["known_bugs"]["bugs"][0]["finding_ids"][0]
    assert read_json(ws / "decisions.json")["findings"][fid]["claim_by"] == "replay:differential"
    assert run1["proof_audit"]["passed"] == 1 and run1["proof_audit"]["function_removal_checked"] == 1
    assert run1["precision"]["credited_by"] == {"mechanical": 1} and run1["precision"]["evidence_only"] == 1.0
    # calibration: a false claim, an intended-behavior claim and the known bug, all judged like findings
    cal = s["calibration"]
    assert cal["status"] == "done" and {k: cal[k]["n"] for k in ("false_claim", "intended", "known_bug")} == \
        {"false_claim": 1, "intended": 1, "known_bug": 1}
    assert cal["false_accept"]["credited"] == 2  # these fake judges say yes to everything: measured, not hidden
    assert s["provenance"]["key_written_after_all_runs"] is True and s["provenance"]["key_reviewed_by_person"]
    md = (ws / "score.md").read_text(encoding="utf-8")
    assert "PLUMBING TEST ONLY" in md and "### Failures" in md
    assert s["review"]["sampled"] == 0  # nothing rested on judges, so there is nothing for the person to review
    assert all(ok for name, ok, _ in step_status(ws) if not name.startswith("person"))

    again = FakeJudge()
    auto(ws, stub, [again], fake_run=True, log=lambda *_: None)
    assert again.calls == []  # everything is resumable and already done


def test_lenient_judges_are_charged_against_judge_credit(tmp_path):
    """No replay: everything rests on judges, who accept planted non-defects. The corrected precision must drop."""
    rm = _rm()
    ws = case(tmp_path, rm)
    run_all(ws, rm, status="inconclusive")  # not Proven: the claim goes to the claim judges
    stub = ReplayStub(rm, {"fix (": "still_buggy"})  # the fix didn't change it: mechanically NOT the known bug
    a, b = FakeJudge("a"), FakeJudge("b")
    s = auto(ws, stub, [a, b], fake_run=True, allow_unreviewed_key=True, probe_call=FakeJudge("probe"),
             log=lambda *_: None)
    r = s["runs"][0]
    assert r["known_bugs"]["found"] == 0
    assert s["memory_probe"]["memorized_bugs"] == ["B1"] and r["known_bugs"]["memorized"] == 1
    assert "the maintainers' fix did not change" in json.dumps(read_json(ws / "decisions.json")["matches"])
    assert r["precision"]["credited_by"] == {"judges": 1}
    assert r["precision"]["raw"] == 1.0 and r["precision"]["corrected"] is None  # no audited proofs -> no calibration
    assert r["precision"]["headline"] == 0.0 and "mechanical" in r["precision"]["headline_basis"]
    md = (ws / "score.md").read_text(encoding="utf-8")
    assert "Key not reviewed" in md and "Unreviewed" in md and "Possible contamination" in md


def test_one_dissenting_judge_denies_credit_and_false_proven_counts_twice(tmp_path):
    rm = _rm()
    ws = case(tmp_path, rm)
    run_all(ws, rm)
    stub = ReplayStub(rm, {"audit: function body removed": "still_buggy", "fix (": "still_buggy"})  # not testing the function
    a, b = FakeJudge("a", claim="yes"), FakeJudge("b", claim="no")
    s = auto(ws, stub, [a, b], fake_run=True, allow_unreviewed_key=True, log=lambda *_: None)
    r = s["runs"][0]
    assert "assess" in a.calls and "assess" in b.calls  # a granted credit, so b was asked too
    assert r["proof_audit"]["failed"] == 1 and r["precision"]["false_proven"] == 1
    assert r["precision"]["denominator"] == 2 and r["precision"]["credited"] == 0
    assert r["failures"]["false_proven"][0]["audit"].startswith("not testing the function")
    assert r["failures"]["false_alarms"][0]["why"].startswith("claim false")


def test_several_runs_all_before_the_key_and_baselines(tmp_path):
    rm = _rm()
    ws = case(tmp_path, rm, runs=2)
    from rmeval.draft import draft_key
    from rmeval.runner import run_case

    run_case(ws, rm, fake=True)
    concretize(ws, 1)
    with pytest.raises(RuntimeError, match="not all RepoMedic runs"):
        draft_key(ws)
    run_case(ws, rm, fake=True)
    concretize(ws, 2)
    base = FakeJudge("baseline-model")

    def agent_runner(repo, system, user, schema):
        inside = str(repo / "src" / "grades.py")
        return "\n".join(json.dumps(e) for e in [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": inside}}]}},
            {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.5, "num_turns": 3,
             "modelUsage": {"claude-x": {}}, "structured_output": {"bugs": [
                 {"file_path": "src/grades.py", "line_number": 3, "description": "boundary", "trigger": "is_passing(50)",
                  "expected_behavior": "True", "actual_behavior": "False", "impact": "fails"}]}}])

    s = auto(ws, ReplayStub(rm), [FakeJudge("a"), FakeJudge("b")], fake_run=True, baseline_call=base,
             baselines=("baseline", "baseline-matched", "baseline-agent"), agent_runner=agent_runner,
             allow_unreviewed_key=True, log=lambda *_: None)
    assert [r["variant"] for r in s["runs"]] == ["repomedic#1", "repomedic#2"]
    assert s["aggregate"]["recall"]["runs"] == [1.0, 1.0]
    assert set(s["baselines"]) == {"baseline", "baseline-matched", "baseline-agent"}
    assert all("history" not in p and "FAKE" not in p for p in base.prompts)
    bm = read_json(ws / "baseline" / "meta.json")
    assert bm["dropped_bad_line_numbers"] == 1 and bm["cost_usd"] > 0
    assert s["baselines"]["baseline-agent"]["known_bugs"]["found"] == 1  # judged by the same strict match judges
    assert read_json(ws / "baseline-agent" / "meta.json")["read_outside_copy"] == []
    vs = s["versus_best_baseline"]
    assert vs and vs["of"] >= 3 and {r["metric"] for r in vs["rows"]} >= {"known bugs found", "precision (headline)"}


def test_agent_baseline_is_void_if_it_reads_outside_its_copy(tmp_path):
    rm = _rm()
    ws = case(tmp_path, rm)
    run_all(ws, rm)
    from rmeval.baseline import run_agent_baseline

    def nosy(repo, system, user, schema):
        return json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "input": {"file_path": str(ws / "history" / "src" / "grades.py")}}]}})

    with pytest.raises(RuntimeError, match="outside its copy"):
        run_agent_baseline(ws, runner=nosy)
    assert not (ws / "baseline-agent" / "findings.json").exists()


def test_bisected_later_fix_needs_the_fix_judges(tmp_path):
    rm = _rm()
    up = make_upstream(tmp_path)
    ws = tmp_path / "ws"
    create(ws, str(up), "v1.0.0", "v1.0.1", "demo", rm.index)
    run_all(ws, rm)
    # the finding sits in average(); nothing in the key, but the latest code changes its behavior
    res = ws / "results"
    f = read_json(res / "findings.json")
    f[0].update(line_number=8, unit_id="src/grades.py::average", trigger="average([])", expected_behavior="0",
                predicted_actual_behavior="ZeroDivisionError")
    (res / "findings.json").write_text(json.dumps(f), encoding="utf-8")
    gitops.ws_commit(ws, "test", ["results"])
    stub = ReplayStub(rm, {"latest": "fixed"})
    s = auto(ws, stub, [FakeJudge("a", fix=False), FakeJudge("b")], fake_run=True, allow_unreviewed_key=True,
             log=lambda *_: None)
    d = read_json(ws / "decisions.json")["findings"][f[0]["finding_id"]]
    assert d["fixed_later"]["is_bug_fix"] is False  # one judge said it wasn't a bug fix: no mechanical credit
    assert d["claim_by"] == "sandbox (audited)" and s["runs"][0]["precision"]["credited_by"] == {"sandbox+judges": 1}


def test_blind_review_overrides_and_kappa(tmp_path):
    rm = _rm()
    ws = case(tmp_path, rm)
    run_all(ws, rm, status="inconclusive")
    s = auto(ws, ReplayStub(rm, {"fix (": "still_buggy"}), [FakeJudge("a"), FakeJudge("b")], fake_run=True,
             allow_unreviewed_key=True, log=lambda *_: None)
    assert s["runs"][0]["precision"]["credited"] == 1
    answers = iter(["n"] * 20)  # the person: the claim is false
    review(ws, ask=lambda _: next(answers), say=lambda *_: None)
    s2 = score(ws, append_ledger=False)
    assert s2["runs"][0]["precision"]["credited"] == 0 and s2["review"]["status"] == "complete"
    assert s2["review"]["agreement"] == 0.0


def test_synthetic_case(tmp_path):
    rm = _rm()
    up = tmp_path / "up"
    (up / "pkg").mkdir(parents=True)
    _g(up, "init", "-q", "-b", "main")
    (up / "pkg" / "m.py").write_text(
        "def clamp(x, lo, hi):\n    \"\"\"Clamp.\"\"\"\n    if x < lo:\n        return lo\n    return min(x, hi)\n", encoding="utf-8")
    _g(up, "add", "-A"); _g(up, "commit", "-qm", "init"); _g(up, "tag", "v1")
    from rmeval.synthetic import create_synthetic

    ws = tmp_path / "syn"
    c, info = create_synthetic(ws, str(up), "v1", 3, 7, "syn", rm.index)
    assert info["mutants"] == 1 and c.kind == "synthetic"
    muts = read_json(ws / "synthetic" / "mutations.json")["mutants"]
    assert (ws / "target" / "pkg" / "m.py").read_text(encoding="utf-8").splitlines()[muts[0]["line"] - 1] == muts[0]["new_line"]
    from rmeval.runner import run_case

    run_case(ws, rm, fake=True)
    res = ws / "results"
    f = read_json(res / "findings.json")
    unit = next(u for u in read_json(res / "snapshot.json")["units"] if u["source_path"] == "pkg/m.py")
    if not f:  # the fake provider flags nothing here: plant one finding at the mutant
        f = [{"finding_id": "f-planted", "unit_id": unit["unit_id"], "description": "planted", "status": "suspected"}]
    f = f[:1]
    f[0].update(file_path="pkg/m.py", line_number=muts[0]["line"], unit_id=unit["unit_id"])
    (res / "findings.json").write_text(json.dumps(f), encoding="utf-8")
    gitops.ws_commit(ws, "t", ["results"])
    concretize(ws)
    s = auto(ws, ReplayStub(rm), [FakeJudge("a"), FakeJudge("b")], fake_run=True, log=lambda *_: None)
    assert s["kind"] == "synthetic" and s["runs"][0]["known_bugs"]["found"] == 1
    assert (ws / "trees" / "revert-B1" / "pkg" / "m.py").read_text(encoding="utf-8").splitlines()[muts[0]["line"] - 1] == muts[0]["old_line"]


def test_upgrade_archives_v1_and_rebuilds_under_v2(tmp_path):
    rm = _rm()
    ws = case(tmp_path, rm)
    run_all(ws, rm)
    c = load_case(ws)
    c.eval_version = "1"
    save_case(ws, c)
    (ws / "key.json").write_text(json.dumps({"bugs": [], "excluded": []}), encoding="utf-8")
    gitops.ws_commit(ws, "v1 key", ["case.json", "key.json"])
    from rmeval.rejudge import upgrade_to_v2

    dest = upgrade_to_v2(ws)
    assert (dest / "key.json").exists() and not (ws / "key.json").exists()
    assert load_case(ws).eval_version == "2.0" and "Eval version: **2.0**" in (ws / "rules.md").read_text(encoding="utf-8")


def test_limit_wait_gives_up_after_budget():
    w = Waiter(poll_minutes=30, max_wait_hours=1, sleep=lambda _: None, log=lambda *_: None)
    w.wait("x")
    w.wait("x")
    with pytest.raises(TimeoutError, match="still blocked"):
        w.wait("x")


def test_votes_stop_at_the_first_denial_and_baselines_are_sampled(tmp_path, monkeypatch):
    """Credit needs every vote, so after a denial the second (costlier) judge isn't asked: same result, fewer calls.
    Baseline precision is judged on a recorded sample; known-bug matching for baselines stays exhaustive."""
    import rmeval.version as V

    monkeypatch.setattr(V, "BASELINE_SAMPLE", 1)
    rm = _rm()
    ws = case(tmp_path, rm)
    run_all(ws, rm, status="inconclusive")
    a, b = FakeJudge("a", claim="no"), FakeJudge("b")
    base = FakeJudge("baseline-model")
    s = auto(ws, ReplayStub(rm, {"fix (": "still_buggy"}), [a, b], fake_run=True, baseline_call=base,
             baselines=("baseline",), calibration=False, allow_unreviewed_key=True, log=lambda *_: None)
    assert "assess" in a.calls and "assess" not in b.calls
    bl = s["baselines"]["baseline"]["precision"]
    assert bl["sampled"]["judged"] == 1 and bl["sampled"]["of"] == 2
    rv = read_json(ws / "review.json")
    assert all(i["stratum"] in ("judges gave credit", "judges disagreed", "judges rejected") for i in rv["items"])


def test_agent_baseline_is_void_if_it_skips_most_files(tmp_path):
    rm = _rm()
    ws = case(tmp_path, rm)
    run_all(ws, rm)
    from rmeval.baseline import run_agent_baseline

    def lazy(repo, system, user, schema):
        assert "src/grades.py" in user  # it is told exactly which files to read
        return "\n".join(json.dumps(e) for e in [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Glob", "input": {"path": str(repo)}}]}},
            {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"bugs": []}}])

    with pytest.raises(RuntimeError, match="incomplete review"):
        run_agent_baseline(ws, runner=lazy)
    assert read_json(ws / "baseline-agent" / "meta.json")["coverage"] == 0.0
    assert not (ws / "baseline-agent" / "findings.json").exists()


def test_preregistered_key_is_reused_after_the_runs_and_compare_requires_one_key(tmp_path):
    from rmeval.ledger import compare
    from rmeval.workspace import PREREGISTERED, key_fingerprint

    rm = _rm()
    up = make_upstream(tmp_path)
    a_ws = tmp_path / "a"
    create(a_ws, str(up), "v1.0.0", "v1.0.1", "demo", rm.index)
    run_all(a_ws, rm)
    stub = ReplayStub(rm)
    auto(a_ws, stub, [FakeJudge()], fake_run=True, allow_unreviewed_key=True, log=lambda *_: None)
    key_a = read_json(a_ws / "key.json")

    b_ws = tmp_path / "b"
    create(b_ws, str(up), "v1.0.0", "v1.0.1", "demo", rm.index, key_from=a_ws)
    assert (b_ws / PREREGISTERED).exists() and not (b_ws / "key.json").exists()
    run_all(b_ws, rm)  # runs are still allowed: key.json doesn't exist yet
    judge = FakeJudge()
    s = auto(b_ws, stub, [judge], fake_run=True, allow_unreviewed_key=True, log=lambda *_: None)
    assert "key" not in judge.calls  # no new key: the pre-registered one was promoted
    key_b = read_json(b_ws / "key.json")
    assert key_fingerprint(key_b) == key_fingerprint(key_a) and key_b["preregistered"]["from_case"] == "demo"
    assert s["provenance"]["key_written_after_all_runs"] is True
    assert s["provenance"]["key_written_by"].startswith("pre-registered")

    # tampering with the copy before promotion is refused
    c_ws = tmp_path / "c"
    create(c_ws, str(up), "v1.0.0", "v1.0.1", "demo", rm.index, key_from=a_ws)
    k = read_json(c_ws / PREREGISTERED)
    k["bugs"] = k["bugs"][:-1] + [{**k["bugs"][-1], "wrong_behavior": "something else"}]
    (c_ws / PREREGISTERED).write_text(json.dumps(k), encoding="utf-8")
    run_all(c_ws, rm)
    with pytest.raises(ValueError, match="changed after it was copied"):
        auto(c_ws, stub, [FakeJudge()], fake_run=True, allow_unreviewed_key=True, log=lambda *_: None)

    # compare: same case name but different keys can't be paired bug by bug
    ledger = tmp_path / "ledger.jsonl"
    row = {"case": "demo", "split": "dev", "eval_version": "2.0", "bugs_total": 1, "bugs_found": ["B1"], "run": "repomedic#1",
           "precision_headline": 0.5}
    rows = [{**row, "repomedic_commit": "aaa", "key": "k1"}, {**row, "repomedic_commit": "bbb", "key": "k1"}]
    ledger.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert compare(ledger, "aaa", "bbb")["recall_a"] == 1.0
    rows[1]["key"] = "k2"
    ledger.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="different answer keys"):
        compare(ledger, "aaa", "bbb")
