"""rmeval's OWN inventory of functions: the scale RepoMedic is scored on.

RepoMedic must not define its own denominator. If its indexer skips a function, that function still exists here,
so coverage drops and a known bug in it is a miss ("not inventoried by RepoMedic").

- Python: the standard library `ast` (exact line ranges, nested functions and methods).
- Other languages: tree-sitter grammars via `tree_sitter_language_pack`, with rmeval's own node rules.
- Anything that can't be parsed becomes one whole-file unit, so nothing silently disappears.

Test code is out of scope (the rules exclude test-only fixes), and so are vendored/build folders.
Never imports RepoMedic.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

EXT_LANG = {
    ".py": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "tsx", ".go": "go", ".java": "java", ".rb": "ruby", ".rs": "rust",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp",
    ".cs": "csharp", ".php": "php", ".kt": "kotlin", ".kts": "kotlin", ".swift": "swift", ".scala": "scala",
    ".lua": "lua", ".sh": "bash", ".bash": "bash",
}
SKIP_DIRS = {".git", "node_modules", "vendor", "third_party", "dist", "build", "__pycache__", ".venv", "venv", "env",
             ".tox", ".mypy_cache", ".pytest_cache", "site-packages", "target", ".idea", ".vscode"}
TEST_PATH_RE = re.compile(r"(^|/)(tests?|__tests__|spec|specs|testing)/|(^|/)(test_[^/]*|[^/]*_test\.\w+|"
                          r"[^/]*\.(test|spec)\.\w+|conftest\.py)$", re.I)

FUNC_NODES = {"function_definition", "function_declaration", "method_definition", "method_declaration",
              "function_item", "constructor_declaration", "method", "singleton_method", "function_signature_item",
              "generator_function_declaration", "local_function_statement", "function"}
CONTAINER_NODES = {"class_definition", "class_declaration", "class_specifier", "struct_specifier", "impl_item",
                   "trait_item", "interface_declaration", "module", "class", "object_declaration",
                   "namespace_definition", "enum_declaration", "struct_item"}


def is_test_path(path: str) -> bool:
    return bool(TEST_PATH_RE.search(path))


def _python_units(rel: str, text: str) -> list[dict]:
    tree = ast.parse(text)
    units: list[dict] = []

    def visit(node, stack: list[str]):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = ".".join([*stack, child.name])
                start = min([d.lineno for d in child.decorator_list] + [child.lineno])
                units.append({"qualified_name": qual, "start_line": start, "def_line": child.lineno,
                              "end_line": child.end_lineno or child.lineno, "kind": "function"})
                visit(child, [*stack, child.name])
            elif isinstance(child, ast.ClassDef):
                visit(child, [*stack, child.name])
            else:
                visit(child, stack)

    visit(tree, [])
    return units


def _ts_units(lang: str, text: str) -> list[dict] | None:
    try:
        from tree_sitter_language_pack import get_parser
        parser = get_parser(lang)
    except Exception:  # grammar unavailable: caller falls back to a whole-file unit
        return None
    data = text.encode("utf-8", "replace")
    root = parser.parse(data).root_node
    units: list[dict] = []

    def name_of(node) -> str | None:
        n = node.child_by_field_name("name")
        if n is None and node.type == "impl_item":
            n = node.child_by_field_name("type")
        if n is None:
            for c in node.children:
                if c.type in ("identifier", "field_identifier", "property_identifier", "type_identifier", "constant"):
                    n = c
                    break
        if n is None:
            d = node.child_by_field_name("declarator")
            while d is not None and d.child_by_field_name("declarator") is not None:
                d = d.child_by_field_name("declarator")
            n = d
        return data[n.start_byte:n.end_byte].decode("utf-8", "replace") if n is not None else None

    def visit(node, stack: list[str]):
        for child in node.children:
            if child.type in FUNC_NODES:
                nm = name_of(child)
                if nm:
                    units.append({"qualified_name": ".".join([*stack, nm]), "start_line": child.start_point[0] + 1,
                                  "def_line": child.start_point[0] + 1, "end_line": child.end_point[0] + 1,
                                  "kind": "function"})
                    visit(child, [*stack, nm])
                else:
                    visit(child, stack)
            elif child.type in CONTAINER_NODES:
                nm = name_of(child)
                visit(child, [*stack, nm] if nm else stack)
            else:
                visit(child, stack)

    visit(root, [])
    return units


def file_units(rel: str, text: str) -> list[dict]:
    lang = EXT_LANG.get(Path(rel).suffix.lower())
    if lang is None:
        return []
    raw: list[dict] | None
    try:
        raw = _python_units(rel, text) if lang == "python" else _ts_units(lang, text)
    except (SyntaxError, ValueError, RecursionError):
        raw = None
    n_lines = max(1, len(text.splitlines()))
    if raw is None:
        raw = [{"qualified_name": "<file>", "start_line": 1, "def_line": 1, "end_line": n_lines, "kind": "file"}]
    seen: dict[str, int] = {}
    out = []
    for u in raw:
        q = u["qualified_name"]
        seen[q] = seen.get(q, 0) + 1
        uq = q if seen[q] == 1 else f"{q}#{seen[q]}"
        out.append({"unit_id": f"{rel}::{uq}", "source_path": rel, "language": lang, **u, "qualified_name": uq})
    return out


def build(root: Path) -> dict:
    """Inventory every source file under `root` (no AI, deterministic)."""
    root = Path(root)
    units: list[dict] = []
    files = skipped_tests = 0
    for p in sorted(root.rglob("*")):
        if not p.is_file() or any(part in SKIP_DIRS for part in p.relative_to(root).parts[:-1]):
            continue
        rel = p.relative_to(root).as_posix()
        if Path(rel).suffix.lower() not in EXT_LANG:
            continue
        if is_test_path(rel):
            skipped_tests += 1
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        files += 1
        units += file_units(rel, text)
    return {"generated_by": "rmeval inventory (independent of RepoMedic)", "files": files,
            "test_files_skipped": skipped_tests, "units": units}


def containing(units: list[dict], path: str, line: int) -> list[dict]:
    """All units in `path` whose range contains `line`, innermost first."""
    hits = [u for u in units if u["source_path"] == path and u["start_line"] <= line <= u["end_line"]]
    return sorted(hits, key=lambda u: u["end_line"] - u["start_line"])


def innermost(units: list[dict], path: str, line: int) -> dict | None:
    hits = containing(units, path, line)
    return hits[0] if hits else None
