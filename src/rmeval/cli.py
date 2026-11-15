"""rmeval: replay real bug-fix history against RepoMedic.

  rmeval init <ws> --repo URL --before TAG --until TAG   clone, export old release, write rules
  rmeval auto <ws>                                        everything below, unattended

  rmeval run <ws>                                         scan the old release (black box), save results
  rmeval draft-key <ws>                                   list later commits + touched functions
  rmeval build-key <ws>                                   key judge writes key.json (history only)
  rmeval lock-key <ws>                                    validate key.json and commit it
  rmeval replay <ws>                                      re-run saved experiments on fixes/latest (no AI)
  rmeval baseline <ws>                                    plain "find the bugs" prompt, for comparison
  rmeval judge <ws>                                       match + triage judges (two votes) + decoys
  rmeval rejudge <ws> --reason TEXT                       archive triage so it can be judged again
  rmeval spot-check <ws>                                  sample judge decisions for a person
  rmeval score <ws>                                       scoreboard
  rmeval status <ws>                                      what's done, what's next
"""

from __future__ import annotations

from pathlib import Path

import typer

from .blackbox import BlackBoxError, RepoMedic
from .gitops import GitError

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)

RM_OPT = typer.Option(None, "--repomedic", help="Path to the RepoMedic checkout (default: sibling ../repomedic).")


def _rm(path: Path | None) -> RepoMedic:
    try:
        return RepoMedic.locate(path)
    except BlackBoxError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(2)


def _fail(e: Exception, code: int = 1):
    typer.echo(f"error: {e}", err=True)
    raise typer.Exit(code)


@app.command()
def init(
    ws: Path = typer.Argument(..., help="New, empty workspace folder (keep it OUTSIDE the RepoMedic repo)."),
    repo: str = typer.Option(..., help="Git URL (or local path) of the repository to test on."),
    before: str = typer.Option(..., help="The old release to scan (tag, branch or commit)."),
    until: str = typer.Option(..., help="The last release whose bug fixes form the answer key."),
    name: str | None = typer.Option(None, help="Case name (default: repo name)."),
    repomedic: Path | None = RM_OPT,
) -> None:
    """Set up a case: clone, export the old release WITHOUT history, inventory it, write rules.md."""
    rm = _rm(repomedic)
    try:
        from .workspace import create

        case, info = create(ws.resolve(), repo, before, until, name, rm.index)
    except (GitError, BlackBoxError, FileExistsError) as e:
        _fail(e)
    typer.echo(f"Case       : {case.name}")
    typer.echo(f"Release    : {case.before_ref} ({case.before_sha[:12]}) -> fixes until {case.until_ref} ({case.until_sha[:12]})")
    typer.echo(f"Exported   : {info['files']} files into target/ (no git history)")
    typer.echo(f"Functions  : {info['functions']} (RepoMedic inventory; this is the scan size)")
    for n in case.notes:
        typer.echo(f"Note       : {n}")
    typer.echo("Rules      : rules.md written and committed. Review it now; it must not change after the run.")
    typer.echo(f"Next       : rmeval run {ws}")


@app.command()
def run(
    ws: Path = typer.Argument(...),
    model: str = typer.Option("sonnet", help="Claude model alias for RepoMedic."),
    resume: str | None = typer.Option(None, "--resume", help="Resume a paused run by id."),
    verify: bool = typer.Option(True, help="Prove findings in RepoMedic's Docker sandbox."),
    fake: bool = typer.Option(False, hidden=True, help="Plumbing test with RepoMedic's fake provider."),
    repomedic: Path | None = RM_OPT,
) -> None:
    """Run RepoMedic on target/ (black box). One run per case; paused runs are resumed, never restarted."""
    from .runner import RunRefused, run_case

    rm = _rm(repomedic)
    try:
        out = run_case(ws.resolve(), rm, model=model, resume=resume, verify=verify, fake=fake)
    except (RunRefused, FileNotFoundError) as e:
        _fail(e)
    if out["saved"]:
        typer.echo(f"Saved      : results of {out['run_id']} -> results/ (committed). Counts: {out['counts']}")
        typer.echo(f"Next       : rmeval draft-key {ws}  (then the answer-key builder writes key.json WITHOUT opening results/)")
    else:
        typer.echo(f"Paused     : {out['run_id']} is {out['status']}: {out.get('detail') or ''}")
        typer.echo(f"Resume     : rmeval run {ws} --resume {out['run_id']}")


@app.command("draft-key")
def draft_key_cmd(ws: Path = typer.Argument(...), repomedic: Path | None = RM_OPT) -> None:
    """For the answer-key builder: every commit after the release, flagged if it looks like a fix,
    with the functions it touched. Doesn't decide anything, and doesn't read results/."""
    from .draft import draft_key

    rm = _rm(repomedic)
    try:
        d = draft_key(ws.resolve(), rm.index)
    except (RuntimeError, GitError, BlackBoxError, FileNotFoundError) as e:
        _fail(e)
    fixes = sum(1 for c in d["commits"] if c["message_looks_like_fix"])
    typer.echo(f"Commits    : {len(d['commits'])} in {d['range']} ({fixes} with fix-like messages)")
    typer.echo("Wrote      : key.draft.json and key.template.json")
    typer.echo("Next       : write key.json using rules.md (don't open results/), then: rmeval lock-key " + str(ws))


