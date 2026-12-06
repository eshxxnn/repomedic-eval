"""The answer key: validate it, review it, then lock it with a commit before anyone compares."""

from __future__ import annotations

import re
from pathlib import Path

from . import gitops
from .workspace import own_units, read_json, write_json

SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


class NeedsKeyReview(RuntimeError):
    pass


def validate_key(key: dict, inventory: dict) -> list[str]:
    """Problems that would make scoring meaningless. Empty list = valid. `inventory` is rmeval's own (units.json)."""
    problems = []
    unit_ids = {u["unit_id"] for u in inventory.get("units", [])}
    if not isinstance(key.get("bugs"), list) or not isinstance(key.get("excluded", []), list):
        return ["key.json needs a 'bugs' list (and optionally an 'excluded' list)"]
    seen = set()
    for i, b in enumerate(key["bugs"]):
        where = f"bugs[{i}]"
        bid = b.get("id")
        if not bid:
            problems.append(f"{where}: missing id")
        elif bid in seen:
            problems.append(f"{where}: duplicate id {bid}")
        seen.add(bid)
        if not b.get("synthetic") and not SHA_RE.match(str(b.get("commit", ""))):
            problems.append(f"{where} ({bid}): 'commit' must be the fixing commit's sha")
        units = b.get("units")
        if not units or not isinstance(units, list):
            problems.append(f"{where} ({bid}): 'units' must list at least one function")
        else:
            for u in units:
                if u not in unit_ids:
                    problems.append(f"{where} ({bid}): unit {u!r} is not a function in the scanned release "
                                    "(copy unit_id_in_release from key.draft.json)")
        wb = str(b.get("wrong_behavior", "")).strip()
        if len(wb) < 10 or wb.startswith("<"):
            problems.append(f"{where} ({bid}): describe the wrong behavior in one sentence")
    for i, e in enumerate(key.get("excluded", [])):
        if not str(e.get("reason", "")).strip() or str(e.get("reason", "")).startswith("<"):
            problems.append(f"excluded[{i}]: give a reason")
    return problems


def is_locked(ws: Path) -> bool:
    return (ws / ".git").exists() and gitops.is_committed_and_clean(ws, "key.json") and bool(
        read_json(ws / "key.json").get("locked_at"))


def promote_preregistered(ws: Path) -> None:
    """After every run is saved: the pre-registered key (another case's locked key) becomes this case's key.json."""
    from .draft import all_runs_saved
    from .workspace import PREREGISTERED, key_fingerprint

    if (ws / "key.json").exists():
        raise FileExistsError("key.json already exists")
    if not all_runs_saved(ws):
        raise RuntimeError("not all RepoMedic runs are saved yet; every run must come before the key")
    key = read_json(ws / PREREGISTERED)
    if key_fingerprint(key) != key["preregistered"]["fingerprint"]:
        raise ValueError(f"{PREREGISTERED} was changed after it was copied; refusing to use it")
    write_json(ws / "key.json", key)
    gitops.ws_commit(ws, f"[rmeval] key: pre-registered key from {key['preregistered']['from_case']}", ["key.json"])


def lock_key(ws: Path, allow_unreviewed: bool = False) -> str:
    from .draft import all_runs_saved
    from .workspace import utcnow

    key_path = ws / "key.json"
    if not key_path.is_file():
        raise FileNotFoundError("write key.json first (see key.template.json and key.draft.json)")
    if not all_runs_saved(ws):
        raise RuntimeError("not all RepoMedic runs are saved yet; every run must come before the key")
    if is_locked(ws) or (ws / "score.md").exists() or (ws / "decisions.json").exists():
        raise RuntimeError("scoring has already started; the key can no longer be changed")
    key = read_json(key_path)
    problems = validate_key(key, own_units(ws))
    if problems:
        raise ValueError("key.json is not valid:\n  - " + "\n  - ".join(problems))
    if not key.get("reviewed_by_person"):
        if not allow_unreviewed:
            raise NeedsKeyReview("a person hasn't reviewed the key; run `rmeval review-key` (or lock with "
                                 "--allow-unreviewed, and the scoreboard will say so)")
        key["reviewed_by_person"] = False
    key["locked_at"] = utcnow()
    write_json(key_path, key)
    paths = ["key.json"] + [p for p in ("key.draft.json", "key.template.json", "key_review.json", "judgments", "units.json")
                            if (ws / p).exists()]
    sha = gitops.ws_commit(ws, "[rmeval] answer key locked (written after the run, before comparison)", paths)
    return sha or gitops.git(["rev-parse", "HEAD"], cwd=ws).strip()
