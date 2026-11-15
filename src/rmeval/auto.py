"""`rmeval auto`: one command from an initialized case to a scoreboard.

Order (each step skipped if already done, so it can be re-run after any interruption):
run (resume after usage limits) -> draft key -> build key (judge) -> lock key -> replay (no AI) ->
judge matches -> judge triage -> spot-check sample -> score.

When the Claude subscription's usage limit is hit (by RepoMedic or by a judge), it waits and retries,
checking every `poll_minutes`, up to `max_wait_hours`.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import gitops
from .draft import draft_key
from .judges import build_key, judge_matches, judge_triage
from .key import lock_key
from .llm import LimitReached
from .replay import replay_all
from .runner import run_case
from .score import NeedsInput, score
from .spotcheck import make_spotcheck
from .workspace import read_json


class Waiter:
    def __init__(self, poll_minutes: float, max_wait_hours: float, sleep=time.sleep, log=print):
        self.poll_s = poll_minutes * 60
        self.budget_s = max_wait_hours * 3600
        self.waited = 0.0
        self.sleep, self.log = sleep, log

    def wait(self, why: str) -> None:
        if self.waited + self.poll_s > self.budget_s:
            raise TimeoutError(f"still blocked after waiting {self.waited / 3600:.1f}h: {why}")
        self.log(f"  waiting {self.poll_s / 60:.0f} min (usage limit): {why}")
        self.sleep(self.poll_s)
        self.waited += self.poll_s


def _with_limit_retry(fn, waiter: Waiter):
    while True:
        try:
            return fn()
        except LimitReached as e:
            waiter.wait(str(e))


def auto(ws: Path, rm, judge, *, model: str = "sonnet", fake_run: bool = False, use_replay: bool = True,
         spot_rate: float = 0.2, poll_minutes: float = 20, max_wait_hours: float = 8, sleep=time.sleep, log=print) -> dict:
    waiter = Waiter(poll_minutes, max_wait_hours, sleep, log)

    # 1. run (black box), resuming through usage limits
    if not (ws / "results" / "run.json").exists():
        log("[1/7] RepoMedic run")
        resume = None
        log_path = ws / "run_log.json"
        if log_path.exists():
            unfinished = [a for a in read_json(log_path)["attempts"] if a.get("status") != "completed"]
            resume = unfinished[-1]["run_id"] if unfinished else None
        while True:
            out = run_case(ws, rm, model=model, resume=resume, fake=fake_run)
            if out["saved"]:
                break
            resume = out["run_id"]
            waiter.wait(out.get("detail") or out["status"])

    # 2-4. answer key: draft -> judge -> lock (judge never sees results)
    if not gitops.is_committed_and_clean(ws, "key.json"):
        if not (ws / "key.draft.json").exists():
            log("[2/7] draft key")
            draft_key(ws, rm.index)
        if not (ws / "key.json").exists():
            log("[3/7] build key (judge sees history only)")
            _with_limit_retry(lambda: build_key(ws, judge, log=log), waiter)
        log("[4/7] lock key")
        lock_key(ws)

    # 5. mechanical evidence
    if use_replay:
        log("[5/7] replay saved experiments (fix commits, latest)")
        replay_all(ws, rm, log=log)

    # 6. judges
    log("[6/7] judge matches and triage")
    _with_limit_retry(lambda: judge_matches(ws, judge, log=log), waiter)
    _with_limit_retry(lambda: judge_triage(ws, judge, rm.index, log=log), waiter)

    # 7. spot-check sample + score
    log("[7/7] spot-check sample and score")
    make_spotcheck(ws, rate=spot_rate)
    try:
        return score(ws)
    except NeedsInput as e:  # shouldn't happen after the judges, but never fake a decision
        raise RuntimeError(f"scoring still needs input: {e}") from e
