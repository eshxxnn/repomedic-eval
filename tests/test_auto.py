"""Unattended pipeline: judges, replay evidence, spot-check, usage-limit waits. No real AI calls."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rmeval import gitops
from rmeval.auto import auto
from rmeval.blackbox import BlackBoxError, RepoMedic
from rmeval.llm import LimitReached
from rmeval.workspace import create, read_json, step_status

from test_rmeval import make_upstream


class FakeJudge:
    """Answers by schema. Counts calls; optionally raises the usage limit once."""

    def __init__(self, limit_once: bool = False):
        self.calls: list[str] = []
        self.limit_once = limit_once

    def describe(self):
        return {"kind": "fake", "model": "fake-judge"}

    def __call__(self, system, user, schema):
        props = schema["properties"]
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
            return {"same_bug": True, "reasoning": "same boundary"}
        if "verdict" in props:
            self.calls.append("triage")
            return {"verdict": "not_a_bug", "reasoning": "intended"}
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


def _mark_executed(ws: Path) -> None:
    """The fake provider doesn't verify; pretend its finding was executed so replay applies."""
    for f in read_json(ws / "results" / "findings.json"):
        v = ws / "results" / "verifications" / f["finding_id"] / "verdict.json"
        v.parent.mkdir(parents=True, exist_ok=True)
        v.write_text(json.dumps({"executed": True, "verdict": "reproduced"}), encoding="utf-8")
    gitops.ws_commit(ws, "test: mark executed", ["results"])


def test_auto_end_to_end_with_replay_and_limit_wait(tmp_path):
    rm = _rm()
    ws = tmp_path / "ws"
    create(ws, str(make_upstream(tmp_path)), "v1.0.0", "v1.0.1", "demo", rm.index)
    from rmeval.runner import run_case

    run_case(ws, rm, fake=True)
    _mark_executed(ws)

    judge, stub, slept = FakeJudge(limit_once=True), ReplayStub(rm), []
    s = auto(ws, stub, judge, sleep=slept.append, poll_minutes=1, log=lambda *_: None)

    assert slept == [60]  # waited once for the usage limit, then carried on
    key = read_json(ws / "key.json")
    assert [b["units"] for b in key["bugs"]] == [["src/grades.py::is_passing"]] and len(key["excluded"]) == 1
    assert key["generated_by"].startswith("rmeval build-key (judge:fake-judge)")
    # the key-judge saw only the commit that touched a release function; the docs commit was excluded by rule
    assert judge.calls.count("key") == 1 and key["excluded"][0]["decided_by"] == "rule"
    # replay on the fix decided the match mechanically: no match judge call
    assert "match" not in judge.calls
    m = read_json(ws / "matches.json")["pairs"]
    assert m[0]["decided_by"] == "replay" and m[0]["same_bug"] is True
    assert s["known_bugs"]["found"] == 1 and s["known_bugs"]["confirmed_by_replay"] == 1
    assert s["provenance"]["key_written_after_run"] is True
    assert (ws / "judgments" / "key").is_dir() and (ws / "spotcheck.json").exists()
    assert gitops.is_committed_and_clean(ws, "score.md") and gitops.is_committed_and_clean(ws, "key.json")
    assert "confirmed by replay" in (ws / "score.md").read_text(encoding="utf-8")

    # running auto again is a no-op apart from re-scoring (every step is skipped when done)
    again = FakeJudge()
    auto(ws, ReplayStub(rm), again, sleep=slept.append, log=lambda *_: None)
    assert again.calls == []


def test_auto_without_replay_uses_judges_and_spotcheck_feeds_score(tmp_path):
    rm = _rm()
    ws = tmp_path / "ws"
    create(ws, str(make_upstream(tmp_path)), "v1.0.0", "v1.0.1", "demo", rm.index)
    judge = FakeJudge()
    s = auto(ws, rm, judge, fake_run=True, use_replay=False, sleep=lambda _: None, log=lambda *_: None)
    assert judge.calls.count("match") == 1 and s["known_bugs"]["found"] == 1
    assert s["decisions_by"] == {"judge:fake-judge": 1}
    assert s["provenance"]["fake_run"] is True

    from rmeval.score import score

    spot = read_json(ws / "spotcheck.json")
    assert spot["items"]  # key + match decisions were sampled
    for i in spot["items"]:
        i["person_agrees"] = True
    (ws / "spotcheck.json").write_text(json.dumps(spot), encoding="utf-8")
    s2 = score(ws)
    assert s2["spot_check"]["status"] == "complete" and s2["spot_check"]["agreement"] == 1.0
    assert all(ok for name, ok, _ in step_status(ws) if not name.startswith("replay"))


def test_limit_wait_gives_up_after_budget(tmp_path):
    from rmeval.auto import Waiter

    w = Waiter(poll_minutes=30, max_wait_hours=1, sleep=lambda _: None, log=lambda *_: None)
    w.wait("x")
    w.wait("x")
    with pytest.raises(TimeoutError, match="still blocked"):
        w.wait("x")