@app.command("lock-key")
def lock_key_cmd(ws: Path = typer.Argument(...)) -> None:
    """Validate key.json and commit it. After this, the key can't change and scoring may begin."""
    from .key import lock_key

    try:
        sha = lock_key(ws.resolve())
    except (ValueError, RuntimeError, FileNotFoundError) as e:
        _fail(e)
    typer.echo(f"Locked     : key.json at workspace commit {sha[:12]}")
    typer.echo(f"Next       : rmeval score {ws}")


def _summary(s: dict) -> None:
    k, pa = s["known_bugs"], s["precision_all_findings"]
    pct = lambda x: "n/a" if x is None else f"{x * 100:.0f}%"  # noqa: E731
    typer.echo(f"Known bugs : {k['found']} of {k['total']} found ({k['found_proven']} Proven, "
               f"{k['confirmed_by_replay']} confirmed by replay)")
    typer.echo(f"Precision  : any defect {pct(pa['precision_any_defect'])}, worth fixing {pct(pa['precision_worth_fixing'])} "
               f"({pa['false_alarms']} false alarms, {pa['unsure']} unsure)")
    cal = s.get("judge_calibration") or {}
    if cal.get("status") == "done":
        typer.echo(f"Judges     : accepted {cal['accepted_as_real']} of {cal['decoys']} planted false claims")
    b = s.get("baseline")
    if b and b.get("status") == "scored":
        bk, bp = b["known_bugs"], b["precision_all_findings"]
        typer.echo(f"Baseline   : {bk['found']} of {bk['total']} known bugs, {bp['findings']} findings, any defect "
                   f"{pct(bp['precision_any_defect'])}, worth fixing {pct(bp['precision_worth_fixing'])}")


@app.command()
def score(ws: Path = typer.Argument(...)) -> None:
    """Compare results with the locked key. Stops to ask for judgments (matches.json, triage.json)."""
    from .score import NeedsInput, score as do_score

    try:
        s = do_score(ws.resolve())
    except NeedsInput as e:
        typer.echo(f"Needs input: {e}. Run `rmeval judge {ws}` or fill it in, then `rmeval score {ws}` again.")
        raise typer.Exit(3)
    except (RuntimeError, FileNotFoundError) as e:
        _fail(e)
    _summary(s)
    typer.echo("Wrote      : score.md, score.json (committed)")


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


JUDGE_OPT = typer.Option("sonnet", help="Primary judge model (also writes the key and decoys).")
SECOND_OPT = typer.Option("opus", help="Second, independent triage judge ('none' for a single vote).")


@app.command("build-key")
def build_key_cmd(ws: Path = typer.Argument(...), judge_model: str = JUDGE_OPT,
                  issues: bool = typer.Option(True, help="Fetch linked GitHub issues/PRs with the gh CLI (public data).")) -> None:
    """Write key.json with the key judge. It sees rules.md and the commit history only, never results/."""
    from .judges import build_key
    from .llm import LimitReached

    try:
        key = build_key(ws.resolve(), _judge(judge_model), fetch_issues=issues)
    except LimitReached as e:
        _fail(f"usage limit: {e}. Progress is saved; run the same command again later.", 4)
    except (FileExistsError, FileNotFoundError, GitError) as e:
        _fail(e)
    typer.echo(f"Key        : {len(key['bugs'])} known bug(s), {len(key['excluded'])} excluded commit(s) -> key.json")
    typer.echo(f"Next       : review key.json if you like, then rmeval lock-key {ws}")


@app.command()
def replay(ws: Path = typer.Argument(...), repomedic: Path | None = RM_OPT) -> None:
    """Re-run RepoMedic's saved experiments against each fix commit and the latest code (Docker; no AI)."""
    from .replay import replay_all

    try:
        data = replay_all(ws.resolve(), _rm(repomedic), log=typer.echo)
    except (RuntimeError, GitError) as e:
        _fail(e)
    typer.echo(f"Replays    : {len(data['fix'])} against fix commits, {len(data['latest'])} against latest -> replays.json")


@app.command()
def baseline(ws: Path = typer.Argument(...), model: str = typer.Option("sonnet", help="Same model RepoMedic used.")) -> None:
    """Plain-prompt comparison: ask the model to 'find the bugs' in each scanned file, with no RepoMedic method."""
    from .baseline import run_baseline
    from .llm import LimitReached

    try:
        meta = run_baseline(ws.resolve(), _judge(model), model, log=typer.echo)
    except LimitReached as e:
        _fail(f"usage limit: {e}. Progress is saved; run the same command again later.", 4)
    typer.echo(f"Baseline   : {meta['findings']} findings from {meta['files']} files -> baseline/findings.json")
    typer.echo(f"Next       : rmeval judge {ws}")


