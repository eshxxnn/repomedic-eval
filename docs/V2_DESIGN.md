# rmeval v2: an adversarial evaluation of RepoMedic

Status: implemented (2026-11-17), eval version 2.0. Phase 1-3 items are all built; see README for usage.

## Purpose

rmeval exists to give an **honest, hard-to-please** measure of RepoMedic's bug finding on any repository. A
generous eval is worse than none: it hides weaknesses, rewards the wrong changes and makes the project look better
than it is. rmeval is RepoMedic's opponent, not its coach.

It is general: nothing in it is tuned to a particular repository, language or set of bugs. The first case run on it
(signalrcore 1.0.2) is used below only as evidence of where v1 is weak.

## The stance: rules every part of rmeval follows

1. **RepoMedic must earn every credit.** A finding is credited only with evidence. Missing evidence, an "unsure",
   a judge disagreement, a vague claim or a broken experiment all count **against** RepoMedic, never as neutral.
2. **Check its claims instead of trusting them.**
   - Labels: re-run its proofs and test whether its "Proven" labels are true.
   - Coverage: count functions with rmeval's own independent inventory, not RepoMedic's.
   - Experiments: check that each experiment really exercises the code it claims to.
3. **When in doubt, judge harshly.**
   - Judges argue the case against the finding.
   - A finding is real only if **every** vote says real; one "not real" is enough to deny credit.
   - The judges' own error rate is measured and charged against RepoMedic's score, not in its favor.
4. **Compare against the strongest cheap alternative, not a strawman.** If a plain Claude Code session, asked to
   find the bugs in a repository, does as well as RepoMedic, the eval must show that.
5. **Rules are fixed before results are seen.**
   - Rules and thresholds can't change after looking at a score.
   - Any change to the eval applies to every case, past and future.
   - Changing a rule bumps the **eval version**, and scores are compared only within one eval version.
6. **No tuning on the test.** Holdout cases are never inspected for misses. A case that has been used to tune
   RepoMedic becomes a `dev` case for good.
7. **Report RepoMedic's failures first.** The scoreboard leads with misses, false alarms, broken proofs and
   unsupported labels. It shows the most conservative numbers, with intervals. No single flattering percentage.

## How v1 breaks these rules

### Leniency built into the scoring

**L1. "Unsure" is left out of the precision instead of counted against RepoMedic** (`score.py`: real ÷ judged).
A finding the judges couldn't agree on helps RepoMedic, because it shrinks the denominator.
→ Unsure counts as **not credited**. Precision is credited ÷ **all** findings.

**L2. Disagreeing votes make the finding "unsure".** That gives the same benefit as L1.
→ Unanimity is required for "real". Any "not real" vote denies credit, and so does any vote below a fixed severity
for "worth fixing".

**L3. Vague findings can still be credited.** A finding with no concrete trigger, or a claim that would apply to
almost any code, can match a known bug when the judge reads it generously.
→ A **specificity gate** runs before anything else. A finding must name a concrete trigger (an input or call
sequence) and a concrete wrong behavior. If not, it's uncredited and counted as noise.

**L4. Credit for being near the bug.** The match judge sees the known bug plus the finding and asks "same bug?".
A finding in the right function with a different cause can still get through.
→ A match needs **mechanical evidence**: differential replay (L5). Without an executed experiment, a strict match
judge must name the shared root cause **and** the shared trigger. A finding merely in the same function is a miss,
and the report says "wrong cause in the right place".

**L5. Replay matches aren't differential** (`replay.py` only replays on the fix commit's tree). That tree includes
every earlier commit, so another fix or a refactor can make the experiment pass.
→ Replay on the fix commit's **parent** and on the fix. It matches only if the experiment fails on the parent and
passes on the fix.

**L6. "Fixed in the latest code" is credited as a real bug.** A redesign or a changed default can flip the result.
→ **Bisect** to the commit that flipped it. Credit it only if the key judge, seeing that commit alone, says it's a
bug fix. Otherwise it gives no credit.

