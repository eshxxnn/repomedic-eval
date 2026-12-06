"""`rmeval auto`: one command from an initialized case to a scoreboard, under eval v2.

Order (each step skipped when already done, so it can be re-run after any interruption):
  every declared RepoMedic run (resumed through usage limits)
  -> baselines (plain, budget-matched, agentic), all before the key exists
  -> key (blind judges, or mechanical for synthetic cases) -> PERSON'S KEY REVIEW -> lock
  -> memory probe -> replays (differential, proof audit, latest, bisect; Docker, no AI)
  -> assessment of every variant (gate, match, fixed-later, claim, defect, duplicates)
  -> calibration -> sample for the person's blind review -> score (+ ledger)

The key review is a person's job, so by default `auto` stops there and says what to do; `--allow-unreviewed-key`
carries on and the scoreboard says the key was never reviewed.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import gitops
from .assess import assess_variant, calibrate
from .baseline import run_agent_baseline, run_baseline, run_matched_baseline
from .draft import draft_key
from .judges import build_key, memory_probe
from .key import is_locked, lock_key, promote_preregistered
from .llm import LimitReached
from .replay import replay_all
from .review import make_sample
from .runner import next_run_index, run_case
from .score import NeedsInput, score
from .workspace import PREREGISTERED, load_case, read_json, variant_names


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


def _retry(fn, waiter: Waiter):
    while True:
        try:
            return fn()
        except LimitReached as e:
            waiter.wait(str(e))


def auto(ws: Path, rm, judges, *, model: str = "sonnet", fake_run: bool = False, use_replay: bool = True,
         baseline_call=None, baselines: tuple[str, ...] = (), agent_runner=None,
         probe_call=None, calibration: bool = True, allow_unreviewed_key: bool = False, replay_rm=None,
         poll_minutes: float = 20, max_wait_hours: float = 8, sleep=time.sleep, log=print) -> dict:
    judges = judges if isinstance(judges, list) else [judges]
    waiter = Waiter(poll_minutes, max_wait_hours, sleep, log)
    case = load_case(ws)

    # 1. every declared RepoMedic run, before anything else
    while (i := next_run_index(ws)) is not None:
        log(f"[run {i}/{case.runs}] RepoMedic")
        resume = None
        if (ws / "run_log.json").exists():
            att = read_json(ws / "run_log.json")["attempts"]
            done = {a["run_id"] for a in att if a.get("status") == "completed"}
            open_ = [a for a in att if a.get("status") != "completed" and a["run_id"] not in done
                     and a.get("run_index", 1) == i]
            resume = open_[-1]["run_id"] if open_ else None
        while True:
            out = run_case(ws, rm, model=model, resume=resume, fake=fake_run)
            if out["saved"]:
                break
            resume = out["run_id"]
            waiter.wait(out.get("detail") or out["status"])

    # 2. baselines, before the key exists
    if baseline_call is not None:
        if "baseline" in baselines and not (ws / "baseline" / "findings.json").exists():
            log("[baseline] plain prompt, file by file")
            _retry(lambda: run_baseline(ws, baseline_call, model, log=log), waiter)
        if "baseline-matched" in baselines and not (ws / "baseline-matched" / "findings.json").exists():
            log("[baseline-matched] plain prompt, one call per function")
            _retry(lambda: run_matched_baseline(ws, baseline_call, model, log=log), waiter)
    if "baseline-agent" in baselines and not (ws / "baseline-agent" / "findings.json").exists() \
            and not (ws / "baseline-agent" / "meta.json").exists():
        log("[baseline-agent] Claude Code with read-only tools on a copy of the release")
        _retry(lambda: run_agent_baseline(ws, model, log=log, runner=agent_runner), waiter)

    # 3. key: blind judges (or mechanical) -> person's review -> lock
    if not is_locked(ws):
        if case.kind == "synthetic":
            if not (ws / "key.json").exists():
                from .synthetic import synthetic_key

                log("[key] mechanical, from the sealed mutation list")
                synthetic_key(ws)
        else:
            if not (ws / "key.json").exists() and (ws / PREREGISTERED).exists():
                log("[key] pre-registered key (locked in another case before these runs) becomes key.json")
                promote_preregistered(ws)
            if not (ws / "key.draft.json").exists() and not (ws / "key.json").exists():
                log("[key] draft")
                draft_key(ws)
            if not (ws / "key.json").exists():
                log("[key] build (two blind judges, history only)")
                _retry(lambda: build_key(ws, judges, log=log), waiter)
        key = read_json(ws / "key.json")
        if not key.get("reviewed_by_person") and not allow_unreviewed_key:
            log("[key] STOP: a person must review the key before it is locked. Run `rmeval review-key` and then "
                "`rmeval auto` again (or pass --allow-unreviewed-key).")
            return {"status": "needs_key_review"}
        log("[key] lock")
        lock_key(ws, allow_unreviewed=allow_unreviewed_key)

    # 4. contamination check
    if case.kind == "history" and probe_call is not None and not (ws / "memory_probe.json").exists():
        log("[memory] what does the model remember about these fixes, without code?")
        _retry(lambda: memory_probe(ws, probe_call, judges, log=log), waiter)
        gitops.ws_commit(ws, "[rmeval] memory probe", ["memory_probe.json", "judgments"])

    # 5. mechanical evidence
    if use_replay:
        for i in range(1, case.runs + 1):
            log(f"[replay run {i}] differential fix replays, proof audit, latest, bisect")
            replay_all(ws, replay_rm(i) if replay_rm else rm, run=i, log=log)

    # 6. assessment, 7. calibration
    for name in variant_names(ws):
        log(f"[assess] {name}")
        _retry(lambda name=name: assess_variant(ws, name, judges, log=log), waiter)
    if calibration:
        log("[calibrate] planted items, judged exactly like findings")
        _retry(lambda: calibrate(ws, judges, log=log), waiter)

    # 8. review sample + score
    make_sample(ws)
    try:
        s = score(ws)
    except NeedsInput as e:
        raise RuntimeError(f"scoring still needs input: {e}") from e
    return {"status": "scored", **s}
