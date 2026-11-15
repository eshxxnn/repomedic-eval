"""rmeval: replay real bug-fix history against RepoMedic.

  rmeval init <ws> --repo URL --before TAG --until TAG   clone, export old release, write rules
  rmeval run <ws>                                         scan the old release (black box), save results
  rmeval draft-key <ws>                                   list later commits + touched functions (key aid)
  rmeval lock-key <ws>                                    validate key.json and commit it
  rmeval score <ws>                                       matches -> triage -> scoreboard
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


@app.command()
def score(ws: Path = typer.Argument(...)) -> None:
    """Compare results with the locked key. Stops to ask for judgments (matches.json, triage.json)."""
    from .score import NeedsInput, score as do_score

    try:
        s = do_score(ws.resolve())
    except NeedsInput as e:
        typer.echo(f"Needs input: {e}. Fill it in, then run `rmeval score {ws}` again.")
        raise typer.Exit(3)
    except (RuntimeError, FileNotFoundError) as e:
        _fail(e)
    k = s["known_bugs"]
    typer.echo(f"Known bugs : {k['found']} of {k['total']} found, {k['found_proven']} Proven (+{k['found_proven_star']} Proven*)")
    typer.echo(f"Other      : {s['other_findings']}")
    typer.echo(f"Precision  : all {s['precision_all_findings']['precision']}, proven {s['precision_proven_findings']['precision']}")
    typer.echo("Wrote      : score.md, score.json (committed)")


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