**L7. Proven\* counts toward "found".** PROVEN\* is RepoMedic's provisional label for a weak oracle check
(DECISIONS D60).
→ Don't treat RepoMedic's labels as evidence at all (L8). Report Proven\* separately, with its own audited
error rate.

### Not checking RepoMedic's own claims

**L8. Labels aren't audited.** "Proven" is RepoMedic's word. The eval reports it, but never checks that it's true.
→ A **proof audit** of every Proven finding, all mechanical:
- re-run the experiment several times on the scanned release; it must fail the same way every time, otherwise it's
  flaky;
- re-run it on a tree where the target function is replaced by a stub that does the right thing; the experiment
  must pass there, otherwise it doesn't test the function;
- check the experiment calls the function under test and doesn't patch or replace it.

Report the **false-Proven rate**. A wrong Proven label counts double against RepoMedic, because it's a confident
false claim.

**L9. RepoMedic sets the scale it's scored on.** Inventory, coverage and the key's function mapping all come from
`repomedic index`. If RepoMedic's inventory misses functions, they disappear from both the coverage count and the
key.
→ rmeval gets its **own inventory**, built with a separate parser setup and never with RepoMedic's code. Coverage
is measured against rmeval's count. A known bug in a function RepoMedic never listed is a miss, with the reason
"not inventoried".

**L10. Duplicates add to the count.** Several findings with one root cause count as several real defects.
→ Group findings by root cause and credit each **unique** defect once. Duplicates beyond the first count as noise
in the precision.

### Lenient or unreliable judges

**L11. Judges grade the code, not the claim.** In the first case they accepted 4 of 8 planted false claims.
→ **Claim first, mechanically wherever possible:**
- **Executed finding:** the sandbox observation decides whether the claim is true, with no judge. If the
  experiment never ran, the claim is unverified.
- **Unexecuted finding:** a judge with the claim and the code asks only "does this trigger produce this behavior?"
  Anything except a clear "yes" is uncredited.

The defect-and-severity question comes only after the claim is established.

**L12. Weak calibration.** The decoys came from swapping expected and actual. Some came out as nonsense, and none
test whether the judges accept true claims.
→ A **calibration set** built mechanically where possible:
- false claims the sandbox showed don't happen;
- true but intended behavior (from docstrings and tests);
- known bugs already confirmed by differential replay, as positive controls.

The measured rate of accepting false claims is **subtracted** from the judged precision, and its upper confidence
bound is used, so judge leniency lowers RepoMedic's score.

