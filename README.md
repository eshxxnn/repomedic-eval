# repomedic-eval

An **independent, adversarial** evaluation harness for [RepoMedic](../repomedic). It answers one question with
real-world evidence: *if you had run RepoMedic on an old release of a real project, would it have found the bugs the
maintainers fixed later, how many false alarms would it have raised, and would a plain Claude Code session have done
just as well?*

rmeval is RepoMedic's opponent, not its coach. A generous eval hides weaknesses and rewards the wrong changes, so
every default here is set against RepoMedic: it earns credit only with evidence, and anything missing, vague,
unsure or disputed counts against it. The design and its reasons are in [docs/V2_DESIGN.md](docs/V2_DESIGN.md).

It is deliberately separate from RepoMedic:
- it **never imports RepoMedic**; it only runs its command line and reads the files it writes;
- it uses its **own inventory** of functions, so RepoMedic can't shrink the scale it's scored on;
- it contains **no bugs or answers**; keys are built per case after the run;
- every step is **committed to the case workspace's own git history**, so the order of events can be proven.

## Quick start

```bash
uv sync
# workspaces OUTSIDE the RepoMedic repo; Docker Desktop running; Claude Code signed in (subscription only)
uv run rmeval init C:\evals\mylib --repo https://github.com/owner/mylib --before v1.4.0 --until v1.4.2 --runs 2
uv run rmeval auto C:\evals\mylib        # runs, baselines, blind key ... then STOPS for your key review
uv run rmeval review-key C:\evals\mylib  # ~10 min: is each commit a bug fix? (you never see results here)
uv run rmeval auto C:\evals\mylib        # lock, replays, audit, judges, calibration, score
uv run rmeval review C:\evals\mylib      # ~15 min: blind review of sampled judge decisions
uv run rmeval score C:\evals\mylib       # final scoreboard + a line in the ledger
```

The result is `score.md` (failures first) and `score.json` in the workspace, plus a line per run in `ledger.jsonl`.

## How a finding earns credit

| Stage | Decided by | Earns nothing when |
|---|---|---|
| 1. Specific | rule | no concrete trigger, or placeholder/identical actual vs. expected behavior |
| 2. Known bug? | **differential replay**: the saved experiment fails on the fix commit's parent and passes on the fix; else strict match judges (same root cause AND same trigger, all agree) | it's only in the right function; the fix didn't change its experiment |
| 3. Fixed later? | bisection finds the commit that changed the behavior; fix judges must all call it a bug fix | the change was a redesign, feature or refactor |
| 4. Claim true? | RepoMedic's sandbox observation, **only if its proof passed rmeval's audit**; else judges (all must say yes) | any judge says no, or nobody can tell |
| 5. A defect? | prosecutor judges told to find why it is NOT a real defect; all must say real; mildest severity | any judge says design choice / not a bug / unsure |

When judges are needed for both 4 and 5, one call per judge answers them in order (facts first, then the case
against). Judges vote in order (Sonnet, then Opus) and **stop at the first vote that denies credit**: credit needs every
vote, so the remaining judges couldn't change the outcome. Opus is only ever asked to confirm credit.
| 6. Unique | duplicate grouping by root cause | it repeats a finding already credited |

Precision = credited unique defects ÷ **all** findings. A **false Proven** (failed audit) counts twice.

## RepoMedic's own claims are audited
Every Proven finding's experiment (unchanged, via `repomedic replay`) is:
- re-run 3 times on the scanned release; it must fail the same way every time (otherwise **flaky**);
- re-run with the function's body replaced by `raise` (Python); it must stop showing the bug (otherwise it was
  **not testing that function**);
- checked statically for mocking, patching or reassigning the code under test.

## Judges are calibrated, and their leniency is charged to RepoMedic
Planted items are judged exactly like findings (structured claims, no labels, no free text):
- **false claims**: the exact bug trigger, claiming the result the sandbox showed does *not* happen;
- **intended behavior**: the control probe's correct, observed result, claimed to be wrong;
- **known bugs**: findings that differential replay proved, which must be credited.

The upper 95% bound of the false-acceptance rate is subtracted from judge-credited findings. Without calibration, the
headline precision uses mechanical evidence only.

