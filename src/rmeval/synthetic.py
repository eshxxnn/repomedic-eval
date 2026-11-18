"""Synthetic cases: realistic bugs injected into a clean release, with exact ground truth and no chance that the
model remembers them. Reported as a SEPARATE recall number, never mixed with real-bug recall (injected bugs are
usually easier and look different from real ones).

One mutation per chosen function (Python for now), each in a different function:
  flipped comparison (< <=, > >=, == !=, is / is not, in / not in), and/or swap, dropped `not`,
  off-by-one integer constant in a comparison or index, + / - swap.
RepoMedic only sees target/ (the mutated release, no history). The key is mechanical: each mutant's function and
change. "Fix" for mutant i = the mutated release with only mutant i reverted, so differential replay works exactly
as for real bugs. Equivalent mutants (no behavior change) can't be ruled out; they count as misses (harsh, noted).
"""

from __future__ import annotations

import ast
import difflib
import random
import shutil
from dataclasses import asdict
from pathlib import Path

from . import gitops
from .workspace import IGNORED, Case, own_units, read_json, rules_text, save_case, utcnow, write_json

CMP_SWAP = {ast.Lt: ("<", "<="), ast.LtE: ("<=", "<"), ast.Gt: (">", ">="), ast.GtE: (">=", ">"),
            ast.Eq: ("==", "!="), ast.NotEq: ("!=", "=="), ast.Is: (" is ", " is not "), ast.IsNot: (" is not ", " is "),
            ast.In: (" in ", " not in "), ast.NotIn: (" not in ", " in ")}


def _sites(fn: ast.AST, lines: list[str]) -> list[dict]:
    out = []
    for n in ast.walk(fn):
        if getattr(n, "lineno", None) != getattr(n, "end_lineno", None):
            continue
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in CMP_SWAP:
            old, new = CMP_SWAP[type(n.ops[0])]
            lo, hi = n.left.end_col_offset, n.comparators[0].col_offset
            out.append({"line": n.lineno, "start": lo, "end": hi, "old": old.strip(), "new": new.strip(), "op": "comparison"})
            c = n.comparators[0]
            if isinstance(c, ast.Constant) and type(c.value) is int and c.lineno == n.lineno:
                out.append({"line": n.lineno, "start": c.col_offset, "end": c.end_col_offset, "old": str(c.value),
                            "new": str(c.value + 1), "op": "off-by-one", "exact": True})
        elif isinstance(n, ast.BoolOp) and len(n.values) == 2:
            old, new = ("and", "or") if isinstance(n.op, ast.And) else ("or", "and")
            out.append({"line": n.lineno, "start": n.values[0].end_col_offset, "end": n.values[1].col_offset,
                        "old": old, "new": new, "op": "boolean"})
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            out.append({"line": n.lineno, "start": n.col_offset, "end": n.operand.col_offset, "old": "not", "new": "",
                        "op": "dropped not"})
        elif isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Sub)) and not isinstance(n.left, ast.Constant) \
                and isinstance(n.right, ast.Constant) and isinstance(n.right.value, (int, float)):
            old, new = ("+", "-") if isinstance(n.op, ast.Add) else ("-", "+")
            out.append({"line": n.lineno, "start": n.left.end_col_offset, "end": n.right.col_offset, "old": old,
                        "new": new, "op": "arithmetic"})
        elif isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and type(n.slice.value) is int:
            s = n.slice
            out.append({"line": n.lineno, "start": s.col_offset, "end": s.end_col_offset, "old": str(s.value),
                        "new": str(s.value + 1), "op": "off-by-one index", "exact": True})
    return out


def _apply(line: str, site: dict) -> str | None:
    seg = line[site["start"]:site["end"]]
    if site.get("exact"):
        if seg != site["old"]:
            return None
        return line[:site["start"]] + site["new"] + line[site["end"]:]
    if site["op"] == "dropped not":
        if not seg.startswith("not"):
            return None
        return line[:site["start"]] + line[site["end"]:]
    idx = seg.find(site["old"])
    if idx < 0:
        return None
    new_seg = seg[:idx] + site["new"] + seg[idx + len(site["old"]):]
    if site["op"] in ("comparison", "boolean") and site["new"].isalpha():
        new_seg = new_seg if new_seg.startswith(" ") and new_seg.endswith(" ") else f" {new_seg.strip()} "
    return line[:site["start"]] + new_seg + line[site["end"]:]


def plan_mutations(target: Path, units: list[dict], count: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    py = [u for u in units if u["language"] == "python" and u["kind"] == "function"
          and u["end_line"] - u["start_line"] >= 3]
    rng.shuffle(py)
    chosen, used_files_lines = [], set()
    trees: dict[str, tuple[ast.AST, list[str]]] = {}
    for u in py:
        if len(chosen) >= count:
            break
        path = u["source_path"]
        if path not in trees:
            text = (target / path).read_text(encoding="utf-8")
            trees[path] = (ast.parse(text), text.splitlines(keepends=True))
        tree, lines = trees[path]
        fn = next((n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.lineno == u["def_line"]), None)
        if fn is None:
            continue
        nested = [(x.lineno, x.end_lineno or x.lineno) for x in ast.walk(fn)
                  if x is not fn and isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))]
        sites = [s for s in _sites(fn, lines) if s["line"] > fn.lineno and (path, s["line"]) not in used_files_lines
                 and not any(a <= s["line"] <= b for a, b in nested)]
        rng.shuffle(sites)
        for s in sites:
            old_line = lines[s["line"] - 1]
            new_line = _apply(old_line, s)
            if not new_line or new_line == old_line:
                continue
            trial = lines[:]
            trial[s["line"] - 1] = new_line
            try:
                ast.parse("".join(trial))
            except SyntaxError:
                continue
            lines[s["line"] - 1] = new_line
            used_files_lines.add((path, s["line"]))
            chosen.append({"unit": u["unit_id"], "file": path, "line": s["line"], "op": s["op"],
                           "old_line": old_line.rstrip("\n"), "new_line": new_line.rstrip("\n")})
            break
    return chosen