**L13. The two votes are closely correlated.** Two models from the same family rarely disagree, and other
providers cost money.
→ Rely on mechanical evidence first. Judges vote separately with prosecutor prompts ("find the reason this isn't a
real, worth-fixing defect"). The human review (L19) anchors the rest.

**L14. Model aliases drift** (`--model sonnet`).
→ Record the resolved model ID on every call. Pin the judge configuration into the eval version (rule 5).

### Too weak to show progress, or the lack of it

**L15. Too few bugs.** One case with 10 known bugs can't show anything smaller than a change of around 30 points.
→ A **suite** of 8–12 cases across languages and repo sizes, with roughly 100 known bugs:
- pooled numbers with Wilson intervals;
- version comparisons done **bug by bug**: which bugs one version found that the other didn't, and the reverse;
- a "regressions" list: bugs the previous version found and this one missed.

**L16. No held-back set.**
→ The manifest marks each case `dev` or `holdout`:
- holdout cases run only at milestones and show summary numbers only;
- once a holdout case's misses are inspected, it becomes `dev` for good;
- cases are rotated in from fresh repos.

**L17. Run-to-run randomness is unmeasured.**
→ The number of runs per case (k ≥ 2) is decided in advance. Every run counts. The score reports the **worst**
run alongside the mean.

**L18. Cost is ignored.**
→ Record the calls, tokens and time of every run. Report **cost per credited, worth-fixing defect**.

**L19. No human check has actually happened.** The spot-check is raw JSON, and nobody has filled it in.
→ A **blind review tool** (`rmeval review`):
- the reviewer gives their own verdict first, then sees the judges' verdict;
- the sample includes every disagreement and every finding that was credited as significant;
- a key review comes before scoring;
- agreement is reported with a chance-corrected statistic (Cohen's kappa).

If the review is incomplete, the scoreboard says **"unreviewed"** at the top.

**L20. The plain-prompt comparison is a strawman.** It's one call per file, while RepoMedic gets far more
calls, and it reports rows that RepoMedic wins by construction ("proven by running code 34 vs 0").
→ Three baselines, all scored by the exact same rules:
- **plain prompt** per file;
- **plain prompt, budget-matched** to RepoMedic's calls and tokens;
- **agentic**: Claude Code (`claude -p` with read-only tools) pointed at the repo and asked to find the bugs.

RepoMedic must beat the **best** of them on credited defects per unit of cost, or the scoreboard says it doesn't.
Remove the rows that are true by construction.

**L21. Recall comes only from bugs that were fixed.** That's few per repo, and skewed toward bugs someone noticed.
→ Add **synthetic bugs**: realistic mutations injected into clean code, with exact ground truth and no chance of
memorization. They're reported as a second recall number, never mixed with real-bug recall.

**L22. Contamination.** The model may remember public fixes.
→ Run a **memory probe** per case (recall the fixes with no code). Cases the model clearly remembers are flagged,
and suite numbers are reported with and without them. Prefer fixes from after the model's training cutoff.

**L23. Single-bug key and single-vote key.** Commits that fix several bugs are merged, and one judge writes the key.
→ Multiple bugs per commit, two key votes and a human key review before lock. If the key is wrong, everything
built on it is wrong.

## v2 pipeline

```
suite manifest (eval version, dev/holdout, k, budgets)  — fixed before any run
      │
per case: independent inventory ─► RepoMedic run ×k ─► baselines (plain, budget-matched, agentic)
      │
      ├─► key: 2 votes + human review ─► lock
      ▼
for each finding (RepoMedic and baselines alike):
  specificity gate ─► claim check (sandbox first) ─► proof audit (RepoMedic's Proven labels)
     ─► match (differential replay; strict judge only if unexecuted)
     ─► defect? severity? (unanimous prosecutor votes) ─► group duplicates
      │
calibration set ─► leniency correction       blind human review ─► kappa / "unreviewed" banner
      │
ledger (append-only) ─► scoreboard (failures first, conservative numbers, intervals) ─► compare A B
```

## Scoreboard: what it leads with

1. **Failures:** missed known bugs with reasons, false alarms, false-Proven labels, flaky proofs, uncredited
   findings (vague, unverified, unsure).
2. **Credited known-bug recall** (pooled, interval, against the previous version: gained and lost bugs).
3. **Credited precision**: credited unique defects ÷ all findings, with the judge leniency charged against it.
4. **Worth-fixing precision**, computed the same way.
5. **Against the best baseline**: credited defects, false alarms and cost.
6. Synthetic-bug recall and contamination flags.
7. Cost per credited worth-fixing defect, and the worst run.

## Phases

**Phase 1: make the scoring tough.** Rescoring existing cases is enough. No new scans.
- L1–L7: no credit without evidence; differential replay; bisect;
- L9: independent inventory;
- L10: duplicates;
- L11–L12: claim-first checking and calibration;
- L14: pinning;
- the eval version and a failures-first scoreboard.

It worked if: the calibration set's false claims are almost never credited, positive controls still are, and every
credited finding can be traced to evidence.

**Phase 2: audit RepoMedic and get a real human check.**
- L8: proof audit;
- L19: review tool and key review;
- L23: multi-bug key, two votes;
- L20: the agentic and budget-matched baselines.

**Phase 3: enough power and breadth to track progress honestly.**
- L15–L18: suite, holdout, k runs, cost, ledger, `compare`;
- L21: synthetic bugs;
- L22: memory probes.

## Decisions for the owner

1. **Where results live:** a separate private repo (`repomedic-eval-results`), or local only.
2. **Synthetic bugs** as a second recall number: yes or no.
3. **Human time:** about 10 minutes of key review and 15 minutes of blind review per case.
4. **Usage budget:** k runs per case, suite size, and the agentic baseline. These all spend subscription usage, so a
   full suite pass takes several days of usage limits.
