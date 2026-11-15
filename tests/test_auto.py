"""Unattended pipeline: judges (two votes), decoys, baseline, replay evidence, spot-check, usage-limit waits.
No real AI calls and no Docker: judges, the baseline model and replay are scripted."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rmeval import gitops
from rmeval.auto import Waiter, auto
from rmeval.blackbox import BlackBoxError, RepoMedic
from rmeval.judges import combine_votes
from rmeval.llm import LimitReached
from rmeval.score import score
from rmeval.workspace import create, read_json, step_status

from test_rmeval import make_upstream


def tv(verdict: str, still: str = "yes") -> dict:
    return {"case_against": "x", "verdict": verdict, "still_in_latest": still, "reasoning": verdict}


class FakeJudge:
    """Answers by schema. Records every prompt; optionally raises the usage limit once."""

    def __init__(self, name="fake-a", triage="not_a_bug", decoy_verdict="not_a_bug", limit_once=False, same_bug=True):
        self.name, self.triage, self.decoy_verdict, self.limit_once, self.same_bug = name, triage, decoy_verdict, limit_once, same_bug
        self.calls: list[str] = []
        self.prompts: list[str] = []

    def describe(self):
        return {"kind": "fake", "model": self.name}

    def __call__(self, system, user, schema):
        props = schema["properties"]
        self.prompts.append(user)
        if self.limit_once:
            self.limit_once = False
            raise LimitReached("You've hit your limit")
        if "is_known_bug" in props:
            self.calls.append("key")
            assert "FAKE finding" not in user  # the key judge never sees RepoMedic's findings
            if "Fix boundary" in user:
                unit = next(line[2:] for line in user.splitlines() if line.startswith("- src/"))
                return {"is_known_bug": True, "exclusion_reason": "", "units": [unit],
                        "wrong_behavior": "is_passing(50) returns False although 50 should pass", "reasoning": "fix"}
            return {"is_known_bug": False, "exclusion_reason": "docs", "units": [], "wrong_behavior": "", "reasoning": "docs"}
        if "same_bug" in props:
            self.calls.append("match")
            assert "Proven" not in user and "reproduced" not in user  # the match judge never sees labels
            return {"same_bug": self.same_bug, "reasoning": "judged"}
        if "verdict" in props:
            assert "still_buggy" not in user and "still shows" not in user  # never nudged by an unchanged replay
            decoy = "DECOY" in user
            self.calls.append("decoy" if decoy else "triage")
            return tv(self.decoy_verdict if decoy else self.triage)
        if "impact" in props and "description" in props:  # decoy writer
            self.calls.append("decoy-writer")
            return {"description": "DECOY claim: is_passing(50) returns True but should return False", "impact": "none"}
        if "bugs" in props:  # baseline model
            self.calls.append("baseline")
            if "grades.py" in user:
                return {"bugs": [
                    {"line_number": 3, "description": "50 does not pass", "trigger": "is_passing(50)",
                     "expected_behavior": "True", "actual_behavior": "False", "impact": "students fail"},
                    {"line_number": 8, "description": "divides by zero on empty list", "trigger": "average([])",
                     "expected_behavior": "0", "actual_behavior": "ZeroDivisionError", "impact": "crash"},
                    {"line_number": 999, "description": "hallucinated line", "trigger": "", "expected_behavior": "",
                     "actual_behavior": "", "impact": ""}]}
            return {"bugs": []}
        raise AssertionError(schema)


class ReplayStub:
    """Real RepoMedic for run/index; replay answers are scripted (no Docker needed)."""

    def __init__(self, rm: RepoMedic, fix_outcome: str = "fixed", latest_outcome: str = "still_buggy"):
        self.rm, self.fix_outcome, self.latest_outcome = rm, fix_outcome, latest_outcome
        self.replays: list[str] = []

    def __getattr__(self, name):
        return getattr(self.rm, name)

    def replay(self, run_dir, finding_id, against, out, label):
        assert (Path(against) / "src" / "grades.py").is_file() and not (Path(against) / ".git").exists()
        self.replays.append(label)
        outcome = self.fix_outcome if label.startswith("fix") else self.latest_outcome
        return {"finding_id": finding_id, "outcome": outcome, "detail": "stub", "bug_observed": "returned True"}


def _rm():
    try:
        return RepoMedic.locate()
    except BlackBoxError as e:
        pytest.skip(str(e))


def _mark(ws: Path, status: str | None = None) -> None:
    """The fake provider doesn't verify: mark its findings executed (and optionally Proven) so replay/decoys apply."""
    findings = read_json(ws / "results" / "findings.json")
    for f in findings:
        v = ws / "results" / "verifications" / f["finding_id"] / "verdict.json"
        v.parent.mkdir(parents=True, exist_ok=True)
        v.write_text(json.dumps({"executed": True, "verdict": "reproduced"}), encoding="utf-8")
        if status:
            f.update(status=status, expected_behavior="True", predicted_actual_behavior="False")
    (ws / "results" / "findings.json").write_text(json.dumps(findings), encoding="utf-8")
    gitops.ws_commit(ws, "test: mark executed", ["results"])


