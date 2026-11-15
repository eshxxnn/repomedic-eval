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
run ─► draft-key ─► build-key ─► lock-key ─► replay ─► judge ─► spot-check sample ─► score
 │        │            │            │           │         │
RepoMedic list later  key judge   key is      re-run    match + triage judges
scans the commits +   decides     committed   saved     for whatever replay
old       functions   from        (locked)    experiments couldn't decide
release   touched     history only            on fix/latest
```

Each step is skipped when already done, so `auto` can be re-run after any interruption. Every step
also exists as its own command (`run`, `draft-key`, `build-key`, `lock-key`, `replay`, `judge`,
`spot-check`, `score`, `status`) for doing parts by hand. A person can always write `key.json`, or
fill `matches.json` / `triage.json`, instead of the judges.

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
| Triage | one finding's claim, the function then and now, the replay result | the label, other findings |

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
- **Other findings**: `still_present` (a real bug nobody has fixed), `fixed_later`, `not_a_bug`
  (false alarm) or `unsure`, with who decided each.
- **Precision**, overall and for Proven findings only. False alarms among Proven findings are the
  strictest number and are reported on their own.
- **Who decided** (replay / judge / person) and the **spot-check agreement**.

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
