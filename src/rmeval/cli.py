"""rmeval: an adversarial, independent evaluation of RepoMedic (eval v2).

  rmeval init <ws> --repo URL --before TAG --until TAG [--runs N --split dev|holdout]
  rmeval init-synthetic <ws> --repo URL --ref TAG [--mutants N]   injected bugs, exact key
  rmeval auto <ws>                     everything below, unattended (stops for the person's key review)

  rmeval run <ws>                      scan the release (black box); every declared run, in order
  rmeval baseline <ws> --kind K        plain | matched | agent  (strongest cheap alternatives)
  rmeval draft-key / build-key <ws>    later commits -> key (two blind judges, history only)
  rmeval review-key <ws>               the person reviews the key BEFORE it is locked
  rmeval lock-key <ws>                 validate and commit the key
  rmeval memory-probe <ws>             does the model remember these fixes without code?
  rmeval replay <ws>                   differential fix replays, proof audit, latest, bisect (Docker, no AI)
  rmeval judge <ws>                    assess every variant + calibration + review sample
  rmeval review <ws>                   the person's blind review of sampled judge decisions
  rmeval score <ws>                    scoreboard (failures first) + ledger line
  rmeval compare A B                   two RepoMedic commits, bug by bug, from the ledger
  rmeval status <ws> | rejudge | upgrade | reveal | clean | suite ...
"""

from __future__ import annotations

from pathlib import Path

import typer

from .blackbox import BlackBoxError, RepoMedic
from .gitops import GitError

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)
suite_app = typer.Typer(no_args_is_help=True, help="Many cases scored the same way (suite.toml).")
app.add_typer(suite_app, name="suite")

RM_OPT = typer.Option(None, "--repomedic", help="Path to the RepoMedic checkout (default: sibling ../repomedic).")
JUDGE_OPT = typer.Option("sonnet", help="First judge model (also writes the key and groups duplicates).")
SECOND_OPT = typer.Option("opus", help="Second, independent judge ('none' for a single vote; not recommended).")


def _rm(path: Path | None, commit: str | None = None) -> RepoMedic:
    """RepoMedic from a clean export of one commit (HEAD by default), never its working folder."""
    try:
        return RepoMedic.locate(path, commit=commit)
    except BlackBoxError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(2)


def _replay_rm(ws: Path, path: Path | None):
    """Replays use the exact RepoMedic commit that produced each run."""
    from .runner import run_commit

    cache: dict[int, RepoMedic] = {}

    def get(i: int) -> RepoMedic:
        if i not in cache:
            cache[i] = _rm(path, run_commit(ws, i))
        return cache[i]
    return get


def _fail(e, code: int = 1):
    typer.echo(f"error: {e}", err=True)
    raise typer.Exit(code)


def _judge(model: str):
    from .llm import ClaudeJudge, LLMError

    try:
        j = ClaudeJudge(model=model)
        j.preflight()
        return j
    except LLMError as e:
        _fail(e, 2)


def _judges(primary: str, second: str) -> list:
    js = [_judge(primary)]
    if second and second.lower() != "none":
        js.append(_judge(second))
    return js


def _limit(fn):
    from .llm import LimitReached

    try:
        return fn()
    except LimitReached as e:
        _fail(f"usage limit: {e}. Progress is saved; run the same command again later.", 4)


def read_json_safe(p: Path) -> dict:
    from .workspace import read_json

    try:
        return read_json(p)
    except (OSError, ValueError):
        return {}


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def _summary(s: dict) -> None:
    for r in s["runs"]:
        k, p = r["known_bugs"], r["precision"]
        typer.echo(f"{r['variant']:<17}: known bugs {k['found']} of {k['total']} ({k['found_by_replay']} by differential replay); "
                   f"precision {_pct(p['headline'])} [{p['headline_basis']}]; false Proven {p['false_proven']}; "
                   f"false alarms {len(r['failures']['false_alarms'])}")
    for name, b in s["baselines"].items():
        typer.echo(f"{name:<17}: known bugs {b['known_bugs']['found']} of {b['known_bugs']['total']}; "
                   f"precision {_pct(b['precision']['headline'])}")
    vs = s.get("versus_best_baseline")
    if vs:
        typer.echo(f"Versus best : RepoMedic wins {vs['repomedic_wins']} of {vs['of']} measures against {vs['best_baseline']}")
    cal = s["calibration"]
    if cal.get("status") == "done":
        fa = cal["false_accept"]
        typer.echo(f"Calibration: judges credited {fa['credited']} of {fa['n']} planted non-defects")
    typer.echo(f"Review     : {s['review']['status']}; key reviewed by a person: {s['provenance']['key_reviewed_by_person']}")