def _case(tmp_path, rm) -> Path:
    ws = tmp_path / "ws"
    create(ws, str(make_upstream(tmp_path)), "v1.0.0", "v1.0.1", "demo", rm.index)
    return ws


# ------------------------------------------------------------------ pure logic

def test_combine_votes_requires_agreement_and_takes_the_milder_severity():
    assert combine_votes([tv("real_significant"), tv("real_significant")]) == ("real_significant", "yes", False)
    assert combine_votes([tv("real_significant"), tv("real_minor")]) == ("real_minor", "yes", False)
    assert combine_votes([tv("design_choice"), tv("not_a_bug")]) == ("not_a_bug", "yes", False)
    assert combine_votes([tv("real_minor"), tv("not_a_bug")]) == ("unsure", "yes", True)
    assert combine_votes([tv("real_minor", "yes"), tv("real_minor", "no")]) == ("real_minor", "unknown", False)
    assert combine_votes([tv("design_choice")]) == ("design_choice", "yes", False)


def test_limit_wait_gives_up_after_budget():
    w = Waiter(poll_minutes=30, max_wait_hours=1, sleep=lambda _: None, log=lambda *_: None)
    w.wait("x")
    w.wait("x")
    with pytest.raises(TimeoutError, match="still blocked"):
        w.wait("x")


# ------------------------------------------------------------------ end to end

def test_auto_with_replay_two_judges_decoys_and_limit_wait(tmp_path):
    rm = _rm()
    ws = _case(tmp_path, rm)
    from rmeval.runner import run_case

    run_case(ws, rm, fake=True)
    _mark(ws, status="reproduced")

    a, b, slept = FakeJudge("fake-a", limit_once=True), FakeJudge("fake-b", decoy_verdict="real_minor"), []
    s = auto(ws, ReplayStub(rm), [a, b], sleep=slept.append, poll_minutes=1, log=lambda *_: None)

    assert slept == [60]  # waited once for the usage limit, then carried on
    key = read_json(ws / "key.json")
    assert [x["units"] for x in key["bugs"]] == [["src/grades.py::is_passing"]]
    assert a.calls.count("key") == 1 and key["excluded"][0]["decided_by"] == "rule"
    assert "match" not in a.calls  # replay on the fix decided the match mechanically
    assert s["known_bugs"]["found"] == 1 and s["known_bugs"]["confirmed_by_replay"] == 1
    # decoys: built from the Proven finding, judged by both judges; b accepted it, so the votes disagree -> unsure
    decoys = read_json(ws / "decoys.json")["items"]
    assert len(decoys) == 1 and decoys[0]["verdict"] == "unsure" and decoys[0]["judges_disagreed"]
    assert s["judge_calibration"]["decoys"] == 1 and s["judge_calibration"]["accepted_as_real"] == 0
    assert s["provenance"]["key_written_after_run"] is True
    assert "confirmed by replay" in (ws / "score.md").read_text(encoding="utf-8")

    again = FakeJudge()
    auto(ws, ReplayStub(rm), [again], sleep=slept.append, log=lambda *_: None)
    assert again.calls == []  # every step is skipped when done


