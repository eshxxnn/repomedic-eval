"""score.md: the human-readable scoreboard."""

from __future__ import annotations


def _esc(x) -> str:
    return str(x).replace("|", "\\|").replace("\n", " ")


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def render(s: dict, triage_items: list[dict], findings_by_id: dict) -> str:
    p, k, o = s["provenance"], s["known_bugs"], s["other_findings"]
    pa, pp = s["precision_all_findings"], s["precision_proven_findings"]
    rm = p.get("repomedic") or {}
    lines = [f"# RepoMedic evaluation: {s['case']}", ""]
    if p.get("fake_run"):
        lines += ["> **PLUMBING TEST ONLY.** This run used the fake provider; these numbers say nothing about RepoMedic.", ""]
    order = {True: "yes (verified from this workspace's git history)", False: "**NO, the order of events is broken**",
             None: "unknown"}[p.get("key_written_after_run")]
    lines += [
        "## Setup",
        f"- Repository: {p['repo']}",
        f"- Scanned release: `{p['release']}`; known bugs = fixes up to `{p['fixes_until']}`; latest = `{p['latest']}`",
        f"- RepoMedic commit: `{(rm.get('commit') or 'unknown')[:12]}`" + (" (with uncommitted changes)" if rm.get("dirty") else ""),
        f"- Run: `{p['run_id']}`, model `{p.get('model')}`",
        f"- Answer key written after the run and locked before comparison: {order}",
        f"- Coverage: {s['coverage']['units_inspected']} of {s['coverage']['units_inventoried']} functions inspected",
        "",
        "## Headline",
        "| Measure | Result |",
        "|---|---|",
        f"| Known bugs found | **{k['found']} of {k['total']}** ({_pct(k['recall'])}) |",
        f"| … of which Proven | {k['found_proven']} (+{k['found_proven_star']} Proven*) |",
        f"| … found but not yet proven / disproven | {k['found_not_yet_proven']} / {k['found_but_disproven']} |",
        f"| Other real bugs found (still present / fixed later) | {o['still_present']} / {o['fixed_later']} |",
        f"| False alarms (all findings) | {pa['false_alarms']} (precision {_pct(pa['precision'])}) |",
        f"| **False alarms among Proven findings** | **{o['proven_false_alarms']}** (Proven precision {_pct(pp['precision'])}) |",
        f"| Unsure | {pa['unsure']} |",
        f"| Fix commits excluded by the rules | {s['excluded_commits']} |",
        "",
        "## Known bugs",
        "| Bug | Function | Wrong behavior | Result |",
        "|---|---|---|---|",
    ]
    for b in s["bugs"]:
        result = f"found: {b['best_label']}" if b["found"] else f"missed: {_esc(b['missed_reason'])}"
        lines.append(f"| {b['id']} | `{', '.join(b['units'])}` | {_esc(b['wrong_behavior'])} | {result} |")
    lines += ["", "## Other findings", "| Where | Finding | Label | Verdict | Note |", "|---|---|---|---|---|"]
    for t in triage_items:
        lines.append(f"| `{t['where']}` | {_esc(t['finding'])} | {t['finding_label']} | {t['verdict']} | {_esc(t.get('note', ''))} |")
    lines.append("")
    return "\n".join(lines)
