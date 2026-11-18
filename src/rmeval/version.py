"""Eval version and frozen rules.

Rules are fixed BEFORE results are seen. Any change to how RepoMedic is scored (rules, prompts, schemas, judge
models, thresholds) changes the eval version or the judge version, and scores are only compared within one.
"""

from __future__ import annotations

import hashlib
import json

EVAL_VERSION = "2.0"

# thresholds, frozen with the version
CALIBRATION_PER_KIND = 12  # max calibration items of each kind per case
AUDIT_REPEATS = 3  # re-runs of every Proven experiment on the scanned release
REVIEW_RANDOM_RATE = 0.1  # share of judge REJECTIONS sampled for the person (every judge credit is reviewed)
BASELINE_SAMPLE = 30  # baseline findings judged for precision (known-bug matching stays exhaustive)
SPECIFICITY_MIN_TRIGGER = 8  # characters
SPECIFICITY_MIN_BEHAVIOR = 1  # '0' or 'None' are concrete; placeholders are rejected separately


def judge_version(prompts: dict[str, str], models: list[str]) -> str:
    """A short hash of every prompt/schema and the judge models. Two scores with different judge versions were
    produced by different judges and must not be compared as if they weren't."""
    blob = json.dumps({"eval": EVAL_VERSION, "prompts": prompts, "models": models}, sort_keys=True)
    return f"{EVAL_VERSION}+{hashlib.sha256(blob.encode()).hexdigest()[:10]}"


RULES_V2 = """# Evaluation rules: {name}

Written **before** RepoMedic runs and committed, so they can't be bent to fit the results.
Eval version: **{eval_version}**. Split: **{split}**. RepoMedic runs for this case: **{runs}** (every run counts).

- Repository: {repo}
- Scanned release ("before"): `{before_ref}` ({before_sha})
- Known bugs come from: non-merge commits after `{before_ref}` up to and including `{until_ref}` ({until_sha})

## Stance
rmeval is RepoMedic's opponent, not its coach. RepoMedic earns credit only with evidence. Anything missing,
vague, unsure or disputed counts against it.

## What counts as a known bug
A commit in that range whose message, linked issue or changelog says it **fixes a bug**, AND whose fix
changes logic **inside a function that already existed** in the scanned release. A commit may fix several bugs;
each is listed separately. Functions are identified with rmeval's own inventory (`units.json`), never RepoMedic's.

Excluded (listed in `key.json` with the reason, never silently dropped): docs and comments, typos in strings, new
features, refactors, performance-only changes, config/build/CI/packaging files, dependency bumps, test-only or
flaky-test fixes, and fixes whose bug needs several files together to be understood.

## The key
- Written **after** the run, from history only, by two independent key judges. A commit both call a bug fix is a
  known bug; a commit they disagree on is a **disputed** known bug (kept, so it counts as a miss if not found) and
  goes to the person's key review.
- A person reviews the key before it is locked, without looking at the results. Until then, the scoreboard says
  **key not reviewed**.
- Locked with a commit before any comparison. Nobody changes RepoMedic between the run and the scoring.

## When a finding earns credit
1. **Specific:** it names a concrete trigger and a concrete wrong behavior. Otherwise it is noise.
2. **The claim is true:** decided by RepoMedic's own sandbox observation only if that proof passes rmeval's audit;
   otherwise by claim judges, who must all answer "yes". "No" or "can't tell" earns nothing.
3. **It is a defect:** prosecutor judges (told to look for why it is NOT a real, worth-fixing defect) must all call
   it real. Severity is the mildest vote.
4. **Mechanical evidence beats judges:** an experiment that fails just before a maintainers' fix and passes just
   after it proves both truth and defect; a behavior that changed later counts only if the commit that changed it
   (found by bisection) is judged to be a bug fix.
5. **Unique:** findings with the same root cause count once; the rest are noise.

## What counts as finding a known bug
A specific, not-disproven finding where the bug is, plus either: its experiment fails on the fix commit's parent
and passes on the fix commit (differential replay), or strict match judges all agree it names the same root cause
and the same trigger. Being in the right function with a different cause is a miss.

## RepoMedic's own claims are audited
Every Proven finding's experiment is re-run several times on the scanned release (it must fail the same way each
time), and, where possible, re-run with the function's body removed (it must then stop showing the bug, or it was
not testing that function). It must not patch or mock the code under test. A failed audit is a **false Proven**,
which counts twice against precision.

## Judges are calibrated and their leniency is charged to RepoMedic
Planted false claims (behavior the sandbox showed does not happen), true-but-intended behavior (control probes)
and confirmed known bugs are judged exactly like findings. The upper confidence bound of the false-acceptance rate
is subtracted from judge-credited findings.

## Scoreboard
Failures first: misses with reasons, false alarms, false Proven labels, flaky proofs, uncredited findings. Then
known-bug recall and precision with 95% intervals, against the best baseline (plain prompt, budget-matched plain
prompt, agentic Claude Code), with cost. Holdout cases show summary numbers only.
"""
