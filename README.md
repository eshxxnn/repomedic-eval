# repomedic-eval

An **independent** evaluation harness for [RepoMedic](../repomedic). It answers one question with
real-world evidence: *if you had run RepoMedic on an old release of a real project, would it have found
the bugs that the maintainers fixed later, and how many false alarms would it have raised?*

It is deliberately separate from RepoMedic:
- it **never imports RepoMedic**; it only runs its command line and reads the files it writes;
- it contains **no bugs or answers**. Answer keys are built per case, from the target repo's history,
  after the run;
- every step is **committed to the case workspace's own git history**, so the order of events can be
  proven later.

## Quick start

```bash
uv sync
# keep workspaces OUTSIDE the RepoMedic repo; Docker Desktop running; Claude Code signed in (subscription)
uv run rmeval init C:\evals\mylib --repo https://github.com/owner/mylib --before v1.4.0 --until v1.4.2
#   review rules.md now: it is committed before the run and must not change
uv run rmeval auto C:\evals\mylib          # everything else, unattended (waits out usage limits)
#   then: open spotcheck.json, set person_agrees on each sampled judge decision
uv run rmeval score C:\evals\mylib         # re-score with the spot-check agreement included
```

The result is `score.md` (readable) and `score.json` (data) in the workspace.

## What `auto` does

```
run ─► baseline ─► draft-key ─► build-key ─► lock-key ─► replay ─► judge ─► spot-check sample ─► score
 │        │           │            │            │           │         │
RepoMedic plain       list later  key judge   key is      re-run    match judge; decoys;
scans the "find the   commits +   decides     committed   saved     two-vote triage judges
old       bugs"       functions   from        (locked)    experiments for RepoMedic AND
release   prompt      touched     history only            on fix/latest the baseline
```

Each step is skipped when already done, so `auto` can be re-run after any interruption. Every step
also exists as its own command (`run`, `baseline`, `draft-key`, `build-key`, `lock-key`, `replay`,
`judge`, `rejudge`, `spot-check`, `score`, `status`) for doing parts by hand. A person can always write
`key.json`, or fill `matches.json` / `triage.json`, instead of the judges.

## Compared with a plain prompt
`baseline` asks the same model to "find the bugs" in each scanned file (same files, same line-numbered
code), with none of RepoMedic's method. Its findings go through the same key, match judge and triage
judges, so the scoreboard can show side by side: known bugs found, findings reported, real defects,
false alarms, and precision. Only RepoMedic has sandbox proofs and replay; that's part of what it adds.

## The triage judge is strict, two-voted and calibrated
- **Verdict scale:** `real_significant`, `real_minor`, `design_choice`, `not_a_bug`, `unsure`, plus a
  status (`still_present` / `fixed_later` / `unknown`). The scoreboard reports two precisions:
  *any real defect* and *worth fixing*.
- **Skeptic first:** the judge must write the strongest case *against* the claim before deciding.
- **Two independent votes** (default Sonnet + Opus). They must agree on real vs. not real, otherwise
  the finding is `unsure`. Two "real" votes take the milder severity.
- **Decoys:** findings whose buggy behavior was *observed* are turned into false claims by swapping
  expected and actual. They're judged exactly like real findings. Every decoy the judges call real is
  a measured judge error, and the scoreboard prints that leniency rate.
- **No nudging:** a replay result is shown only when it says the behavior was later fixed, never
  "still buggy" (which a false alarm would also be).
- **`rejudge`** archives and commits the previous triage before re-deciding, so a stricter judge never
  silently replaces earlier numbers. The key, matches and replay results are kept.

## Three kinds of decision, from strongest to weakest

