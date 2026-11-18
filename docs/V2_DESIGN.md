# rmeval v2: flaws in v1 and the upgrade design

Status: proposed (2026-11-17). Nothing here is built yet.

## Goal

The eval exists to track progress on RepoMedic's bug finding. A good score should:
- **go up only when RepoMedic actually gets better**, and not because a judge was lenient, a run got lucky, or the
  model remembered the fix;
- **be sensitive enough** to show a real improvement of a modest size;
- **cost little effort to run**, so it actually gets run on every meaningful RepoMedic change.

The v1 harness gets the *order of events* right: the key is written after the run, it is locked, everything is
committed, and RepoMedic is treated as a black box. It falls short on validity, statistical power and cost. The first
real case (signalrcore 1.0.2) showed this.

## What signalrcore taught us

| Observation | Number |
|---|---|
| Known bugs found | 8 of 10 (95% interval about 49–94%) |
| Judges accepted planted false claims (decoys) | **4 of 8** |
| Precision, any real defect (RepoMedic / plain prompt) | 100% / 92%: no real spread between the two |
| Sonnet and Opus triage votes disagreed | 4 of 46 |
| Findings "fixed" when replayed on the latest code | 28 of 56 replays |
| Human spot-check done | 0 of 30 |

## Flaws, ranked by how much they distort the score

### A. The ground truth can be wrong

**F1. Replay-matching isn't differential (confirmed in `replay.py`).** A finding is matched to a known bug when its
experiment passes on the fix commit's tree. That tree also contains every commit between the release and the fix, so
an *earlier* fix, or an unrelated refactor, can flip the result. A replay "match" is supposed to be proof, so a false
one is the worst kind of error.
→ Replay against the fix commit's **parent** *and* the fix commit. It's the same bug only if the finding is
`still_buggy` at the parent and `fixed` at the fix.

**F2. "Fixed in latest" is treated as proof of a real bug.** "Latest" is many releases later. A behavior can change
because of a redesign, an API change or a new default, not only because of a bug fix. 28 findings count as real on
this evidence.
→ **Bisect** to the commit that flipped the behavior (about log₂ n replays on exported trees). Then ask the key judge
whether *that commit* was a bug fix. The result reads "fixed later by commit X, which fixed a bug". Without a
bisected commit, it's only a hint and doesn't count as proof.

**F3. The key comes from one vote by one model, and no person checks it.** Every number depends on the key. It's
small: 10 bugs plus 13 rule-excluded commits for signalrcore.
→ Key judge gets two votes. **Before scoring, a person reviews the key**, which takes about 10 minutes for this size.
This is the most valuable human time in the whole eval. The reviewer looks only at the key, never the results.

**F4. One bug per fix commit.** A commit that fixes two bugs counts as one, and recall loses a bug.
→ Allow the key to list several bugs per commit, each with its own functions and wrong behavior.

### B. The judges are too lenient, and we measure that badly

**F5. Judges grade the code, not the claim.** 4 of 8 decoys were accepted. When a judge sees a real problem near a
false claim, it says "real".
→ **Claim first.** Triage becomes two separate questions:
1. *Is the claim true?* Does the stated trigger produce the stated behavior?
   - For findings RepoMedic **executed** (most of them), the sandbox has already **observed** the answer. Use that
     result and ask no judge.
   - Only unexecuted findings go to a judge, and that judge sees only the claim and the code, then answers
     yes / no / can't tell.
2. *Given that it's true, is it a defect, and how severe?* This is the only question left to the triage judges.

**F6. The decoys themselves are flawed.** Swapping expected and actual produced sentences that describe correct
behavior as if it were a bug ("lock is released … so later calls work normally"). Some decoys are easy to spot, and
others are ambiguous. Also, decoys only test whether judges reject false claims, never whether they accept true ones.
→ A **calibration set** with three kinds of items, built mechanically where possible:
- **false claims:** the exact trigger, but a stated "actual" that the sandbox showed does *not* happen;
- **true but harmless:** observed behavior that is plainly intended (from docstrings and tests), to check severity;
- **positive controls:** findings already confirmed by differential replay as known bugs.