# ------------------------------------------------------------------ setup

@app.command()
def init(ws: Path = typer.Argument(..., help="New, empty workspace folder (OUTSIDE the RepoMedic repo)."),
         repo: str = typer.Option(..., help="Git URL (or local path) of the repository to test on."),
         before: str = typer.Option(..., help="The old release to scan (tag, branch or commit)."),
         until: str = typer.Option(..., help="The last release whose bug fixes form the answer key."),
         name: str | None = typer.Option(None, help="Case name (default: repo name)."),
         runs: int = typer.Option(1, help="RepoMedic runs for this case, declared now; every run counts."),
         split: str = typer.Option("dev", help="dev (misses may be inspected) or holdout (summary only)."),
         key_from: Path | None = typer.Option(None, "--key-from", help="Reuse the LOCKED key of another case on the same release (pre-registered: it can't reflect this case's runs). The case takes that case's name, so `compare` pairs them."),
         repomedic: Path | None = RM_OPT) -> None:
    """Set up a case: clone, export the release WITHOUT history, inventory it (rmeval's own), write rules.md."""
    from .workspace import create, load_case

    rm = _rm(repomedic)
    if key_from is not None and name is None:
        name = load_case(key_from.resolve()).name
    try:
        case, info = create(ws.resolve(), repo, before, until, name, rm.index, runs=runs, split=split,
                            key_from=key_from.resolve() if key_from else None)
    except (GitError, BlackBoxError, FileExistsError, ValueError) as e:
        _fail(e)
    typer.echo(f"Case       : {case.name} (eval {case.eval_version}, {case.split}, {case.runs} run(s))")
    typer.echo(f"Release    : {case.before_ref} ({case.before_sha[:12]}) -> fixes until {case.until_ref} ({case.until_sha[:12]})")
    typer.echo(f"Functions  : {info['functions']} by rmeval's inventory (RepoMedic lists {info['repomedic_units']} units)")
    for n in case.notes:
        typer.echo(f"Note       : {n}")
    typer.echo("Rules      : rules.md written and committed before the run.")
    if key_from is not None:
        typer.echo(f"Key        : pre-registered from {key_from} (becomes key.json after the runs)")
    typer.echo(f"Next       : rmeval auto {ws}")


@app.command("init-synthetic")
def init_synthetic(ws: Path = typer.Argument(...), repo: str = typer.Option(...),
                   ref: str = typer.Option(..., help="A clean release to inject bugs into."),
                   mutants: int = typer.Option(15), seed: int | None = typer.Option(None),
                   name: str | None = typer.Option(None), runs: int = typer.Option(1), split: str = typer.Option("dev"),
                   repomedic: Path | None = RM_OPT) -> None:
    """A case whose known bugs are mutations injected by rmeval (exact key, can't be memorized)."""
    from .synthetic import create_synthetic

    rm = _rm(repomedic)
    try:
        case, info = create_synthetic(ws.resolve(), repo, ref, mutants, seed, name, rm.index, runs=runs, split=split)
    except (GitError, BlackBoxError, FileExistsError, RuntimeError, ValueError) as e:
        _fail(e)
    typer.echo(f"Case       : {case.name}: {info['mutants']} mutants in {info['functions']} functions (seed {info['seed']})")
    typer.echo(f"Next       : rmeval auto {ws}")