| Evidence | How | Decides |
|---|---|---|
| **Replay** (mechanical, no AI) | RepoMedic's saved experiment is re-run, unchanged, against the maintainers' **fix commit** and the **latest** code | a finding *is* a known bug when the bug input behaves correctly after the fix; a finding was *fixed later* when it behaves correctly in the latest code |
| **Independent judges** (`claude -p`, subscription) | separate calls, each seeing only its slice (below) | the answer key; same-bug matches; triage of other findings |
| **Person** | `spotcheck.json`: a random, recorded sample of judge decisions | the agreement rate shown on the scoreboard |

| Judge | Sees | Never sees |
|---|---|---|
| Key | `rules.md`, one commit's message, diff and linked issue/PR | RepoMedic's results |
| Match | the known bug + its fix diff, one finding's claim | whether the finding was Proven |
| Triage (×2) | one finding's claim, the function then and now, replay only if it says "fixed later" | the label, other findings, whether it's a decoy |
| Baseline model | the scanned release's files only | history, fixes, the key, RepoMedic's results |

Every judge decision is saved in `judgments/` with the model and a hash of the exact prompt.
Commits that change no function from the scanned release are excluded by rule, without a judge.

## Honesty rules and how they're enforced

| Rule | Enforced by |
|---|---|
| Rules are fixed before the run | `init` writes and commits `rules.md` |
| RepoMedic can't see history or fixes | `target/` is a `git archive` export with no `.git` |
| The key doesn't exist during the run | `draft-key`, `build-key` and `lock-key` refuse until results are saved |
| No re-rolling for a better score | one run per case; paused runs are resumed, never restarted; every attempt is logged |
| The key can't be bent to fit the results | the key judge never sees results; the key is committed before matching and locked once scoring starts |
| Order of events is provable | `score` checks the key was committed after the results and reports it |
| Judges can't be swayed by labels | match/triage judges never see Proven/Not-yet-proven |
| Judges are checked | random spot-check sample; agreement rate on the scoreboard |
| Plumbing tests can't pass as results | fake runs are stamped "PLUMBING TEST ONLY" |

## The scoreboard (`score.md`)
- **Known bugs found** out of N; how many were **Proven** (Proven\* separately); how many were
  **confirmed by replay**.
- **Missed** known bugs with a reason: not inventoried, not inspected, no finding in that function,
  or a different finding in that function.
- **Other findings** by verdict (significant / minor / design choice / not a bug / unsure) and status,
  with who decided each and whether the two judges disagreed.
- **Precision: any real defect** and **precision: worth fixing**, overall and for Proven findings.
  False alarms among Proven findings are the strictest number and are reported on their own.
- **Judge calibration** (decoys accepted), **who decided** (replay / judges / person) and the
  **spot-check agreement**.
- **Compared with a plain prompt**, when the baseline was run.

## Picking a good case
- Small to medium repo (about 100–300 functions; `init` prints the count).
- An old release followed by bug-fix releases. Prefer fixes released **after the model's training
  cutoff** and lesser-known projects, so the AI can't simply remember the fix.
- Scan the whole release, never just the files that were later fixed.

## Configuration
RepoMedic is found at `../repomedic` by default. Override it with `--repomedic <path>`, `RMEVAL_REPOMEDIC`,
or `RMEVAL_REPOMEDIC_CMD` (a full command). If `uv` isn't on PATH, set `RMEVAL_UV`; for the Claude
CLI, `RMEVAL_CLAUDE_BIN`. Judges never use an API key: they refuse to run unless Claude Code is signed
in with a claude.ai subscription.

## Limits to keep in mind
- The judges are the same model family as RepoMedic. That's why replay evidence comes first and a
  human spot-check is part of every score.
- One known bug per fix commit. A commit fixing two bugs is recorded as one.
- Replay needs the finding to have been executed in RepoMedic's sandbox. Unproven, unexecuted findings
  rely on the judges.

## Tests
`uv run pytest -q`. The end-to-end tests build a tiny git repo with a planted bug and a later fix,
then drive the real RepoMedic CLI with its fake provider, plus a fake judge and scripted replay
(no AI calls, no Docker needed).