The scoreboard reports the false-accept rate *and* the true-accept rate, and uses them to correct the judged
precision.

**F7. The two votes aren't independent.** Sonnet and Opus disagreed on only 4 of 46 findings. They are the same model
family, and other providers cost money, so they're off the table.
→ Rely less on judges (the F5 claim check), and make the two votes *argue*:
- one judge prosecutes and one defends, each with its own prompt;
- they keep the rule that both must agree on real versus not real.

The human check (F18) is what anchors the judged numbers.

**F8. Model aliases drift.** `--model sonnet` points at whatever the newest Sonnet is, so scores from different
months aren't comparable.
→ Record the resolved model ID on every call. Hash the judge configuration (prompts, schemas, models) into a
**judge version**. Only compare scores that used the same judge version, and say so whenever they didn't.

### C. Too little statistical power to track progress

**F9. One case with 10 known bugs.** The 95% interval on 8 of 10 is about 49–94%. Only a change of around 30 points
or more would be visible. We need **about 80–120 known bugs** to see a 10–15 point improvement.
→ Build a **suite** of about 8–12 cases. Report pooled numbers with Wilson intervals. When comparing two RepoMedic
versions, compare them **bug by bug**: which bugs A found and B didn't, and the reverse. That's far more sensitive
than comparing two percentages.

**F10. There's no held-back set.** signalrcore is now a practice case, and nothing enforces that.
→ Each case in the suite manifest gets a split: `dev` or `holdout`.
- `dev` cases are open: you can look at misses and tune RepoMedic.
- `holdout` cases run only at milestones, and only the summary numbers are shown.

**F11. Run-to-run randomness isn't measured.** One run per case stops cherry-picking, but it doesn't tell us how much
two honest runs differ.
→ Decide the number of runs per case (k) *before* running. Every run counts, and the scoreboard reports the mean and
the spread. k=2 is enough to see how much results vary.

**F12. There's no record over time.** Nothing compares RepoMedic commit A with commit B on the same cases.
→ An **append-only ledger**, one line per (case, RepoMedic commit, run, judge version). Add `rmeval compare A B` for
the per-bug comparison and the change in precision.

**F13. Cost isn't measured.** RepoMedic makes many more calls than the plain prompt, so we can't say whether it is
better or only more expensive.
→ Record the calls, tokens and time of every run, from `claude -p` JSON usage. Report **cost per worth-fixing
finding**.

**F14. Recall is measured only on bugs that were fixed.** That's few bugs per repo, and they're skewed toward bugs
that someone noticed.
→ Add **synthetic bugs** as a second, separately reported recall number:
- inject realistic mutations into a clean release: off-by-one, a flipped comparison, a dropped None check, a
  swapped argument, a missing `await` or lock;
- many per repo, with exact ground truth, and the model can't have seen them before.

It never replaces the fixed-bug number, because synthetic bugs are easier and look different from real ones.

### D. Contamination

**F15. The model may remember the fixes.** signalrcore is public, and its fixes may predate the model's training
cutoff.
→ Run a **memory probe** per case: with no code, ask the model what bugs were fixed in version X, and give it the
start of a fix diff to complete. Flag a case "possibly memorized" when the probe recalls specifics. Prefer cases whose
fixes come after the model's training cutoff. Synthetic bugs (F14) can't be memorized.

### E. The comparison with a plain prompt isn't fair

**F16. The baseline isn't budget-matched.** It makes one call per file, while RepoMedic makes one or more calls per
function. The row "proven by running code: 34 vs 0" is true by construction, so it says nothing.
→ Two baselines:
- **plain per-file** (the current one);
- **plain with a matched budget**: per function, with about the same number of calls and tokens as RepoMedic.

Report cost for both, and drop the rows that are true by construction.

