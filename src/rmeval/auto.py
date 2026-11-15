"""`rmeval auto`: one command from an initialized case to a scoreboard.

Order (each step skipped if already done, so it can be re-run after any interruption):
run (resume after usage limits) -> baseline (plain prompt) -> draft key -> build key (judge) -> lock key ->
replay (no AI) -> match judges -> decoys -> triage judges (two votes) -> spot-check sample -> score.

The baseline runs BEFORE the key exists, like RepoMedic. When the Claude subscription's usage limit is hit
(by RepoMedic, the baseline or a judge), it waits and retries every `poll_minutes`, up to `max_wait_hours`.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import gitops
from .baseline import run_baseline
from .draft import draft_key
from .judges import build_key, judge_decoys, judge_matches, judge_triage, make_decoys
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


def auto(ws: Path, rm, judges, *, model: str = "sonnet", fake_run: bool = False, use_replay: bool = True,
         baseline_call=None, decoys: int = 8, spot_rate: float = 0.2, poll_minutes: float = 20,
         max_wait_hours: float = 8, sleep=time.sleep, log=print) -> dict:
    judges = judges if isinstance(judges, list) else [judges]
    primary = judges[0]
    waiter = Waiter(poll_minutes, max_wait_hours, sleep, log)

    # 1. RepoMedic run (black box), resuming through usage limits
    if not (ws / "results" / "run.json").exists():
        log("[run] RepoMedic")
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

    # 2. baseline (plain prompt), before the key exists
    if baseline_call is not None and not (ws / "baseline" / "findings.json").exists():
        log("[baseline] plain 'find the bugs' prompt, file by file")
        _with_limit_retry(lambda: run_baseline(ws, baseline_call, model, log=log), waiter)

    # 3. answer key: draft -> judge -> lock (the key judge never sees results)
    if not gitops.is_committed_and_clean(ws, "key.json"):
        if not (ws / "key.draft.json").exists():
            log("[key] draft")
            draft_key(ws, rm.index)
        if not (ws / "key.json").exists():
            log("[key] build (judge sees history only)")
            _with_limit_retry(lambda: build_key(ws, primary, log=log), waiter)
        log("[key] lock")
        lock_key(ws)

    # 4. mechanical evidence
    if use_replay:
        log("[replay] saved experiments on fix commits and latest")
        replay_all(ws, rm, log=log)

    variants = ["repomedic"] + (["baseline"] if (ws / "baseline" / "findings.json").exists() else [])

    # 5. judges
    for v in variants:
        log(f"[judge] matches ({v})")
        _with_limit_retry(lambda v=v: judge_matches(ws, primary, variant=v, log=log), waiter)
    if decoys:
        log("[judge] decoys (calibration)")
        _with_limit_retry(lambda: make_decoys(ws, primary, count=decoys, log=log), waiter)
        _with_limit_retry(lambda: judge_decoys(ws, judges, rm.index, log=log), waiter)
    for v in variants:
        log(f"[judge] triage ({v}, {len(judges)} vote(s))")
        _with_limit_retry(lambda v=v: judge_triage(ws, judges, rm.index, variant=v, log=log), waiter)

    # 6. spot-check sample + score
    log("[score] spot-check sample and scoreboard")
    make_spotcheck(ws, rate=spot_rate)
    try:
        return score(ws)
    except NeedsInput as e:  # shouldn't happen after the judges, but never fake a decision
        raise RuntimeError(f"scoring still needs input: {e}") from e
