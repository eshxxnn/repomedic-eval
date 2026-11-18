"""score.md: failures first, conservative numbers with intervals. Holdout cases show summary numbers only."""

from __future__ import annotations


def _esc(x) -> str:
    return str(x).replace("|", "\\|").replace("\n", " ")


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def _ci(ci) -> str:
    lo, hi = (ci or (None, None))
    return "" if lo is None else f" (95% CI {lo * 100:.0f}–{hi * 100:.0f}%)"


def _num(x) -> str:
    return "n/a" if x is None else (f"{x:g}" if isinstance(x, (int, float)) else str(x))


def render(s: dict) -> str:
    p = s["provenance"]
    holdout = s.get("split") == "holdout"
    L = [f"# RepoMedic evaluation: {s['case']}", ""]
    banners = []
    if p.get("fake_run"):
        banners.append("**PLUMBING TEST ONLY.** The fake provider was used; these numbers say nothing about RepoMedic.")
    if p.get("key_written_after_all_runs") is False:
        banners.append("**ORDER OF EVENTS BROKEN:** the key was not written after every run. Do not trust this score.")
    if not p.get("key_reviewed_by_person"):
        banners.append("**Key not reviewed by a person.** Known bugs come from judges alone.")
    if s["review"]["status"] != "complete":
        banners.append(f"**Unreviewed:** the person's blind review is {s['review']['status']}. Judge-credited numbers "
                       "rest on calibration only.")
    if s["calibration"].get("status") != "done":
        banners.append("**Judges uncalibrated:** precision is reported on mechanical evidence only.")
    if s.get("memory_probe", {}).get("memorized_bugs"):
        banners.append(f"**Possible contamination:** the model recalled {', '.join(s['memory_probe']['memorized_bugs'])} "
                       "from memory. Recall is also shown without them.")
    L += [f"> {b}" for b in banners] + ([""] if banners else [])

    agg = s["aggregate"]
    vs = s.get("versus_best_baseline")
    L += ["## Summary", "| | |", "|---|---|",
          f"| Known-bug recall, mean / worst of {p['runs_scored']} run(s) | **{_pct(agg['recall']['mean'])} / {_pct(agg['recall']['worst'])}** |",
          f"| Precision (headline), mean / worst | **{_pct(agg['precision']['mean'])} / {_pct(agg['precision']['worst'])}** |"]
    if vs:
        L.append(f"| Against the best baseline (`{vs['best_baseline']}`) | RepoMedic wins **{vs['repomedic_wins']} of {vs['of']}** measures |")
    L += [f"| Eval version / judge version | {s['eval_version']} / `{s['judge_version']}` |", ""]

    for run in s["runs"]:
        L += _variant_section(run, holdout, title=f"RepoMedic, {run['variant'].replace('repomedic#', 'run ')}")

    if vs:
        L += ["## Against the best baseline", "",
              f"RepoMedic's worst run (`{vs['repomedic_run']}`) against the strongest baseline (`{vs['best_baseline']}`), "
              "both scored by exactly the same rules.", "",
              "| Measure | RepoMedic | Baseline | Better |", "|---|---|---|---|"]
        for r in vs["rows"]:
            L.append(f"| {r['metric']} | {_num(r['repomedic'])} | {_num(r['baseline'])} | {r['winner']} |")
        L.append("")
        L += ["| Baseline | Known bugs | Findings | Credited | Worth fixing | Precision | Notional cost |", "|---|---|---|---|---|---|---|"]
        for name, b in s["baselines"].items():
            bp, bk = b["precision"], b["known_bugs"]
            L.append(f"| {name} | {bk['found']} of {bk['total']} | {bp['findings']} | {bp['credited']} | {bp['worth_fixing']} | "
                     f"{_pct(bp['headline'])} | {_num(b['cost'].get('notional_usd'))} |")
        L.append("")
        if not holdout:
            for name, b in s["baselines"].items():
                L += _variant_section(b, holdout, title=f"Baseline: {name}", short=True)

    L += _setup(s)
    return "\n".join(L)