def test_auto_with_baseline_and_strict_triage(tmp_path):
    rm = _rm()
    ws = _case(tmp_path, rm)
    a, b = FakeJudge("fake-a", triage="real_minor"), FakeJudge("fake-b", triage="real_significant")
    base = FakeJudge("baseline-model")
    s = auto(ws, rm, [a, b], fake_run=True, use_replay=False, baseline_call=base, decoys=0,
             sleep=lambda _: None, log=lambda *_: None)

    # baseline ran before the key existed, saw only target files, and its bad line number was dropped
    meta = read_json(ws / "baseline" / "meta.json")
    assert meta["after_key_locked"] is False and meta["dropped_bad_line_numbers"] == 1 and meta["findings"] == 2
    assert all("history" not in p and "FAKE finding" not in p for p in base.prompts)
    bl = s["baseline"]
    assert bl["status"] == "scored" and bl["known_bugs"]["found"] == 1  # its is_passing claim matched B1
    # the baseline's average([]) claim was triaged by both judges: minor + significant -> minor
    bt = read_json(ws / "baseline" / "triage.json")["items"]
    assert [i["verdict"] for i in bt] == ["real_minor"] and bt[0]["decided_by"] == "judges:fake-a+fake-b"
    assert bl["precision_all_findings"]["precision_any_defect"] == 1.0
    assert bl["precision_all_findings"]["precision_worth_fixing"] == 0.5  # 1 known bug of 2 judged findings
    md = (ws / "score.md").read_text(encoding="utf-8")
    assert "Compared with a plain prompt" in md and "Plain prompt" in md


def test_rejudge_archives_and_rejudges(tmp_path):
    rm = _rm()
    ws = _case(tmp_path, rm)
    lenient = FakeJudge("lenient", triage="real_significant", same_bug=False)
    auto(ws, rm, [lenient], fake_run=True, use_replay=False, decoys=0, sleep=lambda _: None, log=lambda *_: None)
    first = read_json(ws / "score.json")
    assert first["other_findings"]["verdicts"] == {"real_significant": 1}

    from rmeval.rejudge import archive_triage

    dest = archive_triage(ws, "stricter judge")
    assert (dest / "triage.json").exists() and not (ws / "triage.json").exists()
    assert gitops.is_committed_and_clean(ws, f"judgments/archive/{dest.name}/triage.json")

    strict = FakeJudge("strict", triage="design_choice")
    auto(ws, rm, [strict], fake_run=True, use_replay=False, decoys=0, sleep=lambda _: None, log=lambda *_: None)
    second = read_json(ws / "score.json")
    assert second["other_findings"]["verdicts"] == {"design_choice": 1}
    assert second["precision_all_findings"]["precision_any_defect"] == 0.0
    assert "key" not in strict.calls and "match" not in strict.calls  # key and matches untouched
    assert all(ok for name, ok, _ in step_status(ws) if name.startswith(("init", "run", "key", "matches", "scored")))


def test_spotcheck_feeds_score(tmp_path):
    rm = _rm()
    ws = _case(tmp_path, rm)
    auto(ws, rm, [FakeJudge()], fake_run=True, use_replay=False, decoys=0, sleep=lambda _: None, log=lambda *_: None)
    spot = read_json(ws / "spotcheck.json")
    assert spot["items"]
    for i in spot["items"]:
        i["person_agrees"] = True
    (ws / "spotcheck.json").write_text(json.dumps(spot), encoding="utf-8")
    s2 = score(ws)
    assert s2["spot_check"]["status"] == "complete" and s2["spot_check"]["agreement"] == 1.0
