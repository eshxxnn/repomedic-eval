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

## The method

```
 init ──► run ──► draft-key ──► (write key.json) ──► lock-key ──► score
  │        │          │                                  │           │
  rules    RepoMedic  list later commits +               key is      judge matches,
  written  scans the  the functions they                 committed   triage others,
  first    old        touched (an aid, not               (locked)    scoreboard
           release    the key)
```

| Rule | How it's enforced |
|---|---|
| Rules are fixed before the run | `init` writes and commits `rules.md` |
| RepoMedic can't see history or fixes | `target/` is a `git archive` export with no `.git` |
| The key doesn't exist during the run | `draft-key` and `lock-key` refuse until results are saved |
| No re-rolling for a better score | one run per case; paused runs are resumed, never restarted; every attempt is logged |
| The key can't be bent to fit results | key-builder doesn't open `results/`; key is committed before matching; locked once scoring starts |
| Order of events is provable | `score` checks that the key was committed after the results and reports it |
| Matching is judged, not guessed | candidate pairs are mechanical (same function); "same wrong behavior" is a recorded true/false with a note |
| Plumbing tests can't pass as results | fake runs are stamped "PLUMBING TEST ONLY" in the scoreboard |

## Usage

```bash
uv sync
# keep workspaces OUTSIDE the RepoMedic repo
uv run rmeval init C:\evals\mylib --repo https://github.com/owner/mylib --before v1.4.0 --until v1.4.2
uv run rmeval run C:\evals\mylib                 # Docker Desktop running; uses your Claude subscription
uv run rmeval run C:\evals\mylib --resume <id>   # if it paused on a usage limit
uv run rmeval draft-key C:\evals\mylib           # for the answer-key builder
#   -> key-builder writes key.json from rules.md + key.draft.json + history/, WITHOUT opening results/
uv run rmeval lock-key C:\evals\mylib
uv run rmeval score C:\evals\mylib               # stops to ask for matches.json, then triage.json; re-run after each
uv run rmeval status C:\evals\mylib
```

RepoMedic is found at `../repomedic` by default. Override it with `--repomedic <path>`, `RMEVAL_REPOMEDIC`,
or `RMEVAL_REPOMEDIC_CMD` (a full command). If `uv` isn't on PATH, set `RMEVAL_UV`.

## The scoreboard (`score.md`)
- **Known bugs found** out of N, and how many were **Proven** (Proven\* counted separately).
- **Missed** known bugs with a reason: not inventoried, not inspected, no finding in that function,
  or a different finding in that function.
- **Other findings**, triaged against the repo's latest version: `still_present` (a real bug nobody has
  fixed), `fixed_later`, `not_a_bug` (false alarm) or `unsure`.
- **Precision**, overall and for Proven findings only. False alarms among Proven findings are the
  strictest number and are reported on their own.

## Picking a good case
- Small to medium repo (about 100–300 functions; `init` prints the count).
- An old release followed by bug-fix releases. Prefer fixes released **after the model's training
  cutoff** and lesser-known projects, so the AI can't simply remember the fix.
- Scan the whole release, never just the files that were later fixed.

## Tests
`uv run pytest -q`. The end-to-end test builds a tiny git repo with a planted bug and a later fix,
then drives the real RepoMedic CLI with its fake provider (no AI calls).