@app.command()
def judge(ws: Path = typer.Argument(...), judge_model: str = JUDGE_OPT, second_judge_model: str = SECOND_OPT,
          decoys: int = typer.Option(8, help="Planted false claims to measure judge leniency (0 = skip)."),
          repomedic: Path | None = RM_OPT) -> None:
    """Fill undecided matches and triage (RepoMedic and baseline) with independent judges; decisions already made are kept."""
    from .judges import judge_decoys, judge_matches, judge_triage, make_decoys
    from .llm import LimitReached

    w = ws.resolve()
    js = _judges(judge_model, second_judge_model)
    idx = _rm(repomedic).index
    variants = ["repomedic"] + (["baseline"] if (w / "baseline" / "findings.json").exists() else [])
    try:
        n = sum(judge_matches(w, js[0], variant=v, log=typer.echo) for v in variants)
        if decoys:
            make_decoys(w, js[0], count=decoys, log=typer.echo)
            judge_decoys(w, js, idx, log=typer.echo)
        n += sum(judge_triage(w, js, idx, variant=v, log=typer.echo) for v in variants)
    except LimitReached as e:
        _fail(f"usage limit: {e}. Progress is saved; run the same command again later.", 4)
    except RuntimeError as e:
        _fail(e)
    typer.echo(f"Judged     : {n} decision(s). Next: rmeval spot-check {ws}, then rmeval score {ws}")


@app.command()
def rejudge(ws: Path = typer.Argument(...), reason: str = typer.Option(..., help="Why (recorded in the archive).")) -> None:
    """Archive the current triage/decoys/spot-check/score (committed) so the triage can be judged again."""
    from .rejudge import archive_triage

    dest = archive_triage(ws.resolve(), reason)
    typer.echo(f"Archived   : previous triage -> {dest} (committed). Next: rmeval judge {ws}")


@app.command("spot-check")
def spot_check_cmd(ws: Path = typer.Argument(...), rate: float = typer.Option(0.2, help="Share of judge decisions to sample."),
                   seed: int | None = typer.Option(None, help="Random seed (recorded either way).")) -> None:
    """Sample judge decisions for a person to confirm; the scoreboard reports the agreement rate."""
    from .spotcheck import make_spotcheck

    d = make_spotcheck(ws.resolve(), rate=rate, seed=seed)
    typer.echo(f"Sampled    : {len(d['items'])} of {d['pool_size']} judge decisions -> spotcheck.json (seed {d['seed']})")
    typer.echo(f"Next       : set person_agrees for each, then rmeval score {ws}")


@app.command()
def auto(
    ws: Path = typer.Argument(..., help="A workspace made by `rmeval init`."),
    model: str = typer.Option("sonnet", help="RepoMedic's model (and the baseline's)."),
    judge_model: str = JUDGE_OPT,
    second_judge_model: str = SECOND_OPT,
    use_baseline: bool = typer.Option(True, "--baseline/--no-baseline", help="Also score a plain 'find the bugs' prompt."),
    use_replay: bool = typer.Option(True, "--replay/--no-replay", help="Re-run saved experiments on fixes/latest (Docker)."),
    decoys: int = typer.Option(8, help="Planted false claims to measure judge leniency (0 = skip)."),
    spot_rate: float = typer.Option(0.2, help="Share of judge decisions sampled for a human spot-check."),
    poll_minutes: float = typer.Option(20, help="On a usage limit, retry every N minutes."),
    max_wait_hours: float = typer.Option(8, help="Give up after waiting this long in total."),
    fake: bool = typer.Option(False, hidden=True),
    repomedic: Path | None = RM_OPT,
) -> None:
    """Everything after init, unattended: run -> baseline -> key -> lock -> replay -> judges -> spot-check sample -> score."""
    from .auto import auto as run_auto

    js = _judges(judge_model, second_judge_model)
    base = _judge(model) if use_baseline else None
    try:
        s = run_auto(ws.resolve(), _rm(repomedic), js, model=model, fake_run=fake, use_replay=use_replay, baseline_call=base,
                     decoys=decoys, spot_rate=spot_rate, poll_minutes=poll_minutes, max_wait_hours=max_wait_hours,
                     log=typer.echo)
    except (RuntimeError, TimeoutError, GitError, FileExistsError) as e:
        _fail(e)
    _summary(s)
    typer.echo(f"Scoreboard : {ws / 'score.md'}")
    typer.echo(f"Then       : check spotcheck.json (person_agrees) and re-run rmeval score {ws}")


@app.command()
def status(ws: Path = typer.Argument(...)) -> None:
    """Show which steps are done and what to do next."""
    from .workspace import step_status

    nxt = None
    for name, done, how in step_status(ws.resolve()):
        typer.echo(f"  [{'x' if done else ' '}] {name}")
        if not done and nxt is None:
            nxt = how
    typer.echo(f"Next: {nxt}" if nxt else "All steps done.")


if __name__ == "__main__":
    app()