@app.command()
def run(ws: Path = typer.Argument(...), model: str = typer.Option("sonnet"),
        resume: str | None = typer.Option(None, "--resume"), verify: bool = typer.Option(True),
        fake: bool = typer.Option(False, hidden=True), repomedic: Path | None = RM_OPT) -> None:
    """Run RepoMedic on target/ (black box): the next of the case's declared runs."""
    from .runner import RunRefused, run_case

    try:
        out = run_case(ws.resolve(), _rm(repomedic), model=model, resume=resume, verify=verify, fake=fake)
    except (RunRefused, FileNotFoundError) as e:
        _fail(e)
    if out["saved"]:
        typer.echo(f"Saved      : run {out['run_index']} ({out['run_id']}). Counts: {out['counts']}")
    else:
        typer.echo(f"Paused     : {out['run_id']} is {out['status']}. Resume: rmeval run {ws} --resume {out['run_id']}")


@app.command("import-run")
def import_run_cmd(ws: Path = typer.Argument(...), run: Path = typer.Argument(..., help="A finished RepoMedic run folder."),
                   commit: str | None = typer.Option(None, help="RepoMedic commit that made it (recorded as reported)."),
                   note: str = typer.Option("")) -> None:
    """Use a RepoMedic run made outside rmeval as this case's next run (same code verified; before the key)."""
    from .runner import RunRefused, import_run

    try:
        out = import_run(ws.resolve(), run.resolve(), commit, note)
    except (RunRefused, FileNotFoundError) as e:
        _fail(e)
    typer.echo(f"Imported   : run {out['run_index']} = {out['run_id']} ({out['findings']} findings)")


@app.command("import-baselines")
def import_baselines_cmd(ws: Path = typer.Argument(...), source: Path = typer.Option(..., "--from", help="Case on the same release.")) -> None:
    """Reuse another case's baselines for the same release (they never see RepoMedic)."""
    from .baseline import import_baselines

    try:
        typer.echo(f"Reused     : {', '.join(import_baselines(ws.resolve(), source.resolve())) or 'nothing'}")
    except RuntimeError as e:
        _fail(e)


@app.command()
def baseline(ws: Path = typer.Argument(...), kind: str = typer.Option("plain", help="plain | matched | agent"),
             model: str = typer.Option("sonnet", help="Same model RepoMedic used.")) -> None:
    """A baseline RepoMedic must beat. It sees only the scanned release's files."""
    from .baseline import run_agent_baseline, run_baseline, run_matched_baseline

    w = ws.resolve()
    if kind == "agent":
        meta = _limit(lambda: run_agent_baseline(w, model, log=typer.echo))
    elif kind == "matched":
        meta = _limit(lambda: run_matched_baseline(w, _judge(model), model, log=typer.echo))
    elif kind == "plain":
        meta = _limit(lambda: run_baseline(w, _judge(model), model, log=typer.echo))
    else:
        _fail("kind must be plain, matched or agent")
    typer.echo(f"Baseline   : {meta['findings']} findings (notional cost {meta.get('cost_usd')} USD)")


# ------------------------------------------------------------------ key

@app.command("draft-key")
def draft_key_cmd(ws: Path = typer.Argument(...)) -> None:
    """Every commit after the release with the functions it touched (rmeval's inventory). Decides nothing."""
    from .draft import draft_key

    try:
        d = draft_key(ws.resolve())
    except (RuntimeError, GitError, FileNotFoundError) as e:
        _fail(e)
    typer.echo(f"Commits    : {len(d['commits'])} in {d['range']} -> key.draft.json")


@app.command("build-key")
def build_key_cmd(ws: Path = typer.Argument(...), judge_model: str = JUDGE_OPT, second_judge_model: str = SECOND_OPT,
                  issues: bool = typer.Option(True, help="Fetch linked GitHub issues/PRs with gh (public data).")) -> None:
    """Two blind key judges decide each commit from history only. Disagreements become DISPUTED known bugs."""
    from .judges import build_key

    try:
        key = _limit(lambda: build_key(ws.resolve(), _judges(judge_model, second_judge_model), fetch_issues=issues))
    except (FileExistsError, FileNotFoundError, GitError) as e:
        _fail(e)
    typer.echo(f"Key        : {len(key['bugs'])} known bug(s) ({sum(b['disputed'] for b in key['bugs'])} disputed), "
               f"{len(key['excluded'])} excluded")
    typer.echo(f"Next       : rmeval review-key {ws}   (a person, without looking at results)")