## Baselines: the strongest cheap alternatives
They see only the scanned release and are scored by the same rules. Known-bug matching is exhaustive for every
baseline; their precision is estimated from a recorded random sample of 30 findings (they're the comparison, not the
subject). Default: `baseline` and `baseline-agent`. RepoMedic's worst run is compared with the
best of them on known bugs, worth-fixing defects, precision and cost per worth-fixing defect.
- `baseline`: plain "find the bugs" prompt, file by file;
- `baseline-matched` (opt-in, costly): plain prompt, one call per function (about RepoMedic's budget);
- `baseline-agent`: Claude Code with read-only tools (`--restricted`, Read/Grep/Glob) in a copy of the release;
  void if it reads any file outside that copy.

## The person's part
- **Key review** before the key is locked: your verdict first, then the judges'. Results are never shown.
- **Blind review** after judging, sized by what can change the score: **every** decision where judges gave credit or
  disagreed, plus a random sample of judge rejections (`--all` for everything). Your verdicts override the judges;
  agreement and Cohen's kappa go on the scoreboard. Until done, the scoreboard says **Unreviewed**.

## Tracking progress across RepoMedic versions
- `--runs N` at init: N runs declared up front; every run counts; the scoreboard shows the mean and the **worst**.
- `ledger.jsonl` (or `$RMEVAL_LEDGER`): one line per run per scoring.
- `rmeval compare <commitA> <commitB>`: the cases both were scored on, **bug by bug** (found only by A, only by B),
  pooled recall with intervals and an exact paired test. Refuses to mix eval versions.
- `suite.toml` + `rmeval suite init|auto|status`: many cases, each `dev` or `holdout`. Holdout scoreboards show summary
  numbers only; `rmeval reveal` turns a holdout case into a dev case for good.

## Other kinds of evidence
- **Synthetic bugs** (`rmeval init-synthetic --repo URL --ref TAG --mutants 15`): realistic mutations injected into a
  clean Python release, sealed before the run; exact key, can't be memorized. Reported as their own recall number.
- **Memory probe**: the scanning model is asked, without code, what it remembers about the project's fixes. Bugs it
  recalls are flagged and recall is shown without them.

## Honesty rules and how they're enforced

| Rule | Enforced by |
|---|---|
| Rules fixed before the run, versioned | `init` commits `rules.md`; eval version + judge version (prompt/model hash) on every score |
| RepoMedic can't see history or fixes | `target/` is a `git archive` export with no `.git` |
| The key comes after every run | `draft-key`, `build-key`, `lock-key` refuse until all declared runs are saved |
| No re-rolling | runs declared at init; paused runs resumed, never restarted; every attempt logged |
| The key can't be bent | key judges never see results; a person reviews it blind; it's locked before comparison |
| RepoMedic can't define its own scale | rmeval's own inventory for coverage, key functions and misses |
| Judges can't be swayed by labels | structured claims only; no Proven/Disproven; RepoMedic, baselines and planted items look alike |
| Judge leniency costs RepoMedic | calibration; upper-bound false-acceptance rate subtracted |
| Order of events is provable | the scoreboard checks the key was committed after every run |
| Plumbing tests can't pass as results | fake runs are stamped and never written to the ledger |

## Configuration
RepoMedic is found at `../repomedic` by default (`--repomedic`, `RMEVAL_REPOMEDIC`, or `RMEVAL_REPOMEDIC_CMD`). rmeval never runs
RepoMedic from its working folder: it exports a clean copy of a commit into `~/.cache/rmeval/` (or `$RMEVAL_CACHE`) and
runs that. New scans use the checkout's latest commit; replays use the exact commit that produced the run. Edits in
progress can't break or silently change an evaluation. If `uv`
isn't on PATH, set `RMEVAL_UV`; for the Claude CLI, `RMEVAL_CLAUDE_BIN`. Judges and baselines never use an API key:
they refuse to run unless Claude Code is signed in with a claude.ai subscription.

## Limits to keep in mind
- Judges are the same model family as RepoMedic. That's why mechanical evidence comes first, leniency is measured and
  charged, and a person reviews a sample.
- The function-removal check and synthetic bugs are Python-only for now; elsewhere the audit is repeats + static.
- Bisection assumes a behavior changes once; every probed commit is recorded so exceptions are visible.

## Tests
`uv run pytest -q`: unit tests for every rule, and end-to-end tests that drive the real RepoMedic CLI (fake provider)
with scripted judges and scripted replays (no AI calls, no Docker).