**F17. Duplicate findings aren't merged.** Several findings can share one root cause. Each counts as a separate real
defect, which inflates the count and the precision, more so for the tool that reports more.
→ Group findings by root cause: same function and same cause, decided by a judge with a fixed rubric. Count **unique
defects**.

### F. Running it

**F18. Nobody has done the spot-check.** It's 30 raw JSON entries with nowhere easy to do them.
→ A small **review tool**, a local page started with `rmeval review`:
- **blind:** the reviewer gives their own verdict first, and only then sees the judges' verdict;
- **stratified sample:** every item where the judges disagreed, some "significant" items, some ordinary ones;
- reports agreement with a chance-corrected statistic (Cohen's kappa), not raw agreement;
- the target is about 15 minutes per case.

**F19.** `history/`, `trees/` and `target/` stay on disk forever. → `rmeval clean`.

## v2 design

```
suite.toml ──► per case: init ─► run ×k ─► baselines ─► key (2 votes) ─► person reviews key ─► lock
                                                                                                │
   ledger.jsonl ◄── score ◄── person reviews sample ◄── triage: defect? severity? ◄── claim check ◄─┘
       │                                                                (sandbox first; judge only if unexecuted)
       └──► rmeval compare <RepoMedic A> <RepoMedic B>   (per-bug pairs, intervals, cost)
```

Ground-truth evidence, strongest first:
1. **differential replay**: buggy at the fix's parent, fixed at the fix;
2. **bisected later fix**: the commit that flipped the behavior, judged to be a bug fix;
3. **observed in the sandbox**: proves the claim is true, but not that it's a defect;
4. **judges**, corrected using the calibration set;
5. **person**: key review and blind sample review.

The headline metrics stay few and hard to game:

| Metric | Why it counts |
|---|---|
| **Known-bug recall** (pooled, with interval, per-bug comparison against the previous version) | The main progress number |
| **Synthetic-bug recall** (shown separately) | Large sample, can't be memorized |
| **Verified precision**: share of findings that are true *and* a defect, using evidence 1–3 only | No judge leniency |
| **Worth-fixing precision**, corrected by calibration, with interval | What a user experiences |
| **Unique defects per scan**, **cost per worth-fixing finding** | Is it better, or only more expensive? |
| Against the budget-matched plain prompt | Is the method worth it? |

The rules that stay the same: RepoMedic stays a black box; the key is written after the run and locked before
scoring; every step is committed; one honest set of runs per case, decided in advance; every decision recorded with
its prompt hash.

## Phases

**Phase 1: fix the measuring.** No new scans; re-score signalrcore.
- differential replay (F1);
- claim check from the sandbox first (F5);
- calibration set (F6);
- pinned judge version (F8);
- merge duplicates (F17);
- key review and the blind review tool (F3, F18);
- multiple bugs per commit (F4);
- bisect for later fixes (F2).

The check that phase 1 worked: decoy acceptance drops close to 0, positive controls are still accepted, and
signalrcore's scoreboard changes in ways we can explain.

**Phase 2: enough power to track progress.**
- suite manifest with dev/holdout split (F9, F10);
- ledger and `compare` (F12);
- cost tracking (F13);
- k runs per case (F11);
- 8–12 cases, chosen with the other chat;
- `clean` (F19).

**Phase 3: breadth and fairness.**
- synthetic bug injection (F14);
- memory probes (F15);
- budget-matched baseline (F16).

## Decisions for the owner

1. **Where results live.** Case workspaces and the ledger in a separate private repo (`repomedic-eval-results`), or
   local only?
2. **Synthetic bugs.** Include them as a second recall number, or keep the eval to fixes from real history only?
3. **Human time per case.** About 10 minutes for key review and about 15 minutes for the sample review. Is that OK?
4. **Usage budget.** Runs per case (k) and suite size. A 10-case suite with k=2 is about 20 scans of around an hour
   each, plus judging, so it spreads over several days of subscription usage limits.
