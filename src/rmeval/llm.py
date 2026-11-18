"""Claude Code headless calls for the judges: claude.ai subscription only, never an API key.

Self-contained on purpose (the eval doesn't import RepoMedic). Same lock-down as RepoMedic's scanner:
no tools, no MCP, no project settings, no session persistence, billing variables stripped, never --bare.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

BILLING_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
                    "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_SIMPLE")

# A judge is any callable (system, user, schema) -> dict. Tests pass a fake one.
Judge = Callable[[str, str, dict], dict]


class LLMError(RuntimeError):
    pass


class LimitReached(LLMError):
    """Subscription usage limit: stop and resume later."""


def find_claude() -> Path | None:
    override = os.environ.get("RMEVAL_CLAUDE_BIN") or os.environ.get("REPOMEDIC_CLAUDE_BIN")
    if override:
        return Path(override) if Path(override).is_file() else None
    found = shutil.which("claude")
    if found:
        return Path(found)
    cands: list[Path] = []
    for ext in (Path.home() / ".vscode" / "extensions", Path.home() / ".vscode-insiders" / "extensions"):
        if ext.is_dir():
            for name in ("claude.exe", "claude"):
                cands += ext.glob(f"anthropic.claude-code-*/resources/native-binary/{name}")

    def ver(p: Path):
        v = p.parts[-4].removeprefix("anthropic.claude-code-").split("-")[0]
        return tuple(int(x) if x.isdigit() else 0 for x in v.split("."))

    return max(cands, key=ver) if cands else None


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in BILLING_ENV_VARS}


class ClaudeJudge:
    def __init__(self, model: str = "sonnet", timeout_s: int = 600):
        self.model = model
        self.timeout_s = timeout_s
        self.resolved: set[str] = set()  # exact model ids actually used (aliases like "sonnet" drift)
        self.calls = 0
        self.cost_usd = 0.0
        self.last_meta: dict | None = None
        self.binary = find_claude()
        if self.binary is None:
            raise LLMError("Claude Code CLI not found (install it or set RMEVAL_CLAUDE_BIN)")

    def preflight(self) -> None:
        proc = subprocess.run([str(self.binary), "auth", "status"], capture_output=True, text=True, encoding="utf-8",
                              timeout=60, env=_env())
        try:
            st = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise LLMError("could not read `claude auth status`") from e
        if not st.get("loggedIn") or st.get("authMethod") != "claude.ai" or st.get("apiProvider") != "firstParty":
            raise LLMError("refusing to judge: Claude Code must be signed in with a claude.ai subscription (no API billing)")

    def __call__(self, system: str, user: str, schema: dict) -> dict:
        with tempfile.TemporaryDirectory(prefix="rmeval-judge-") as scratch:
            sys_file = Path(scratch) / "system.txt"
            sys_file.write_text(system, encoding="utf-8")
            cmd = [str(self.binary), "-p", "--output-format", "json", "--model", self.model, "--tools", "",
                   "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
                   "--system-prompt-file", str(sys_file), "--json-schema", json.dumps(schema, separators=(",", ":"))]
            try:
                proc = subprocess.run(cmd, input=user, capture_output=True, text=True, encoding="utf-8",
                                      timeout=self.timeout_s, cwd=scratch, env=_env())
            except subprocess.TimeoutExpired as e:
                raise LLMError(f"judge call timed out after {self.timeout_s}s") from e
        try:
            env = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise LLMError(f"judge returned non-JSON (exit {proc.returncode}): {(proc.stderr or proc.stdout)[-300:]}") from e
        text = str(env.get("result") or "")
        if env.get("api_error_status") == 429 or (env.get("is_error") and re.search(r"usage limit|hit your .*limit|rate limit", text, re.I)):
            raise LimitReached(text[:200] or "usage limit reached")
        if env.get("is_error") or env.get("subtype") != "success" or not isinstance(env.get("structured_output"), dict):
            raise LLMError(f"judge call failed: {env.get('subtype')} {text[:200]}")
        self._account(env)
        return env["structured_output"]

    def _account(self, env: dict) -> None:
        models = sorted((env.get("modelUsage") or {}).keys())
        self.resolved.update(models)
        self.calls += 1
        self.cost_usd += float(env.get("total_cost_usd") or 0)
        self.last_meta = {"models": models, "notional_cost_usd": env.get("total_cost_usd"), "duration_ms": env.get("duration_ms")}

    def describe(self) -> dict[str, Any]:
        return {"kind": "claude-code", "model": self.model, "resolved": sorted(self.resolved)}
