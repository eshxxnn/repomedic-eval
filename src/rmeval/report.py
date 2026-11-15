"""score.md: the human-readable scoreboard."""

from __future__ import annotations

VERDICT_LABEL = {"real_significant": "real, significant", "real_minor": "real, minor", "design_choice": "design choice",
                 "not_a_bug": "not a bug", "unsure": "unsure"}


def _esc(x) -> str:
    return str(x).replace("|", "\\|").replace("\n", " ")


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def _v(counts: dict, key: str) -> int:
    return counts.get(key, 0)


def render(s: dict, triage_items: list[dict], findings_by_id: dict) -> str:
    p, k, o = s["provenance"], s["known_bugs"], s["other_findings"]
    pa, pp = s["precision_all_findings"], s["precision_proven_findings"]
    rm = p.get("repomedic") or {}
    sc = s.get("spot_check") or {"status": "not done"}
    cal = s.get("judge_calibration") or {"status": "not done"}
    lines = [f"# RepoMedic evaluation: {s['case']}", ""]
    if p.get("fake_run"):
        lines += ["> **PLUMBING TEST ONLY.** This run used the fake provider; these numbers say nothing about RepoMedic.", ""]
    order = {True: "yes (verified from this workspace's git history)", False: "**NO, the order of events is broken**",
             None: "unknown"}[p.get("key_written_after_run")]
    spot = "not done" if sc["status"] == "not done" else (
        f"{sc['checked']} of {sc['sampled']} sampled judge decisions checked by a person"
        + (f", agreement {_pct(sc['agreement'])}" if sc.get("agreement") is not None else ""))
    if cal["status"] == "done":
        calib = (f"judges called **{cal['accepted_as_real']} of {cal['decoys']}** planted false claims real "
                 f"({_pct(cal['acceptance_rate'])} leniency; lower is better)")
    else:
        calib = cal["status"]
    decisions = ", ".join(f"{who}: {n}" for who, n in sorted(s.get("decisions_by", {}).items()))
    v = o["verdicts"]
    lines += [
        "## Setup",
        f"- Repository: {p['repo']}",
        f"- Scanned release: `{p['release']}`; known bugs = fixes up to `{p['fixes_until']}`; latest = `{p['latest']}`",
        f"- RepoMedic commit: `{(rm.get('commit') or 'unknown')[:12]}`" + (" (with uncommitted changes)" if rm.get("dirty") else ""),
        f"- Run: `{p['run_id']}`, model `{p.get('model')}`",
        f"- Answer key written by: {p.get('key_written_by')}; written after the run and locked before comparison: {order}",
        f"- Decisions by: {decisions or 'n/a'}",
        f"- Judge calibration (decoys): {calib}",
        f"- Human spot-check: {spot}",
        f"- Coverage: {s['coverage']['units_inspected']} of {s['coverage']['units_inventoried']} functions inspected",
        "",
        "## Headline",
        "| Measure | Result |",
        "|---|---|",
        f"| Known bugs found | **{k['found']} of {k['total']}** ({_pct(k['recall'])}) |",
        f"| … of which Proven | {k['found_proven']} (+{k['found_proven_star']} Proven*) |",
        f"| … confirmed mechanically (experiment passes on the maintainers' fix) | {k.get('confirmed_by_replay', 0)} |",
        f"| … found but not yet proven / disproven | {k['found_not_yet_proven']} / {k['found_but_disproven']} |",
        f"| Other findings | {o['total']} |",
        f"| … real, significant / real, minor | {_v(v, 'real_significant')} / {_v(v, 'real_minor')} |",
        f"| … design choice / not a bug / unsure | {_v(v, 'design_choice')} / {_v(v, 'not_a_bug')} / {_v(v, 'unsure')} |",
        f"| … fixed later, confirmed by replay | {o.get('fixed_later_confirmed_by_replay', 0)} |",
        f"| … judges disagreed (counted as unsure) | {o.get('judges_disagreed', 0)} |",
        f"| **Precision: any real defect** | **{_pct(pa['precision_any_defect'])}** ({pa['real']} real, {pa['false_alarms']} false, {pa['unsure']} unsure) |",
        f"| **Precision: worth fixing** (known bugs + significant) | **{_pct(pa['precision_worth_fixing'])}** |",
    ]
    if pp:
        lines.append(f"| Proven findings: any defect / worth fixing / false alarms | {_pct(pp['precision_any_defect'])} / "
                     f"{_pct(pp['precision_worth_fixing'])} / **{o['proven_false_alarms']}** |")
    lines += [f"| Fix commits excluded by the rules | {s['excluded_commits']} |", ""]

    b = s.get("baseline")
    if b:
        lines += ["## Compared with a plain prompt", ""]
        if b.get("status") != "scored":
            lines += [f"Baseline: {b.get('status')}", ""]
        else:
            bk, bp, bm = b["known_bugs"], b["precision_all_findings"], b.get("meta", {})
            lines += [
                f"Baseline: the same model (`{bm.get('model')}`) asked to \"find the bugs\" in each file, with no RepoMedic method. "
                "Both are judged by the same judges; only RepoMedic has sandbox proofs and replay.",
                "",
                "| | RepoMedic | Plain prompt |",
                "|---|---|---|",
                f"| Known bugs found | {k['found']} of {k['total']} | {bk['found']} of {bk['total']} |",
                f"| Findings reported | {pa['findings']} | {bp['findings']} |",
                f"| Real defects (any) | {pa['real']} | {bp['real']} |",
                f"| Worth fixing (known + significant) | {pa['real_significant']} | {bp['real_significant']} |",
                f"| False alarms | {pa['false_alarms']} | {bp['false_alarms']} |",
                f"| Precision: any defect | {_pct(pa['precision_any_defect'])} | {_pct(bp['precision_any_defect'])} |",
                f"| Precision: worth fixing | {_pct(pa['precision_worth_fixing'])} | {_pct(bp['precision_worth_fixing'])} |",
                f"| Findings proven by running code | {pp['findings'] if pp else 'n/a'} | 0 |",
                "",
            ]
            if bm.get("after_key_locked"):
                lines += ["Note: this baseline ran after the answer key was locked. Its prompts contain only the scanned "
                          "release's files, so it could not see the key.", ""]

    lines += ["## Known bugs", "| Bug | Function | Wrong behavior | Result |", "|---|---|---|---|"]
    for bug in s["bugs"]:
        if bug["found"]:
            result = f"found: {bug['best_label']}" + (" (confirmed by replay)" if bug.get("confirmed_by_replay") else "")
        else:
            result = f"missed: {_esc(bug['missed_reason'])}"
        lines.append(f"| {bug['id']} | `{', '.join(bug['units'])}` | {_esc(bug['wrong_behavior'])} | {result} |")
    lines += ["", "## Other findings", "| Where | Finding | Label | Verdict | Status | Decided by | Note |",
              "|---|---|---|---|---|---|---|"]
    order_key = {"real_significant": 0, "real_minor": 1, "unsure": 2, "design_choice": 3, "not_a_bug": 4}
    for t in sorted(triage_items, key=lambda i: order_key.get(i.get("verdict"), 9)):
        verdict = VERDICT_LABEL.get(t.get("verdict"), t.get("verdict"))
        if t.get("judges_disagreed"):
            verdict += " (judges disagreed)"
        if t.get("replay_fixed"):
            verdict += "; replay: fixed later"
        lines.append(f"| `{t['where']}` | {_esc(t['finding'])} | {t['finding_label']} | {verdict} | {t.get('status')} | "
                     f"{t.get('decided_by') or ''} | {_esc(t.get('note', ''))[:400]} |")
    lines.append("")
    return "\n".join(lines)