def _write_tree(base: Path, dest: Path, muts: list[dict]) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(base, dest)
    by_file: dict[str, list[dict]] = {}
    for m in muts:
        by_file.setdefault(m["file"], []).append(m)
    for f, ms in by_file.items():
        p = dest / f
        lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
        for m in ms:
            assert lines[m["line"] - 1].rstrip("\n") == m["old_line"], f"mutation site moved in {f}:{m['line']}"
            nl = "\n" if lines[m["line"] - 1].endswith("\n") else ""
            lines[m["line"] - 1] = m["new_line"] + nl
        p.write_text("".join(lines), encoding="utf-8")


def create_synthetic(ws: Path, repo: str, ref: str, count: int, seed: int | None, name: str | None, indexer,
                     runs: int = 1, split: str = "dev") -> tuple[Case, dict]:
    from .version import EVAL_VERSION

    ws.mkdir(parents=True, exist_ok=True)
    if (ws / "case.json").exists():
        raise FileExistsError(f"{ws} already has a case.json")
    hist = ws / "history"
    gitops.clone(repo, hist)
    sha = gitops.rev(hist, ref)
    original = ws / "trees" / "original"
    gitops.export_tree(hist, sha, original)
    seed = seed if seed is not None else random.SystemRandom().randrange(1_000_000)
    case = Case(name or f"{Path(repo.rstrip('/')).name.removesuffix('.git')}-{ref}-synthetic", repo, ref, "(synthetic)",
                sha, "", sha, utcnow(), [f"synthetic: {count} mutants requested, seed {seed}"], EVAL_VERSION, max(1, runs),
                split, "synthetic")
    # inventory of the ORIGINAL release picks the functions; the scored inventory is of the mutated target
    from .inventory import build

    muts = plan_mutations(original, build(original)["units"], count, seed)
    if not muts:
        raise RuntimeError("no Python function with a mutable site was found")
    _write_tree(original, ws / "target", muts)
    save_case(ws, case)
    (ws / ".gitignore").write_text("\n".join(IGNORED) + "\n", encoding="utf-8")
    (ws / "rules.md").write_text(rules_text(case) + SYNTHETIC_RULES, encoding="utf-8")
    write_json(ws / "inventory.json", indexer(ws / "target"))
    own_units(ws)
    for i, m in enumerate(muts, 1):
        m["id"] = f"B{i}"
    # sealed: committed now (pre-registered), never inside target/, which is all RepoMedic sees
    write_json(ws / "synthetic" / "mutations.json", {"seed": seed, "created_at": utcnow(), "mutants": muts})
    gitops.ws_init(ws)
    gitops.ws_commit(ws, f"[rmeval] init synthetic: {case.name} ({len(muts)} mutants; rules + mutations sealed before the run)",
                     [".gitignore", "case.json", "rules.md", "inventory.json", "units.json", "synthetic"])
    return case, {"mutants": len(muts), "functions": len(own_units(ws)["units"]), "seed": seed}


def synthetic_key(ws: Path) -> dict:
    """The key for a synthetic case: mechanical, from the sealed mutation list. Builds each mutant's 'fix' tree."""
    data = read_json(ws / "synthetic" / "mutations.json")
    muts = data["mutants"]
    bugs = []
    for m in muts:
        others = [x for x in muts if x["id"] != m["id"]]
        _write_tree(ws / "trees" / "original", ws / "trees" / f"revert-{m['id']}", others)
        diff = "".join(difflib.unified_diff([m["new_line"] + "\n"], [m["old_line"] + "\n"], f"a/{m['file']}", f"b/{m['file']}",
                                            lineterm="\n"))
        bugs.append({"id": m["id"], "commit": f"synthetic-{m['id']}", "synthetic": True, "units": [m["unit"]],
                     "wrong_behavior": f"injected {m['op']} mutation at {m['file']}:{m['line']}: "
                                       f"`{m['old_line'].strip()}` became `{m['new_line'].strip()}`",
                     "diff": diff, "evidence": "rmeval mutation (sealed before the run)", "disputed": False,
                     "decided_by": "mutation"})
    key = {"generated_by": "rmeval synthetic (mechanical)", "generated_at": utcnow(), "units_from": "units.json",
           "bugs": bugs, "excluded": [], "reviewed_by_person": True, "review_note": "mechanical key; no review needed"}
    write_json(ws / "key.json", key)
    return key


SYNTHETIC_RULES = """
## Synthetic case
This case's known bugs are mutations injected by rmeval into an otherwise clean release, one per function, sealed in
`synthetic/mutations.json` before the run. RepoMedic sees only `target/`. A mutant is found under the same rules as a
real bug: its experiment fails with the mutation and passes with only that mutation reverted, or strict match judges
agree. Synthetic recall is reported separately from real-bug recall. Findings elsewhere are judged like any finding.
"""


def as_dict(case: Case) -> dict:
    return asdict(case)