@app.command("review-key")
def review_key_cmd(ws: Path = typer.Argument(...)) -> None:
    """The person reviews the key, blind first, before it's locked. Results are never shown."""
    from .review import review_key

    try:
        review_key(ws.resolve(), ask=input, say=typer.echo)
    except (RuntimeError, FileNotFoundError) as e:
        _fail(e)
    typer.echo(f"Next       : rmeval lock-key {ws}  (or rmeval auto {ws})")


@app.command("lock-key")
def lock_key_cmd(ws: Path = typer.Argument(...),
                 allow_unreviewed: bool = typer.Option(False, help="Lock without a person's review (the scoreboard says so).")) -> None:
    """Validate key.json and commit it. After this the key can't change."""
    from .key import NeedsKeyReview, lock_key

    try:
        sha = lock_key(ws.resolve(), allow_unreviewed=allow_unreviewed)
    except (ValueError, RuntimeError, FileNotFoundError, NeedsKeyReview) as e:
        _fail(e)
    typer.echo(f"Locked     : key.json at workspace commit {sha[:12]}")


@app.command("memory-probe")
def memory_probe_cmd(ws: Path = typer.Argument(...), model: str = typer.Option("sonnet", help="RepoMedic's model."),
                     judge_model: str = JUDGE_OPT, second_judge_model: str = SECOND_OPT) -> None:
    """Ask the scanning model what it remembers about these fixes, with no code. Recalled bugs are flagged."""
    from . import gitops
    from .judges import memory_probe

    w = ws.resolve()
    d = _limit(lambda: memory_probe(w, _judge(model), _judges(judge_model, second_judge_model), log=typer.echo))
    gitops.ws_commit(w, "[rmeval] memory probe", ["memory_probe.json", "judgments"])
    typer.echo(f"Recalled   : {', '.join(d['memorized_bugs']) or 'nothing specific'}")


# ------------------------------------------------------------------ evidence and judging

@app.command()
def replay(ws: Path = typer.Argument(...), repomedic: Path | None = RM_OPT) -> None:
    """Differential fix replays, proof audit, latest and bisect for every run (Docker; no AI)."""
    from .replay import SandboxDown, replay_all
    from .workspace import load_case

    w = ws.resolve()
    rms = _replay_rm(w, repomedic)
    try:
        for i in range(1, load_case(w).runs + 1):
            d = replay_all(w, rms(i), run=i, log=typer.echo)
            typer.echo(f"Run {i}      : {sum(x['differential'] for x in d['fix'].values())} differential matches, "
                       f"{sum(a['result'] == 'failed' for a in d['audit'].values())} failed audits, "
                       f"{sum(b.get('status') == 'found' for b in d['bisect'].values())} bisected later changes")
    except (RuntimeError, GitError, SandboxDown) as e:
        _fail(e)


@app.command()
def judge(ws: Path = typer.Argument(...), judge_model: str = JUDGE_OPT, second_judge_model: str = SECOND_OPT,
          calibration: bool = typer.Option(True)) -> None:
    """Assess every variant (gate, match, fixed-later, claim, defect, duplicates), calibrate, sample for review."""
    from .assess import assess_variant, calibrate
    from .review import make_sample
    from .workspace import variant_names

    w = ws.resolve()
    js = _judges(judge_model, second_judge_model)
    try:
        for name in variant_names(w):
            _limit(lambda name=name: assess_variant(w, name, js, log=typer.echo))
        if calibration:
            _limit(lambda: calibrate(w, js, log=typer.echo))
        d = make_sample(w)
    except RuntimeError as e:
        _fail(e)
    typer.echo(f"Sampled    : {len(d['items'])} judge decisions for your blind review (rmeval review {ws})")


