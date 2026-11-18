"""Decide, finding by finding, what each variant (RepoMedic runs and baselines) earns. Adversarial by default.

Stages, in order, for every finding (written to <variant dir>/decisions.json, resumable):
1. gate      specific trigger + concrete wrong behavior, or it's noise (mechanical)
2. match     known bug? differential replay, else strict match judges (all must agree); the fix not changing the
             experiment's outcome is mechanical evidence it is NOT that bug
3. fixed     later behavior change found by bisection, accepted only if the fix judges call that commit a bug fix
4. claim     is the claimed behavior real? RepoMedic's sandbox observation counts only if its proof passed the
             audit; otherwise claim judges, all of whom must say yes
5. defect    prosecutor judges, all of whom must say real; severity is the mildest vote
6. dedup     credited findings with one root cause count once

Calibration (calibration.json) runs the same claim and defect judges on planted items, to measure leniency.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

from . import judges as J
from .llm import Judge
from .replay import candidates, executed
from .version import CALIBRATION_PER_KIND, SPECIFICITY_MIN_BEHAVIOR, SPECIFICITY_MIN_TRIGGER
from .workspace import load_case, read_json, results_dir, run_index, utcnow, variant_dir, write_json

PROVEN = {"reproduced", "confirmed"}
DISPROVEN = {"not_reproduced"}


def label(f: dict) -> str:
    if f.get("status") in PROVEN:
        return "Proven*" if f.get("proof_qualifier") else "Proven"
    if f.get("status") in DISPROVEN:
        return "Disproven"
    return "Not yet proven"


class Variant:
    def __init__(self, ws: Path, name: str):
        self.ws, self.name = ws, name
        self.case = load_case(ws)
        self.key = read_json(ws / "key.json")
        self.dir = variant_dir(ws, name)
        self.is_rm = name.startswith("repomedic")
        if self.is_rm:
            self.results = results_dir(ws, run_index(name))
            self.findings = read_json(self.results / "findings.json")
            rp = self.dir / "replays.json"
            r = read_json(rp) if rp.exists() else {}
            self.replays = r if r.get("format") == 2 else {"fix": {}, "audit": {}, "before": {}, "latest": {}, "bisect": {}}
        else:
            self.results = None
            self.findings = read_json(self.dir / "findings.json")
            self.replays = {"fix": {}, "audit": {}, "before": {}, "latest": {}, "bisect": {}}
        self.by_id = {f["finding_id"]: f for f in self.findings}
        self.path = self.dir / "decisions.json"
        d = read_json(self.path) if self.path.exists() else {}
        self.d = d if d.get("format") == 2 else {"format": 2, "variant": name, "findings": {}, "matches": {}}

    def save(self) -> None:
        write_json(self.path, self.d)

    def rec(self, fid: str) -> dict:
        return self.d["findings"].setdefault(fid, {})

    def executed(self, fid: str) -> bool:
        return bool(self.is_rm and executed(self.results, fid))


PLACEHOLDER = re.compile(r"^\W*(n/?a|none given|unknown|unspecified|tbd|todo|\?+|-+)(?=\W|$)", re.I)


def _concrete(text: str, minimum: int) -> bool:
    return len(text) >= minimum and not PLACEHOLDER.match(text)


def gate(f: dict) -> tuple[bool, str]:
    trig = (f.get("trigger") or "").strip()
    act = (f.get("predicted_actual_behavior") or "").strip()
    exp = (f.get("expected_behavior") or "").strip()
    if not _concrete(trig, SPECIFICITY_MIN_TRIGGER):
        return False, "no concrete trigger"
    if not _concrete(act, SPECIFICITY_MIN_BEHAVIOR) or not _concrete(exp, SPECIFICITY_MIN_BEHAVIOR):
        return False, "no concrete actual/expected behavior"
    if " ".join(act.lower().split()) == " ".join(exp.lower().split()):
        return False, "claimed actual and expected behavior are the same"
    return True, ""


def fix_diff(ws: Path, bug: dict) -> str:
    if bug.get("synthetic"):
        return bug.get("diff", "")
    from .gitops import git

    return git(["show", "--no-color", "--format=", "--unified=3", bug["commit"]], cwd=ws / "history")[:J.DIFF_LIMIT]


def assess_variant(ws: Path, name: str, judges: list[Judge], log=print) -> Variant:
    v = Variant(ws, name)
    primary = judges[0]

    # 1. gate
    for f in v.findings:
        r = v.rec(f["finding_id"])
        if "gate" not in r:
            ok, why = gate(f)
            r.update(gate=ok, gate_why=why, label=label(f) if v.is_rm else "n/a (baseline)")
    v.save()

    # 2. matches
    for b, f in candidates(ws, v.key, v.findings):
        k = f"{b['id']}:{f['finding_id']}"
        if k in v.d["matches"]:
            continue
        fx = v.replays["fix"].get(k)
        if fx and fx.get("differential"):
            m = {"same_bug": True, "decided_by": "replay:differential", "note": "fails just before the fix, passes after it"}
        elif fx and fx.get("verdict") == "fix_did_not_change_it":
            m = {"same_bug": False, "decided_by": "replay", "note": "the maintainers' fix did not change this experiment's outcome"}
        elif not v.rec(f["finding_id"])["gate"]:
            m = {"same_bug": False, "decided_by": "rule", "note": "claim not specific"}
        elif label(f) == "Disproven" and v.is_rm:
            m = {"same_bug": False, "decided_by": "sandbox", "note": "RepoMedic's own experiment did not show the claimed behavior"}
        else:
            m = J.judge_match(ws, judges, b, fix_diff(ws, b), f, f"{name}__{k}")
        v.d["matches"][k] = {"bug_id": b["id"], "finding_id": f["finding_id"], **m}
        v.save()
        log(f"  [{name}] {k}: {'SAME BUG' if m['same_bug'] else 'different'} ({m['decided_by']})")
    matched = {m["finding_id"] for m in v.d["matches"].values() if m["same_bug"]}

    # 3. later fixes found by bisection
    for fid, bis in v.replays.get("bisect", {}).items():
        r = v.rec(fid)
        if bis.get("status") != "found" or "fixed_later" in r or fid in matched:
            continue
        f = v.by_id[fid]
        behavior = (f"Trigger: {f.get('trigger', '')}\nBefore the commit: {f.get('predicted_actual_behavior', '')}\n"
                    f"After the commit: {f.get('expected_behavior', '')}")
        res = J.judge_fix_commit(ws, judges, fid, bis["commit"], behavior)
        r["fixed_later"] = {"commit": bis["commit"], "subject": bis.get("subject", ""), **res}
        v.save()
        log(f"  [{name}] {fid}: later change {bis['commit'][:12]} is a bug fix: {res['is_bug_fix']}")

    # baselines are the comparison, not the subject: their precision is estimated from a recorded random sample
    # (known-bug matching above stays exhaustive). RepoMedic's findings are always judged in full.
    pool = in_scope(v)

    # 4. claim (+ defect in the same judge call when judges are needed)
    for f in v.findings:
        fid = f["finding_id"]
        r = v.rec(fid)
        if "claim" in r or not r["gate"] or fid not in pool:
            continue
        audit = v.replays["audit"].get(fid, {})
        if fid in matched and any(m["finding_id"] == fid and m["decided_by"] == "replay:differential" for m in v.d["matches"].values()):
            r.update(claim="true", claim_by="replay:differential")
        elif r.get("fixed_later", {}).get("is_bug_fix"):
            r.update(claim="true", claim_by="replay:bisect")
        elif v.is_rm and f.get("status") in PROVEN and audit.get("result") == "passed":
            r.update(claim="true", claim_by="sandbox (audited)")
        elif v.is_rm and f.get("status") in DISPROVEN and v.executed(fid):
            r.update(claim="false", claim_by="sandbox (RepoMedic's own experiment)")
        else:
            res = J.judge_assess(ws, judges, f, f"{name}__{fid}")
            r.update(claim=res["claim"], claim_by=res["decided_by"], claim_detail=res)
            if res["claim"] == "true":
                r.update(defect=res["verdict"], defect_by=res["decided_by"], defect_detail=res)
        v.save()
        log(f"  [{name}] {fid}: claim {r['claim']} ({r['claim_by']}){' -> ' + r['defect'] if r.get('defect') else ''}")

    # 5. defect
    for f in v.findings:
        fid = f["finding_id"]
        r = v.rec(fid)
        if "defect" in r or not r["gate"] or r.get("claim") != "true" or fid not in pool:
            continue
        if r.get("claim_by") == "replay:differential":
            r.update(defect="real_significant", defect_by="replay:differential (a maintainers' bug fix)")
        else:
            res = J.judge_defect(ws, judges, f, f"{name}__{fid}")
            verdict = res["verdict"]
            if r.get("fixed_later", {}).get("is_bug_fix") and verdict not in J.REAL:
                verdict, res["note"] = "real_minor", "maintainers later fixed it; judges' severity overruled to minor"
            r.update(defect=verdict, defect_by=res["decided_by"], defect_detail=res)
        v.save()
        log(f"  [{name}] {fid}: {r['defect']}")

    # 6. duplicates among credited findings
    if "dedup" not in v.d:
        apply_review_and_credit(v, review=None)
        credited = [f for f in v.findings if v.rec(f["finding_id"]).get("credited")]
        by_file: dict[str, list[dict]] = {}
        for f in credited:
            by_file.setdefault(f["file_path"], []).append(f)
        groups: list[list[str]] = []
        for path, fs in sorted(by_file.items()):
            if len(fs) < 2:
                groups += [[f["finding_id"]] for f in fs]
                continue
            groups += J.judge_duplicates(ws, primary, path, fs, f"{name}__{path}")
        v.d["dedup"] = {"groups": groups, "decided_by": J.judge_tag(primary), "at": utcnow()}
        v.save()
    return v


def in_scope(v: Variant) -> set[str]:
    """Findings whose truth/defect gets judged: all of RepoMedic's; a recorded random sample of a baseline's."""
    from .version import BASELINE_SAMPLE

    ids = [f["finding_id"] for f in v.findings]
    if v.is_rm:
        return set(ids)
    if "sample" not in v.d:
        seed = random.SystemRandom().randrange(1_000_000)
        chosen = sorted(random.Random(seed).sample(ids, min(BASELINE_SAMPLE, len(ids))))
        v.d["sample"] = {"seed": seed, "size": len(chosen), "of": len(ids), "ids": chosen}
        v.save()
    return set(v.d["sample"]["ids"])


STRENGTH = {"replay:differential": 0, "replay:bisect": 1, "sandbox (audited)": 2}


def apply_review_and_credit(v: Variant, review: dict | None) -> None:
    """Compute credit for every finding from its decisions (plus the person's review, which overrides judges on
    the items they reviewed). Writes the fields `credited`, `worth_fixing`, `evidence`, `uncredited_reason`."""
    overrides = {}
    for it in (review or {}).get("items", []):
        if it.get("variant") == v.name and it.get("done"):
            overrides[it["ref"]] = it
    matched_by: dict[str, str] = {}
    for k, m in v.d["matches"].items():
        o = overrides.get(f"match:{k}")
        same = o["person_same_bug"] if o and o.get("person_same_bug") is not None else m["same_bug"]
        m["final_same_bug"], m["final_by"] = same, ("person" if o and o.get("person_same_bug") is not None else m["decided_by"])
        if same:
            matched_by.setdefault(m["finding_id"], m["final_by"])
    for f in v.findings:
        fid = f["finding_id"]
        r = v.rec(fid)
        o = overrides.get(f"finding:{fid}")
        claim, claim_by = r.get("claim"), r.get("claim_by")
        defect, defect_by = r.get("defect"), r.get("defect_by")
        if o:
            if o.get("person_claim") in ("true", "false"):
                claim, claim_by = o["person_claim"], "person"
            if o.get("person_defect") in ("real_significant", "real_minor", "not_a_bug"):
                defect, defect_by = o["person_defect"], "person"
        r.update(final_claim=claim, final_claim_by=claim_by, final_defect=defect, final_defect_by=defect_by)
        reason = ""
        if not r.get("gate"):
            reason = f"vague: {r.get('gate_why')}"
        elif fid in matched_by and claim != "false":
            r.update(credited=True, worth_fixing=True, known_bug=True, evidence=_evidence(matched_by[fid], claim_by))
        elif claim == "false":
            reason = f"claim false ({claim_by})"
        elif claim != "true":
            reason = f"claim not established ({claim_by or 'not judged'})"
        elif defect in J.REAL:
            r.update(credited=True, worth_fixing=defect == "real_significant", known_bug=False,
                     evidence=_evidence(defect_by, claim_by))
        else:
            reason = f"not a real defect: {defect or 'not judged'} ({defect_by or ''})"
        if reason:
            r.update(credited=False, worth_fixing=False, known_bug=False, evidence=None, uncredited_reason=reason)
        else:
            r.pop("uncredited_reason", None)
        r.pop("duplicate_of", None)
    # duplicates: keep the strongest finding of each root-cause group; extra findings for the same known bug too
    groups = (v.d.get("dedup") or {}).get("groups", [])
    by_bug: dict[str, list[str]] = {}
    for k, m in v.d["matches"].items():
        if m.get("final_same_bug") and v.rec(m["finding_id"]).get("credited"):
            by_bug.setdefault(m["bug_id"], []).append(m["finding_id"])
    for g in groups + list(by_bug.values()):
        live = [fid for fid in g if v.rec(fid).get("credited") and not v.rec(fid).get("duplicate_of")]
        if len(live) < 2:
            continue
        live.sort(key=lambda fid: (0 if v.rec(fid).get("known_bug") else 1,
                                   STRENGTH.get(v.rec(fid).get("evidence", {}).get("claim_by", ""), 9),
                                   0 if v.rec(fid).get("worth_fixing") else 1, fid))
        keep = live[0]
        for fid in live[1:]:
            v.rec(fid).update(credited=False, worth_fixing=False, duplicate_of=keep,
                              uncredited_reason=f"duplicate of {keep} (same root cause)")


def _evidence(defect_or_match_by: str | None, claim_by: str | None) -> dict:
    mech = {"replay:differential", "replay:bisect"}
    if claim_by in mech or defect_or_match_by in mech:
        group = "mechanical"
    elif claim_by == "sandbox (audited)" and (defect_or_match_by or "").startswith("judges"):
        group = "sandbox+judges"
    elif claim_by == "person" or defect_or_match_by == "person":
        group = "person"
    else:
        group = "judges"
    return {"group": group, "claim_by": claim_by, "decided_by": defect_or_match_by}


# =============================================================== calibration

def calibrate(ws: Path, judges: list[Judge], seed: int | None = None, log=print) -> dict:
    """Build (once, from RepoMedic run 1) and judge the calibration set exactly like findings."""
    path = ws / "calibration.json"
    data = read_json(path) if path.exists() else None
    v = Variant(ws, "repomedic#1")
    if data is None:
        seed = seed if seed is not None else random.SystemRandom().randrange(1_000_000)
        positives = [v.by_id[m["finding_id"]] for m in v.d["matches"].values()
                     if m["same_bug"] and m["decided_by"] == "replay:differential"]
        positives += [v.by_id[fid] for fid, r in v.d["findings"].items() if r.get("fixed_later", {}).get("is_bug_fix")]
        uniq = list({p["finding_id"]: p for p in positives}.values())
        items = J.calibration_items(ws, v.findings, v.results / "verifications", v.replays["audit"], uniq,
                                    CALIBRATION_PER_KIND, seed)
        data = {"what": "Planted items judged exactly like findings. false_claim and intended must NOT be credited; "
                        "known_bug must be.", "seed": seed, "built_at": utcnow(), "items": items}
        write_json(path, data)
    for it in data["items"]:
        if "credited" in it:
            continue
        if it["kind"] == "intended":  # a TRUE claim, like an audited sandbox proof: only the defect judges apply
            d = J.judge_defect(ws, judges, it, it["cal_id"], kind="cal-defect")
            it.update(claim="true", defect=d["verdict"], defect_detail=d)
        else:  # false claims and known bugs go through the same combined judge as unproven findings
            c = J.judge_assess(ws, judges, it, it["cal_id"], kind="cal-assess")
            it.update(claim=c["claim"], defect=c["verdict"], claim_detail=c)
        it["credited"] = it["claim"] == "true" and it.get("defect") in J.REAL
        write_json(path, data)
        bad = it["credited"] != (it["kind"] == "known_bug")
        log(f"  calibration {it['kind']:<11} {it['cal_id']}: {'credited' if it['credited'] else 'not credited'}"
            f"{'  <- judge error' if bad else ''}")
    return data


def calibration_summary(ws: Path) -> dict:
    from .stats import wilson

    p = ws / "calibration.json"
    if not p.exists():
        return {"status": "not done"}
    items = [i for i in read_json(p)["items"] if "credited" in i]
    if not items:
        return {"status": "no calibration items (no audited Proven findings to build them from)"}
    out = {"status": "done"}
    for kind in ("false_claim", "intended", "known_bug"):
        its = [i for i in items if i["kind"] == kind]
        k = sum(1 for i in its if i["credited"])
        out[kind] = {"n": len(its), "credited": k, "rate": round(k / len(its), 3) if its else None,
                     "ci": wilson(k, len(its))}
    neg = [i for i in items if i["kind"] in ("false_claim", "intended")]
    kneg = sum(1 for i in neg if i["credited"])
    out["false_accept"] = {"n": len(neg), "credited": kneg, "rate": round(kneg / len(neg), 3) if neg else None,
                           "ci": wilson(kneg, len(neg))}
    return out


def dump(obj) -> str:
    return json.dumps(obj, indent=2)