def _variant_section(v: dict, holdout: bool, title: str, short: bool = False) -> list[str]:
    k, pr, f = v["known_bugs"], v["precision"], v["failures"]
    L = [f"## {title}", ""]
    if not short:
        L += ["### Failures", ""]
        L.append(f"- **Missed known bugs: {len(f['missed_known_bugs'])} of {k['total']}**")
        if not holdout:
            for b in f["missed_known_bugs"]:
                L.append(f"  - {b['id']}{' (disputed)' if b['disputed'] else ''} `{', '.join(b['units'])}`: "
                         f"{_esc(b['wrong_behavior'])[:200]}. Why: {b['missed_reason']}")
        L.append(f"- **False Proven labels (failed audit, counted twice): {len(f['false_proven'])}**")
        if not holdout:
            for x in f["false_proven"]:
                L.append(f"  - `{x['where']}` {x['finding_id']}: {_esc(x['audit'])}")
        L.append(f"- **False alarms: {len(f['false_alarms'])}** "
                 f"({sum(1 for x in f['false_alarms'] if x['label'] == 'Proven')} of them labeled Proven)")
        if not holdout:
            for x in f["false_alarms"][:40]:
                L.append(f"  - `{x['where']}` [{x['label']}] {_esc(x['claim'])[:160]}: {_esc(x['why'])}")
        L.append(f"- Unverified claims (nobody could establish them): {len(f['unverified'])}")
        L.append(f"- Vague findings (no concrete trigger/behavior): {len(f['vague'])}")
        L.append(f"- Duplicates (same root cause, counted once): {len(f['duplicates'])}")
        if f.get("discarded_real_bugs"):
            L.append(f"- Real bugs RepoMedic itself labeled Disproven: {len(f['discarded_real_bugs'])}")
        L.append("")
    L += ["### Numbers", "| Measure | Result |", "|---|---|",
          f"| Known bugs found | **{k['found']} of {k['total']}** ({_pct(k['recall'])}){_ci(k['recall_ci'])} |",
          f"| … proven mechanically (fails before the fix, passes after) | {k['found_by_replay']} |",
          f"| … recall without bugs the model recalled from memory | {_pct(k['recall_without_memorized'])} |",
          f"| Findings | {pr['findings']} (+{pr['false_proven']} false-Proven penalty)"
          + (f"; precision estimated from a random sample of {pr['sampled']['judged']}" if pr.get("sampled") else "") + " |",
          f"| Credited unique defects | {pr['credited']} (by: {', '.join(f'{g} {n}' for g, n in pr['credited_by'].items()) or 'none'}) |",
          f"| **Precision, headline** ({pr['headline_basis']}) | **{_pct(pr['headline'])}** |",
          f"| Precision raw / leniency-corrected / mechanical evidence only | {_pct(pr['raw'])}{_ci(pr['raw_ci'])} / "
          f"{_pct(pr['corrected'])} / {_pct(pr['evidence_only'])} |",
          f"| Worth-fixing precision raw / corrected | {_pct(pr['worth_fixing_raw'])} / {_pct(pr['worth_fixing_corrected'])} |"]
    if v.get("proof_audit"):
        a = v["proof_audit"]
        L.append(f"| Proof audit of Proven findings | {a.get('passed', 0)} passed ({a.get('function_removal_checked', 0)} with the "
                 f"function-removal check), {a.get('failed', 0)} failed, {a.get('not_audited', 0)} not audited, of {a['proven']} |")
    if v.get("coverage"):
        c = v["coverage"]
        L.append(f"| Coverage (rmeval's inventory) | {c['inspected']} of {c['units']} functions inspected; "
                 f"{c['not_inventoried']} not inventoried by RepoMedic, {c['not_inspected']} not inspected |")
    L.append(f"| Notional cost | {_num(v['cost'].get('notional_usd'))} USD |")
    L.append("")
    if not holdout and not short:
        L += ["### Known bugs", "| Bug | Function | Wrong behavior | Result |", "|---|---|---|---|"]
        for b in k["bugs"]:
            flag = (" (disputed)" if b["disputed"] else "") + (" (recalled from memory)" if b["memorized"] else "")
            res = (f"found ({b['found_by']}; {b['best_label'] or ''})" if b["found"] else f"missed: {_esc(b['missed_reason'])}")
            L.append(f"| {b['id']}{flag} | `{', '.join(b['units'])}` | {_esc(b['wrong_behavior'])[:200]} | {res} |")
        L.append("")
    return L


def _setup(s: dict) -> list[str]:
    p, cal, rv = s["provenance"], s["calibration"], s["review"]
    rm = p.get("repomedic") or {}
    L = ["## Setup and checks",
         f"- Repository: {p['repo']}; scanned `{p['release']}`; known bugs from fixes up to `{p['fixes_until']}`; "
         f"latest `{p['latest']}`; split **{s['split']}**; kind {s['kind']}",
         f"- RepoMedic commit `{(rm.get('commit') or 'unknown')[:12]}`" + (" (with uncommitted changes)" if rm.get("dirty") else "")
         + f", model `{p.get('model')}`, runs {p['runs_scored']} of {p['runs_declared']} declared",
         f"- Key: {p['key_written_by']}; written after every run: {p['key_written_after_all_runs']}; "
         f"reviewed by a person: {'yes' if p['key_reviewed_by_person'] else '**no**'}; {s['excluded_commits']} commits excluded",
         f"- Judge models: {', '.join(p.get('judge_models') or []) or 'n/a'}"]
    if cal.get("status") == "done":
        fa, it, kb = cal.get("false_accept", {}), cal.get("intended", {}), cal.get("known_bug", {})
        L.append(f"- Calibration: judges credited **{fa.get('credited')} of {fa.get('n')}** planted non-defects "
                 f"({_pct(fa.get('rate'))}{_ci(fa.get('ci'))}); of these, intended behavior {it.get('credited')} of {it.get('n')}; "
                 f"known bugs credited {kb.get('credited')} of {kb.get('n')}")
    else:
        L.append(f"- Calibration: {cal.get('status')}")
    L.append(f"- Person's blind review: {rv['status']}" + (f", {rv['done']} of {rv['sampled']} done; agreement "
                                                         f"{_pct(rv.get('agreement'))}, kappa {_num(rv.get('kappa'))}"
                                                         if rv['status'] != 'not done' else ""))
    mp = s.get("memory_probe", {})
    L.append(f"- Memory probe: {mp.get('status') or ('recalled: ' + (', '.join(mp.get('memorized_bugs') or []) or 'nothing specific'))}")
    L.append("")
    return L