@app.command()
def review(ws: Path = typer.Argument(...),
           everything: bool = typer.Option(False, "--all", help="Review every judge decision, not just credits, "
                                           "disagreements and a sample of rejections.")) -> None:
    """Blind review: every judge credit and disagreement (+ a sample of rejections). Your verdict first; it overrides."""
    from .review import make_sample, review as do_review

    if everything:
        p = ws.resolve() / "review.json"
        if p.exists() and not read_json_safe(p).get("everything"):
            _fail("a review sample already exists; --all must be chosen before the review starts")
        make_sample(ws.resolve(), everything=True)
    do_review(ws.resolve(), ask=input, say=typer.echo)
    typer.echo(f"Next       : rmeval score {ws}")


@app.command()
def score(ws: Path = typer.Argument(...), ledger: bool = typer.Option(True, help="Append to the results ledger.")) -> None:
    """The scoreboard (failures first). Appends a line per run to the ledger."""
    from .score import NeedsInput, score as do_score

    try:
        s = do_score(ws.resolve(), append_ledger=ledger)
    except NeedsInput as e:
        _fail(f"needs input: {e}", 3)
    except (RuntimeError, FileNotFoundError) as e:
        _fail(e)
    _summary(s)
    typer.echo(f"Scoreboard : {ws / 'score.md'}")


@app.command()
def compare(a: str = typer.Argument(..., help="RepoMedic commit (prefix)"), b: str = typer.Argument(...),
            ledger: Path | None = typer.Option(None, help="Ledger file (default: $RMEVAL_LEDGER or ./ledger.jsonl)")) -> None:
    """Two RepoMedic versions, bug by bug, on the cases both were scored on (same eval version)."""
    from .ledger import compare as do_compare, ledger_path, render_compare

    try:
        typer.echo(render_compare(do_compare(ledger or ledger_path(), a, b)))
    except ValueError as e:
        _fail(e)


@app.command()
def status(ws: Path = typer.Argument(...)) -> None:
    """What's done and what's next."""
    from .workspace import step_status

    for name, ok, how in step_status(ws.resolve()):
        typer.echo(f"  [{'x' if ok else ' '}] {name}" + ("" if ok else f"   -> {how}"))


@app.command()
def rejudge(ws: Path = typer.Argument(...), reason: str = typer.Option(...)) -> None:
    """Archive the current decisions (committed) so they can be judged again with the same key."""
    from .rejudge import archive_triage

    typer.echo(f"Archived   : {archive_triage(ws.resolve(), reason)}. Next: rmeval judge {ws}")


@app.command()
def upgrade(ws: Path = typer.Argument(...), reason: str = typer.Option("upgrade to eval v2")) -> None:
    """Re-score an older case under eval v2: archive v1 key/decisions, rebuild the key blind, keep RepoMedic's run."""
    from .rejudge import upgrade_to_v2

    try:
        dest = upgrade_to_v2(ws.resolve(), reason)
    except RuntimeError as e:
        _fail(e)
    typer.echo(f"Upgraded   : v1 material archived in {dest}. Next: rmeval auto {ws}")


@app.command()
def reveal(ws: Path = typer.Argument(...), reason: str = typer.Option(...)) -> None:
    """Turn a holdout case into a dev case, permanently (before looking at its misses)."""
    from .suite import reveal as do_reveal

    try:
        do_reveal(ws.resolve(), reason)
    except ValueError as e:
        _fail(e)
    typer.echo("Revealed   : this case is a dev case from now on.")


@app.command()
def clean(ws: Path = typer.Argument(...)) -> None:
    """Delete re-creatable folders (history/, trees/, runs/)."""
    from .rejudge import clean as do_clean

    typer.echo(f"Removed    : {', '.join(do_clean(ws.resolve())) or 'nothing'}")


# ------------------------------------------------------------------ unattended

def _auto(ws: Path, rm, js, model, baselines, use_replay, allow_unreviewed_key, poll_minutes, max_wait_hours, fake=False,
          repomedic: Path | None = None):
    from .auto import auto as run_auto

    base = _judge(model) if ({"baseline", "baseline-matched"} & set(baselines)) else None
    probe = _judge(model)
    return run_auto(ws, rm, js, model=model, fake_run=fake, use_replay=use_replay, baseline_call=base,
                    baselines=tuple(baselines), probe_call=probe, allow_unreviewed_key=allow_unreviewed_key,
                    replay_rm=_replay_rm(ws, repomedic),
                    poll_minutes=poll_minutes, max_wait_hours=max_wait_hours, log=typer.echo)


BASELINES_OPT = typer.Option("baseline,baseline-agent",
                             help="Comma list: baseline (plain prompt per file), baseline-agent (Claude Code, read-only), "
                                  "baseline-matched (one call per function; costly, off by default). '' for none.")


@app.command()
def auto(ws: Path = typer.Argument(..., help="A workspace made by `rmeval init`."),
         model: str = typer.Option("sonnet", help="RepoMedic's model (and the baselines')."),
         judge_model: str = JUDGE_OPT, second_judge_model: str = SECOND_OPT,
         baselines: str = BASELINES_OPT,
         use_replay: bool = typer.Option(True, "--replay/--no-replay", help="Mechanical evidence (needs Docker)."),
         allow_unreviewed_key: bool = typer.Option(False, help="Don't stop for the person's key review."),
         poll_minutes: float = typer.Option(20), max_wait_hours: float = typer.Option(8),
         fake: bool = typer.Option(False, hidden=True), repomedic: Path | None = RM_OPT) -> None:
    """Everything after init, unattended. Stops once for the person's key review unless told not to."""
    from .replay import SandboxDown

    bl = [b.strip() for b in baselines.split(",") if b.strip()]
    try:
        s = _auto(ws.resolve(), _rm(repomedic), _judges(judge_model, second_judge_model), model, bl, use_replay,
                  allow_unreviewed_key, poll_minutes, max_wait_hours, fake, repomedic)
    except (RuntimeError, TimeoutError, GitError, FileExistsError, SandboxDown) as e:
        _fail(e)
    if s["status"] == "needs_key_review":
        typer.echo(f"Stopped    : review the key: rmeval review-key {ws}, then rmeval auto {ws} again")
        raise typer.Exit(5)
    _summary(s)
    typer.echo(f"Scoreboard : {ws / 'score.md'}")
    typer.echo(f"Then       : rmeval review {ws} (blind), then rmeval score {ws}")


# ------------------------------------------------------------------ suite

@suite_app.command("init")
def suite_init(manifest: Path = typer.Argument(...), repomedic: Path | None = RM_OPT) -> None:
    """Create every case workspace listed in suite.toml that doesn't exist yet."""
    from .suite import init_all, load

    made = init_all(load(manifest), _rm(repomedic).index, log=typer.echo)
    typer.echo(f"Created    : {', '.join(made) or 'nothing new'}")


@suite_app.command("status")
def suite_status(manifest: Path = typer.Argument(...)) -> None:
    from .suite import load, status as st

    for row in st(load(manifest)):
        typer.echo(f"  {row['case']:<30} [{row['split']}] next: {row['next']}")


@suite_app.command("auto")
def suite_auto(manifest: Path = typer.Argument(...), model: str = typer.Option("sonnet"), judge_model: str = JUDGE_OPT,
               second_judge_model: str = SECOND_OPT, baselines: str = BASELINES_OPT,
               use_replay: bool = typer.Option(True, "--replay/--no-replay"),
               allow_unreviewed_key: bool = typer.Option(False), poll_minutes: float = typer.Option(20),
               max_wait_hours: float = typer.Option(24), repomedic: Path | None = RM_OPT) -> None:
    """Run `auto` on every case in turn. Cases waiting for a key review are skipped and listed."""
    from .suite import load, workspace

    s = load(manifest)
    rm, js = _rm(repomedic), _judges(judge_model, second_judge_model)
    bl = [b.strip() for b in baselines.split(",") if b.strip()]
    waiting = []
    for c in s["cases"]:
        ws = workspace(s, c)
        typer.echo(f"=== {c['name']} ===")
        out = _auto(ws, rm, js, model, bl, use_replay, allow_unreviewed_key, poll_minutes, max_wait_hours,
                    repomedic=repomedic)
        if out["status"] == "needs_key_review":
            waiting.append(c["name"])
    if waiting:
        typer.echo(f"Waiting for key review: {', '.join(waiting)}")
