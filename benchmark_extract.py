#!/usr/bin/env python3
"""Outcome-aware raw benchmark extractor for AI Fluency (Step 1).

Reads local coding-agent transcripts across Claude Code, Claude Desktop (Cowork),
Codex, and Cursor in strictly read-only mode, retaining outcome and causal
telemetry that insight.py intentionally omits from its heuristic scorer:

  - Tool results: exit codes, pass/fail outcomes, parsed test counts
  - Edit economics: lines added/removed, re-edits, thrashing, self-reverts
  - Context & latency: token usage, model IDs, context resets, DAG forks,
    agent compute time vs. human review latency
  - Episode segmentation: split sessions on context resets or idle gaps
  - Exogenous git truth: subsequent commits + HEAD patch survival via git blame

Pure Python 3.8+ standard library. Leaves insight.py and its golden tests untouched.
"""

import argparse
import difflib
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone

import insight

SCHEMA_VERSION = "ai-fluency-benchmark-extract/1"

# Gap thresholds (seconds)
DEFAULT_EPISODE_GAP_SECONDS = 15 * 60     # 15 min idle gap starts a new task episode
AGENT_WORK_CAP_SECONDS = 10 * 60          # cap per-turn agent compute span
HUMAN_REVIEW_CAP_SECONDS = 30 * 60        # cap per-turn human review span
RUBBER_STAMP_MAX_SECONDS = 5.0            # <=5s after >=20 lines changed = rubber stamp
RUBBER_STAMP_MIN_LINES = 20
DEFAULT_COMMIT_WINDOW_HOURS = 24.0
SURVIVAL_MIN_AGE_DAYS = 14.0             # survival is only meaningful once code has had time to be replaced

# Control/context commands detected before de-contamination drops them
_CONTEXT_RESET_RE = re.compile(r"^\s*/(?:clear|compact|rewind|reset|new)\b", re.I)

# User rejection markers in Claude tool_result payloads
_TOOL_VETO_RE = re.compile(
    r"(?:user rejected|doesn't want to proceed|permission denied|rejected by user|tool use was cancelled)",
    re.I,
)

# Exit code patterns across shell runners
_EXIT_CODE_RE = re.compile(
    r"(?:exit(?:ed with)?\s*(?:code|status)|return\s*code)\s*[:=]?\s*(-?\d+)",
    re.I,
)

# Test runner outcome patterns (ONLY run on verify/test commands; strict summary lines)
_PYTEST_TOKEN_RE = re.compile(
    r"(?P<count>\d+)\s+(?P<kind>passed|failed|errors?|skipped|xfailed|xpassed|warnings?|deselected)\b",
    re.I,
)
_PYTEST_SUMMARY_LINE_RE = re.compile(
    r"^\s*=*\s*\d+\s+(?:passed|failed|errors?|skipped|xfailed|xpassed|warnings?|deselected)"
    r"(?:\s*,\s*\d+\s+(?:passed|failed|errors?|skipped|xfailed|xpassed|warnings?|deselected))*"
    r"(?:\s+in\s+[\d.]+s(?:\s*\([^)]*\))?)?\s*=*\s*$",
    re.I,
)
_JEST_COUNTS_RE = re.compile(
    r"Tests:\s*(?:(?P<failed>\d+)\s+failed,\s*)?(?:(?P<skipped>\d+)\s+skipped,\s*)?(?P<passed>\d+)\s+passed",
    re.I,
)
_UNITTEST_RAN_RE = re.compile(r"Ran\s+(?P<ran>\d+)\s+tests?\s+in\s+[\d.]+s", re.I)
_UNITTEST_FAIL_RE = re.compile(r"^FAILED\s*\((?P<fields>[^)]*)\)", re.M)
_CARGO_COUNTS_RE = re.compile(
    r"test result:\s*(?P<status>ok|FAILED)\.\s*(?P<passed>\d+)\s+passed;\s*(?P<failed>\d+)\s+failed",
    re.I,
)
_GO_PASS_RE = re.compile(r"^---\s+PASS:", re.M)
_GO_FAIL_RE = re.compile(r"^---\s+FAIL:", re.M)
_GO_SUMMARY_FAIL_RE = re.compile(r"^FAIL\s+\S+", re.M)
_GO_SUMMARY_OK_RE = re.compile(r"^ok\s+\S+\s+[\d.]+s", re.M)
_GENERIC_FAIL_RE = re.compile(
    r"(?:Traceback \(most recent call last\)|AssertionError|FAILURES?:|ERRORS?:|SyntaxError|TypeError|command not found)",
    re.M,
)

# Outcome checks: commands whose pass/fail says something about the work itself.
# insight.VERIFY_RE is a broader *habit* matcher (it also counts `python -m pip install`,
# `curl localhost`, `docker compose up`, `lsof -ti`), so a successful install or server
# start would be scored as a "passed check". The benchmark uses this stricter list.
_PM = r"(?:npm|yarn|pnpm|bun)"
_CHECK_KIND_RES = (
    ("test", re.compile(
        r"\b(?:pytest|py\.test|unittest|jest|vitest|mocha|ava|tap|go\s+test|cargo\s+(?:test|nextest)|"
        + _PM + r"\s+(?:run\s+)?test(?::[\w:-]+)?|make\s+test|playwright\s+test|phpunit|pest|"
        r"php\s+artisan\s+test|rspec|dotnet\s+test|mvn\s+(?:test|verify)|(?:\./)?gradlew?\s+test|"
        r"manage\.py\s+test|deno\s+test|swift\s+test|xcodebuild\s+test|tox|nox|composer\s+(?:run-script\s+)?test)\b",
        re.I)),
    ("typecheck", re.compile(
        r"\b(?:mypy|pyright|tsc|cargo\s+check|go\s+vet|" + _PM + r"\s+(?:run\s+)?(?:typecheck|type-check|tsc)|"
        r"phpstan|psalm)\b",
        re.I)),
    ("lint", re.compile(
        r"\b(?:ruff(?!\s+format)|eslint|flake8|pylint|golangci-lint|cargo\s+clippy|rubocop|shellcheck|"
        r"pre-commit(?:\s+run)?|biome\s+(?:check|lint|ci)|prettier\s+(?:--check|-c)\b|"
        + _PM + r"\s+(?:run\s+)?lint(?::[\w:-]+)?|make\s+(?:lint|check)|php\s+-l|"
        r"composer\s+(?:run-script\s+)?(?:lint|check|analyse))\b",
        re.I)),
    ("build", re.compile(
        r"\b(?:cargo\s+build|go\s+build|" + _PM + r"\s+(?:run\s+)?build(?::[\w:-]+)?|make\s+build|"
        r"xcodebuild|swift\s+build|vite\s+build|next\s+build|(?:\./)?gradlew?\s+(?:build|assemble\w*)|"
        r"mvn\s+(?:package|install|compile))\b",
        re.I)),
)
# Segments that merely mention a check tool (install it, read its config, grep for it).
_NON_RUN_HEADS = {
    "cat", "less", "more", "head", "tail", "grep", "rg", "ag", "echo", "printf", "ls", "find",
    "which", "type", "command", "sed", "awk", "open", "code", "vim", "nano", "man", "brew",
    "apt", "apt-get", "git", "wc", "diff", "cp", "mv", "rm", "touch", "mkdir", "export",
}
_INSTALL_RE = re.compile(
    r"\b(?:pip3?|uv\s+pip|python\d?(?:\.\d+)?\s+-m\s+pip|npm|yarn|pnpm|bun|poetry|uv|cargo|go|gem|composer|brew)"
    r"\s+(?:install|add|i|uninstall|remove|get)\b",
    re.I,
)
_SEGMENT_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")


def _cmd_text(cmd):
    """Normalize a shell command that may arrive as a string or an argv list."""
    if isinstance(cmd, str):
        return cmd
    if isinstance(cmd, (list, tuple)):
        parts = [str(c) for c in cmd if c is not None]
        # ["bash", "-lc", "pytest -q"] -> "pytest -q"
        if len(parts) >= 3 and os.path.basename(parts[0]) in ("bash", "sh", "zsh") and parts[1] in ("-c", "-lc"):
            return parts[-1]
        return " ".join(parts)
    return ""


def check_kind(cmd):
    """Return 'test' / 'typecheck' / 'lint' / 'build' when a shell command runs an outcome
    check, else None. Installs, servers, curls and commands that only mention a tool are None."""
    text = _cmd_text(cmd)
    if not text:
        return None
    found = set()
    for seg in _SEGMENT_SPLIT_RE.split(text):
        seg = seg.strip()
        if not seg:
            continue
        words = seg.split()
        # Skip leading VAR=value assignments and cd before reading the head word
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]
        if not words:
            continue
        head = os.path.basename(words[0]).lower()
        if head in _NON_RUN_HEADS or _INSTALL_RE.search(seg):
            continue
        for kind, rx in _CHECK_KIND_RES:
            if rx.search(seg):
                found.add(kind)
                break
    for kind, _ in _CHECK_KIND_RES:
        if kind in found:
            return kind
    return None


# Encoded home-directory prefixes in Claude Code project folder names (macOS/Linux/Windows)
_WIN_ENCODED_HOME_RE = re.compile(r"^-?[A-Za-z]-+Users-[^-]+(?:-|$)")

# Work-track & deliverable classification vocabularies (Code vs Knowledge Work vs Explore/Personal)
_CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java",
    ".c", ".cpp", ".cc", ".h", ".hpp", ".cs", ".php", ".rb", ".swift", ".kt",
    ".scala", ".sh", ".bash", ".zsh", ".sql", ".html", ".htm", ".css", ".scss",
    ".vue", ".svelte", ".ipynb", ".r",
}
_DOC_EXTS = {
    ".md", ".mdx", ".txt", ".rst", ".docx", ".doc", ".pdf", ".pptx", ".ppt",
    ".xlsx", ".xls", ".csv", ".tsv", ".rtf", ".org", ".tex",
}
_CONFIG_EXTS = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".xml"}
_WEB_TOOLS = {"web_search", "websearch", "web_fetch", "webfetch", "tool_search"}

_KNOWLEDGE_PROMPT_RE = re.compile(
    r"\b(draft|write\s+(?:a|an|the|me)|memo|prd|spec|proposal|email|letter|deck|slides?|"
    r"presentation|summary|summarize|briefing|report|outline|roadmap|strategy|research|"
    r"compare|analyze|analysis|agenda|blog|article|newsletter|doc(?:ument)?|"
    r"redacta|borrador|resumen|propuesta|presentaci[oó]n|informe|estrategia|analiza)\b",
    re.I,
)
_CODE_PROMPT_RE = re.compile(
    r"\b(refactor|bug|debug|fix\b|pytest|unittest|endpoint|api|database|sql|compile|"
    r"deploy|git\b|merge|branch|function|class|module|docker|script|cli|test\s+suite)\b",
    re.I,
)
_REWRITE_CUE_RE = re.compile(
    r"\b(too\s+long|shorter|more\s+concise|make\s+it\s+(?:shorter|concise|simpler|clearer|formal|casual|brief)|"
    r"wrong\s+tone|less\s+formal|more\s+formal|bullet\s+points|rewrite|rephrase|reword|"
    r"not\s+quite|try\s+again|different\s+angle|start\s+over|focus\s+(?:more\s+)?on|"
    r"m[aá]s\s+corto|m[aá]s\s+conciso|cambia\s+el\s+tono|reescribe|simplifica|vuelve\s+a)\b",
    re.I,
)


def _file_kind(path):
    if not path or not isinstance(path, str):
        return "other"
    _, ext = os.path.splitext(path.lower())
    if ext in _CODE_EXTS:
        return "code"
    if ext in _DOC_EXTS:
        return "doc"
    if ext in _CONFIG_EXTS:
        return "config"
    return "other"


def _classify_work_track(
    source, prompts, tool_calls, verify_attempts,
    code_edited, doc_edited, config_edited,
    code_reads, doc_reads, web_events,
    edit_events, write_events,
):
    """Classify an episode into 'build_code', 'create_knowledge', or 'explore_personal'."""
    if code_edited > 0 or verify_attempts > 0:
        return "build_code"
    if doc_edited > 0:
        return "create_knowledge"
    has_code_prompt = any(_CODE_PROMPT_RE.search(p) for p in prompts)
    has_knowledge_prompt = any(_KNOWLEDGE_PROMPT_RE.search(p) for p in prompts)
    if config_edited > 0:
        return "build_code" if (has_code_prompt or code_reads > 0) else "create_knowledge"
    if code_reads > 0 and (edit_events + write_events > 0 or has_code_prompt):
        return "build_code"
    if source == "claude-desktop" and (write_events + edit_events > 0 or doc_reads > 0 or web_events > 0 or has_knowledge_prompt):
        return "create_knowledge"
    if web_events > 0 or doc_reads > 0 or has_knowledge_prompt:
        return "create_knowledge"
    return "explore_personal"


def _classify_complexity_tier(
    work_track, prompt_count, tool_calls, distinct_files_edited,
    edit_lines_added, edit_lines_removed, write_lines_added, verify_attempts,
    read_events, web_events,
):
    """Track-aware complexity bucket ('small' / 'medium' / 'large')."""
    if work_track == "build_code":
        edit_churn = edit_lines_added + edit_lines_removed
        if distinct_files_edited >= 4 or edit_churn >= 120 or verify_attempts >= 4 or tool_calls >= 25:
            return "large"
        if distinct_files_edited >= 2 or verify_attempts >= 1 or edit_churn >= 15 or tool_calls >= 8:
            return "medium"
        return "small"
    if work_track == "create_knowledge":
        if distinct_files_edited >= 3 or write_lines_added + edit_lines_added >= 150 or tool_calls >= 15 or prompt_count >= 6:
            return "large"
        if distinct_files_edited >= 1 or read_events + web_events >= 3 or prompt_count >= 3:
            return "medium"
        return "small"
    # explore_personal
    if prompt_count >= 8 or tool_calls >= 10:
        return "large"
    if prompt_count >= 3 or tool_calls >= 3:
        return "medium"
    return "small"


def _clean_project_name(name):
    """Strip encoded home-dir + username prefixes from project folder names."""
    if not isinstance(name, str) or not name:
        return "default"
    if _WIN_ENCODED_HOME_RE.match(name):
        s = _WIN_ENCODED_HOME_RE.sub("", name).replace("-", " ").strip()
        return s or "home"
    if re.match(r"^-?(?:Users|home)-", name):
        return insight._project_label(name)
    return name


class _Anonymizer:
    """Per-export deterministic pseudonymizer so bundles are safe to share outside the machine."""

    def __init__(self, salt=None):
        self.salt = salt if salt is not None else os.urandom(16).hex()

    def _hash(self, namespace, value):
        h = hashlib.sha256(f"{self.salt}:{namespace}:{value}".encode("utf-8", errors="ignore")).hexdigest()[:12]
        return f"{namespace}_{h}"

    def project(self, name):
        return self._hash("proj", name or "default")

    def session(self, sid):
        return self._hash("sess", sid or "session")

    def repo(self, name):
        return self._hash("repo", name) if name else None

    def file(self, path):
        if not path:
            return None
        _, ext = os.path.splitext(str(path))
        ext_clean = ext.lower() if (ext and len(ext) <= 12 and ext[1:].isalnum()) else ""
        return self._hash("file", path) + ext_clean


def _now_utc():
    return datetime.now(timezone.utc)


def _parse_ts_any(raw):
    """Parse ISO string or numeric epoch (seconds or milliseconds) into aware UTC datetime."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        if val > 1e12:  # epoch milliseconds (Cursor)
            val /= 1000.0
        if val <= 0:
            return None
        try:
            return datetime.fromtimestamp(val, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    dt = insight._parse_ts(raw)
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _iso_utc(dt):
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _line_count(text):
    if not isinstance(text, str) or not text:
        return 0
    return len(text.splitlines())


def _norm_snippet_hash(text):
    """Compact digest for whitespace-normalized code strings to detect self-reverts."""
    if not isinstance(text, str):
        return None
    norm = " ".join(text.split())
    if len(norm) < 6:
        return None
    return hashlib.sha1(norm.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _ai_line_key(line):
    """Whitespace-normalized key for matching an AI-written line against git content.
    Trivial lines (braces, blank, very short) are skipped: they match everything."""
    if not isinstance(line, str):
        return None
    norm = " ".join(line.split())
    if len(norm) < 8:
        return None
    return norm


def _diff_line_stats(old_s, new_s):
    """Real (+added, -removed, added_lines) between two snippets.

    Claude/Cursor edits carry unchanged context lines inside old_string/new_string, so
    counting every line of each snippet overstates churn (a one-line change shown with
    four lines of context used to count as +5/-5)."""
    old_lines = (old_s or "").splitlines()
    new_lines = (new_s or "").splitlines()
    added = removed = 0
    added_lines = []
    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
            added_lines.extend(new_lines[j1:j2])
    return added, removed, added_lines


def _parse_claude_edit_stats(tool_name, inp):
    """Return list of per-file edit dicts: {file_raw, file, action, added, removed, old_sig, new_sig}."""
    lname = tool_name.lower()
    out = []
    if not isinstance(inp, dict):
        return out
    fpath = inp.get("file_path") or inp.get("path") or inp.get("notebook_path")
    if lname == "multiedit" and isinstance(inp.get("edits"), list):
        added = removed = 0
        added_lines = []
        for e in inp["edits"]:
            if not isinstance(e, dict):
                continue
            a, r, al = _diff_line_stats(e.get("old_string") or "", e.get("new_string") or "")
            added += a
            removed += r
            added_lines.extend(al)
        out.append({
            "file_raw": fpath,
            "file": insight._normalize_path(fpath),
            "action": "edit",
            "added": added,
            "removed": removed,
            "added_lines": added_lines,
            "old_sig": None,
            "new_sig": None,
        })
        return out
    if lname in ("edit", "str_replace", "search_replace", "edit_file", "apply_diff"):
        old_s = inp.get("old_string") or inp.get("old_str") or ""
        new_s = inp.get("new_string") or inp.get("new_str") or inp.get("code_edit") or ""
        diff_s = inp.get("diff") or ""
        if diff_s and not (old_s or new_s):
            added, removed = _count_diff_lines(diff_s)
            added_lines = [ln[1:] for ln in diff_s.splitlines()
                           if ln.startswith("+") and not ln.startswith("+++")]
        else:
            added, removed, added_lines = _diff_line_stats(old_s, new_s)
        out.append({
            "file_raw": fpath,
            "file": insight._normalize_path(fpath),
            "action": "edit",
            "added": added,
            "removed": removed,
            "added_lines": added_lines,
            "old_sig": _norm_snippet_hash(old_s),
            "new_sig": _norm_snippet_hash(new_s),
        })
        return out
    if lname in ("write", "write_file", "create_file", "notebookedit"):
        content = inp.get("content") or inp.get("contents") or inp.get("new_source") or ""
        out.append({
            "file_raw": fpath,
            "file": insight._normalize_path(fpath),
            "action": "write",
            "added": _line_count(content),
            "removed": 0,
            "added_lines": content.splitlines() if isinstance(content, str) else [],
            "old_sig": None,
            "new_sig": _norm_snippet_hash(content),
        })
    return out


def _count_diff_lines(patch_text):
    added = removed = 0
    if not isinstance(patch_text, str):
        return 0, 0
    for line in patch_text.splitlines():
        if line.startswith(("+++", "---", "***", "@@")):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def _parse_codex_patch_stats(patch_text):
    """Parse Codex apply_patch input into per-file edit dicts with +/- line counts."""
    if not isinstance(patch_text, str):
        return []
    files = []
    cur = None
    for line in patch_text.splitlines():
        s = line.strip()
        matched_header = False
        for marker, action in (
            ("*** Add File:", "write"),
            ("*** Update File:", "edit"),
            ("*** Delete File:", "edit"),
        ):
            if s.startswith(marker):
                raw_path = s[len(marker):].strip()
                cur = {
                    "file_raw": raw_path,
                    "file": insight._normalize_path(raw_path),
                    "action": action,
                    "added": 0,
                    "removed": 0,
                    "added_lines": [],
                    "old_sig": None,
                    "new_sig": None,
                }
                files.append(cur)
                matched_header = True
                break
        if matched_header or cur is None:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            cur["added"] += 1
            cur["added_lines"].append(line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            cur["removed"] += 1
    return files


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                txt = item.get("text") or item.get("content")
                if isinstance(txt, str):
                    parts.append(txt)
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if isinstance(content, dict):
        for k in ("stdout", "output", "text", "message", "stderr"):
            if isinstance(content.get(k), str):
                return content[k]
    return ""


def _parse_pytest_summary(text):
    """Parse counts only from genuine pytest-style summary lines (bottom-up)."""
    passed = failed = errors = skipped = 0
    matched = False
    for line in reversed(text.splitlines()):
        if not _PYTEST_SUMMARY_LINE_RE.match(line):
            continue
        saw_outcome = False
        lp = lf = le = ls = 0
        for m in _PYTEST_TOKEN_RE.finditer(line):
            cnt = int(m.group("count"))
            kind = m.group("kind").lower()
            if kind == "passed":
                lp = cnt
                saw_outcome = True
            elif kind == "failed":
                lf = cnt
                saw_outcome = True
            elif kind.startswith("error"):
                le = cnt
                saw_outcome = True
            elif kind == "skipped":
                ls = cnt
                saw_outcome = True
        if saw_outcome:
            passed, failed, errors, skipped = lp, lf, le, ls
            matched = True
            break
    return matched, passed, failed, errors, skipped


def parse_command_outcome(output_text, is_error=None, exit_code=None, is_verify=False):
    """Extract exit status and (for verify/test commands only) test-runner pass/fail counts."""
    text = output_text or ""
    code = exit_code
    if code is None and is_error is None and text:
        m = _EXIT_CODE_RE.search(text)
        if m:
            try:
                code = int(m.group(1))
            except ValueError:
                code = None

    err = bool(is_error) if is_error is not None else None
    if code is not None and err is None:
        err = (code != 0)

    passed = failed = errors = skipped = 0
    recognized = False

    if is_verify:
        # 1. Jest / Vitest ("Tests: 1 failed, 8 passed")
        jm = _JEST_COUNTS_RE.search(text)
        if jm:
            recognized = True
            passed = max(passed, int(jm.group("passed") or 0))
            failed = max(failed, int(jm.group("failed") or 0))
            skipped = max(skipped, int(jm.group("skipped") or 0))

        # 2. cargo test ("test result: ok. 5 passed; 0 failed")
        cm = _CARGO_COUNTS_RE.search(text)
        if cm:
            recognized = True
            passed = max(passed, int(cm.group("passed") or 0))
            failed = max(failed, int(cm.group("failed") or 0))

        # 3. Python unittest ("Ran 64 tests in 0.4s" + OK / FAILED (failures=1, errors=2))
        um = _UNITTEST_RAN_RE.search(text)
        if um:
            recognized = True
            ran = int(um.group("ran"))
            fm = _UNITTEST_FAIL_RE.search(text)
            if fm:
                fields = dict(re.findall(r"(\w+)=(\d+)", fm.group("fields")))
                f_cnt = int(fields.get("failures") or 0)
                e_cnt = int(fields.get("errors") or 0)
                skipped = max(skipped, int(fields.get("skipped") or 0))
                failed = max(failed, f_cnt)
                errors = max(errors, e_cnt)
                passed = max(passed, max(0, ran - f_cnt - e_cnt - skipped))
            elif re.search(r"^\s*OK\b", text, re.M):
                passed = max(passed, ran)

        # 4. go test ("--- PASS:" / "--- FAIL:")
        go_p = len(_GO_PASS_RE.findall(text))
        go_f = len(_GO_FAIL_RE.findall(text))
        if go_p or go_f:
            recognized = True
            passed = max(passed, go_p)
            failed = max(failed, go_f)

        # 5. pytest strict summary line ("=== 12 passed, 2 failed in 0.4s ===")
        if not recognized:
            pm, pp, pf, pe, ps = _parse_pytest_summary(text)
            if pm:
                recognized = True
                passed = max(passed, pp)
                failed = max(failed, pf)
                errors = max(errors, pe)
                skipped = max(skipped, ps)

    # Decide verify outcome
    verify_status = None
    if is_verify:
        if err is True or (code is not None and code != 0) or failed > 0 or errors > 0:
            verify_status = "fail"
        elif recognized and passed > 0:
            # A recognized runner summary with zero failures outranks stray log text
            # (a passing suite may print expected tracebacks or "TypeError" in captured logs).
            verify_status = "pass"
        elif _GO_SUMMARY_FAIL_RE.search(text) or _GENERIC_FAIL_RE.search(text):
            verify_status = "fail"
        elif _GO_SUMMARY_OK_RE.search(text) or (code == 0 and err is False):
            verify_status = "pass"
        elif err is False and text.strip():
            # Clean non-error tool_result on a verify command with no error markers
            verify_status = "pass"
        else:
            verify_status = "unknown"

    return {
        "is_error": bool(err) if err is not None else False,
        "exit_code": code,
        "verify_status": verify_status,
        "tests_passed": passed,
        "tests_failed": failed + errors,
        "tests_skipped": skipped,
    }


def _extract_claude_records(path, source_name):
    """Stream raw events from Claude Code or Claude Desktop JSONL including outcomes & tokens."""
    if source_name == "claude-desktop":
        project = _clean_project_name(insight.ClaudeDesktopAdapter._project_of(path))
        session_id = os.path.basename(os.path.dirname(path)) or os.path.splitext(os.path.basename(path))[0]
    else:
        project = _clean_project_name(os.path.basename(os.path.dirname(path)) or "default")
        session_id = os.path.splitext(os.path.basename(path))[0]

    cwd_raw = None
    models = set()
    usage_by_msg = {}
    anon_usage = Counter()
    seen_uuids = set()
    parent_counts = Counter()
    events = []
    signals = Counter()

    try:
        fh = open(path, encoding="utf-8")
    except OSError:
        return None
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue

            ts = _parse_ts_any(e.get("timestamp") or e.get("_audit_timestamp"))
            typ = e.get("type")

            if isinstance(e.get("cwd"), str) and e["cwd"] and cwd_raw is None:
                # Ignore Cowork managed sandbox dirs for cwd_raw
                cand = e["cwd"].rstrip("/\\")
                if source_name != "claude-desktop" or not any(r in cand for r in insight._desktop_roots()):
                    cwd_raw = cand

            # Conversation DAG tracking (detect tree branches / rewinds)
            uid = e.get("uuid")
            puid = e.get("parentUuid")
            if isinstance(uid, str):
                seen_uuids.add(uid)
            if isinstance(puid, str):
                parent_counts[puid] += 1

            if source_name == "claude-desktop":
                if typ == "result":
                    pd = e.get("permission_denials")
                    if isinstance(pd, list) and pd:
                        signals["vetoes"] += len(pd)
                        events.append({"kind": "veto", "ts": ts, "count": len(pd)})
                    continue
                if typ in ("system", "rate_limit_event", "tool_use_summary"):
                    if ts:
                        events.append({"kind": "ts", "ts": ts})
                    continue
                if e.get("parent_tool_use_id"):
                    if ts:
                        events.append({"kind": "ts", "ts": ts})
                    continue

            msg = e.get("message") if isinstance(e.get("message"), dict) else {}
            role = msg.get("role") or e.get("role") or typ
            content = msg.get("content", e.get("content"))

            if role == "assistant":
                model = msg.get("model") or e.get("model")
                if isinstance(model, str) and model and model != "<synthetic>":
                    models.add(model)
                usage = msg.get("usage")
                if isinstance(usage, dict):
                    mid = msg.get("id") or e.get("uuid")
                    u_tuple = (
                        int(usage.get("input_tokens") or 0),
                        int(usage.get("cache_creation_input_tokens") or 0),
                        int(usage.get("cache_read_input_tokens") or 0),
                        int(usage.get("output_tokens") or 0),
                    )
                    if isinstance(mid, str) and mid:
                        prev = usage_by_msg.get(mid, (0, 0, 0, 0))
                        usage_by_msg[mid] = tuple(max(a, b) for a, b in zip(prev, u_tuple))
                    else:
                        anon_usage["input"] += u_tuple[0]
                        anon_usage["cache_create"] += u_tuple[1]
                        anon_usage["cache_read"] += u_tuple[2]
                        anon_usage["output"] += u_tuple[3]

                had_tool = False
                if isinstance(content, list):
                    for b in content:
                        if not isinstance(b, dict) or b.get("type") != "tool_use":
                            continue
                        had_tool = True
                        tev = insight._claude_tool_event(b)
                        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                        edits = _parse_claude_edit_stats(tev["name"], inp)
                        events.append({
                            "kind": "tool_use",
                            "ts": ts,
                            "tool_id": b.get("id"),
                            "name": tev["name"].lower(),
                            "raw_name": tev["name"],
                            "file_raw": tev.get("file"),
                            "file": insight._normalize_path(tev.get("file")),
                            "cmd": tev.get("cmd"),
                            "edits": edits,
                            "delegation": (
                                tev["name"].lower() in insight.DELEGATION_TOOLS
                                or bool((tev.get("meta") or {}).get("background"))
                            ),
                        })
                if not had_tool and ts is not None:
                    events.append({"kind": "assistant_tick", "ts": ts})
                continue

            if role != "user":
                if ts is not None:
                    events.append({"kind": "ts", "ts": ts})
                continue

            # Tool results (previously dropped in insight.py!)
            tur = e.get("toolUseResult") if isinstance(e.get("toolUseResult"), dict) else e.get("tool_use_result")
            if insight._is_tool_result(content) or isinstance(tur, dict):
                if isinstance(content, list):
                    for b in content:
                        if not isinstance(b, dict) or b.get("type") != "tool_result":
                            continue
                        out_txt = _result_text(b.get("content"))
                        if isinstance(tur, dict) and not out_txt:
                            out_txt = _result_text(tur)
                        is_err = b.get("is_error")
                        exit_code = None
                        if isinstance(tur, dict):
                            if tur.get("exitCode") is not None:
                                exit_code = tur.get("exitCode")
                            elif tur.get("interrupted") is True:
                                is_err = True
                        if _TOOL_VETO_RE.search(out_txt):
                            signals["vetoes"] += 1
                            events.append({"kind": "veto", "ts": ts, "count": 1})
                        events.append({
                            "kind": "tool_result",
                            "ts": ts,
                            "tool_id": b.get("tool_use_id"),
                            "output": out_txt,
                            "is_error": is_err,
                            "exit_code": exit_code,
                        })
                elif isinstance(tur, dict):
                    out_txt = _result_text(tur)
                    events.append({
                        "kind": "tool_result",
                        "ts": ts,
                        "tool_id": None,
                        "output": out_txt,
                        "is_error": tur.get("isError"),
                        "exit_code": tur.get("exitCode"),
                    })
                continue

            if e.get("isSidechain") is True or e.get("subagent_type"):
                continue
            if source_name == "claude-desktop" and e.get("isReplay"):
                continue

            raw_text = insight._text_of(content)
            if source_name == "claude-desktop":
                raw_text = insight._strip_uploaded_files(raw_text)
            raw_text = raw_text.strip()

            if _CONTEXT_RESET_RE.match(raw_text):
                signals["context_resets"] += 1
                events.append({"kind": "context_reset", "ts": ts, "cmd": raw_text.split()[0].lower()})
                continue

            if e.get("isMeta") is True or (source_name == "claude-desktop" and e.get("isSynthetic")):
                continue
            if not raw_text or insight._looks_injected(raw_text):
                continue

            events.append({"kind": "prompt", "ts": ts, "text": raw_text})

    tokens = Counter(anon_usage)
    for inp_t, cc_t, cr_t, out_t in usage_by_msg.values():
        tokens["input"] += inp_t
        tokens["cache_create"] += cc_t
        tokens["cache_read"] += cr_t
        tokens["output"] += out_t

    dag_rewinds = sum(max(0, cnt - 1) for cnt in parent_counts.values() if cnt > 1)
    signals["dag_rewinds"] += dag_rewinds

    return {
        "source": source_name,
        "session_id": session_id,
        "project": project,
        "cwd_raw": cwd_raw,
        "models": sorted(models),
        "tokens": dict(tokens),
        "signals": dict(signals),
        "events": events,
    }


def _extract_codex_records(path):
    """Extract raw events, exit codes, diff churn, and token counts from Codex rollout JSONL."""
    session_id = os.path.splitext(os.path.basename(path))[0]
    project = "codex"
    cwd_raw = None
    repo_url = None
    models = set()
    max_tokens = Counter()
    events = []
    signals = Counter()

    try:
        fh = open(path, encoding="utf-8")
    except OSError:
        return None
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = _parse_ts_any(e.get("timestamp"))
            typ = e.get("type")
            payload = e.get("payload") if isinstance(e.get("payload"), dict) else {}

            if typ == "session_meta":
                git = payload.get("git") if isinstance(payload.get("git"), dict) else {}
                repo_url = git.get("repository_url") or repo_url
                if isinstance(payload.get("cwd"), str) and payload["cwd"]:
                    cwd_raw = payload["cwd"].rstrip("/\\")
                project = insight._codex_project(repo_url, cwd_raw)
                session_id = payload.get("id") or session_id
                if ts:
                    events.append({"kind": "ts", "ts": ts})
                continue

            if typ == "turn_context":
                if isinstance(payload.get("model"), str) and payload["model"]:
                    models.add(payload["model"])
                if isinstance(payload.get("cwd"), str) and payload["cwd"] and cwd_raw is None:
                    cwd_raw = payload["cwd"].rstrip("/\\")
                if ts:
                    events.append({"kind": "ts", "ts": ts})
                continue

            if typ == "event_msg":
                if payload.get("type") == "token_count":
                    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
                    tu = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else {}
                    if tu:
                        max_tokens["input"] = max(max_tokens["input"], int(tu.get("input_tokens") or 0))
                        max_tokens["cache_read"] = max(max_tokens["cache_read"], int(tu.get("cached_input_tokens") or 0))
                        max_tokens["output"] = max(max_tokens["output"], int(tu.get("output_tokens") or 0))
                if ts:
                    events.append({"kind": "ts", "ts": ts})
                continue

            if typ != "response_item":
                if ts:
                    events.append({"kind": "ts", "ts": ts})
                continue

            ptype = payload.get("type")
            if ptype == "message":
                if payload.get("role") == "user":
                    text = insight._codex_message_text(payload.get("content")).strip()
                    if _CONTEXT_RESET_RE.match(text):
                        signals["context_resets"] += 1
                        events.append({"kind": "context_reset", "ts": ts, "cmd": text.split()[0].lower()})
                    elif text and not insight._codex_is_injected(text):
                        events.append({"kind": "prompt", "ts": ts, "text": text})
                elif payload.get("role") == "assistant" and ts:
                    events.append({"kind": "assistant_tick", "ts": ts})
                continue

            if ptype == "function_call":
                name = (payload.get("name") or "").strip()
                args = insight._codex_args(payload.get("arguments"))
                call_id = payload.get("call_id")
                if name in ("exec_command", "shell", "local_shell", "container.exec"):
                    # Older Codex rollouts call `shell` with an argv list
                    # (["bash", "-lc", "pytest -q"]); newer ones call `exec_command` with a string.
                    events.append({
                        "kind": "tool_use",
                        "ts": ts,
                        "tool_id": call_id,
                        "name": "bash",
                        "raw_name": name,
                        "file_raw": None,
                        "file": None,
                        "cmd": _cmd_text(args.get("cmd") or args.get("command")),
                        "edits": [],
                        "delegation": False,
                    })
                elif name == "update_plan":
                    events.append({
                        "kind": "tool_use",
                        "ts": ts,
                        "tool_id": call_id,
                        "name": "enterplanmode",
                        "raw_name": "update_plan",
                        "file_raw": None,
                        "file": None,
                        "cmd": None,
                        "edits": [],
                        "delegation": True,
                    })
                elif name:
                    fpath = args.get("path") if isinstance(args, dict) else None
                    events.append({
                        "kind": "tool_use",
                        "ts": ts,
                        "tool_id": call_id,
                        "name": name.lower(),
                        "raw_name": name,
                        "file_raw": fpath,
                        "file": insight._normalize_path(fpath),
                        "cmd": None,
                        "edits": [],
                        "delegation": name.lower() in insight.DELEGATION_TOOLS,
                    })
                continue

            if ptype == "custom_tool_call":
                name = (payload.get("name") or "").strip()
                call_id = payload.get("call_id")
                if name == "apply_patch":
                    edits = _parse_codex_patch_stats(payload.get("input", ""))
                    if edits:
                        for idx, ed in enumerate(edits):
                            events.append({
                                "kind": "tool_use",
                                "ts": ts,
                                "tool_id": call_id if idx == 0 else None,
                                "name": ed["action"],
                                "raw_name": "apply_patch",
                                "file_raw": ed["file_raw"],
                                "file": ed["file"],
                                "cmd": None,
                                "edits": [ed],
                                "delegation": False,
                            })
                    else:
                        events.append({
                            "kind": "tool_use",
                            "ts": ts,
                            "tool_id": call_id,
                            "name": "apply_patch",
                            "raw_name": "apply_patch",
                            "file_raw": None,
                            "file": None,
                            "cmd": None,
                            "edits": [],
                            "delegation": False,
                        })
                elif name:
                    events.append({
                        "kind": "tool_use",
                        "ts": ts,
                        "tool_id": call_id,
                        "name": name.lower(),
                        "raw_name": name,
                        "file_raw": None,
                        "file": None,
                        "cmd": None,
                        "edits": [],
                        "delegation": name.lower() in insight.DELEGATION_TOOLS,
                    })
                continue

            if ptype in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
                raw_out = payload.get("output")
                out_txt = ""
                exit_code = None
                is_err = None
                if isinstance(raw_out, str):
                    try:
                        parsed = json.loads(raw_out)
                        if isinstance(parsed, dict):
                            out_txt = parsed.get("output") or raw_out
                            meta = parsed.get("metadata") if isinstance(parsed.get("metadata"), dict) else {}
                            if meta.get("exit_code") is not None:
                                exit_code = int(meta["exit_code"])
                        else:
                            out_txt = raw_out
                    except (ValueError, TypeError):
                        out_txt = raw_out
                elif isinstance(raw_out, dict):
                    out_txt = raw_out.get("output") or _result_text(raw_out)
                    meta = raw_out.get("metadata") if isinstance(raw_out.get("metadata"), dict) else {}
                    if meta.get("exit_code") is not None:
                        exit_code = int(meta["exit_code"])
                events.append({
                    "kind": "tool_result",
                    "ts": ts,
                    "tool_id": payload.get("call_id"),
                    "output": out_txt,
                    "is_error": is_err,
                    "exit_code": exit_code,
                })
                continue

            if ptype == "local_shell_call":
                action = payload.get("action") if isinstance(payload.get("action"), dict) else {}
                events.append({
                    "kind": "tool_use",
                    "ts": ts,
                    "tool_id": payload.get("call_id"),
                    "name": "bash",
                    "raw_name": "local_shell_call",
                    "file_raw": None,
                    "file": None,
                    "cmd": _cmd_text(action.get("command")),
                    "edits": [],
                    "delegation": False,
                })
                continue

            if ptype in ("web_search_call", "tool_search_call", "image_generation_call"):
                tmap = {
                    "web_search_call": "web_search",
                    "tool_search_call": "tool_search",
                    "image_generation_call": "image_generation",
                }
                events.append({
                    "kind": "tool_use",
                    "ts": ts,
                    "tool_id": payload.get("call_id"),
                    "name": tmap[ptype],
                    "raw_name": tmap[ptype],
                    "file_raw": None,
                    "file": None,
                    "cmd": None,
                    "edits": [],
                    "delegation": False,
                })

    return {
        "source": "codex",
        "session_id": session_id,
        "project": project,
        "cwd_raw": cwd_raw,
        "models": sorted(models),
        "tokens": dict(max_tokens),
        "signals": dict(signals),
        "events": events,
    }


def _extract_cursor_sessions(path):
    """Extract sessions + tool outcomes/edits from Cursor SQLite state.vscdb (read-only WAL copy)."""
    tmpdir = tempfile.mkdtemp(prefix="bench-cursor-")
    tmpdb = os.path.join(tmpdir, "state.vscdb")
    conn = None
    sessions = []
    try:
        shutil.copyfile(path, tmpdb)
        for sfx in ("-wal", "-shm"):
            side = path + sfx
            if os.path.exists(side):
                try:
                    shutil.copyfile(side, tmpdb + sfx)
                except OSError:
                    pass
        conn = sqlite3.connect(f"file:{tmpdb}?mode=ro", uri=True)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    except (OSError, sqlite3.Error):
        if conn is not None:
            conn.close()
        shutil.rmtree(tmpdir, ignore_errors=True)
        return []

    try:
        if "cursorDiskKV" in tables:
            inner = conn.cursor()
            has_headers = "composerHeaders" in tables
            for composer_id, data in insight.CursorAdapter._composer_rows(conn, has_headers):
                wsi = data.get("workspaceIdentifier") if isinstance(data, dict) else None
                uri = wsi.get("uri") if isinstance(wsi, dict) else None
                cwd_raw = uri.get("fsPath") if isinstance(uri, dict) and isinstance(uri.get("fsPath"), str) else None
                project = insight.CursorAdapter._composer_project(data)
                models = set()
                mc = data.get("modelConfig") if isinstance(data, dict) else None
                if isinstance(mc, dict) and isinstance(mc.get("modelName"), str) and mc["modelName"]:
                    models.add(mc["modelName"])

                headers = data.get("fullConversationHeadersOnly") or data.get("conversation") or []
                bubble_ids = [
                    h["bubbleId"] for h in headers if isinstance(h, dict) and h.get("bubbleId")
                ] if isinstance(headers, list) else []
                if not bubble_ids:
                    try:
                        brows = inner.execute(
                            "SELECT key FROM cursorDiskKV WHERE key LIKE ?",
                            (f"bubbleId:{composer_id}:%",),
                        ).fetchall()
                        bubble_ids = [k.split(":")[-1] for (k,) in brows]
                    except sqlite3.Error:
                        bubble_ids = []

                events = []
                signals = Counter()
                for bid in bubble_ids:
                    try:
                        brow = inner.execute(
                            "SELECT value FROM cursorDiskKV WHERE key = ? LIMIT 1",
                            (f"bubbleId:{composer_id}:{bid}",),
                        ).fetchone()
                    except sqlite3.Error:
                        continue
                    if not brow:
                        continue
                    try:
                        bubble = json.loads(brow[0])
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(bubble, dict):
                        continue
                    ts = _parse_ts_any(bubble.get("createdAt"))
                    mi = bubble.get("modelInfo")
                    if isinstance(mi, dict) and isinstance(mi.get("modelName"), str) and mi["modelName"]:
                        models.add(mi["modelName"])

                    if bubble.get("type") == 1:
                        text = (bubble.get("text") or "").strip()
                        if _CONTEXT_RESET_RE.match(text):
                            signals["context_resets"] += 1
                            events.append({"kind": "context_reset", "ts": ts, "cmd": text.split()[0].lower()})
                        elif text and not insight._looks_injected(text):
                            events.append({"kind": "prompt", "ts": ts, "text": text})
                        continue

                    tfd = bubble.get("toolFormerData")
                    if isinstance(tfd, dict):
                        raw_name = tfd.get("name") or tfd.get("toolName") or ""
                        canon, fpath_norm, cmd = insight.CursorAdapter._map_tool(raw_name, tfd)
                        params = tfd.get("params") or tfd.get("rawArgs") or {}
                        if isinstance(params, str):
                            try:
                                params = json.loads(params)
                            except (ValueError, TypeError):
                                params = {}
                        if not isinstance(params, dict):
                            params = {}
                        file_raw = params.get("target_file") or params.get("path") or params.get("file_path")
                        edits = _parse_claude_edit_stats(canon, dict(params, file_path=file_raw))
                        tid = f"cursor:{bid}"
                        events.append({
                            "kind": "tool_use",
                            "ts": ts,
                            "tool_id": tid,
                            "name": canon.lower(),
                            "raw_name": raw_name or canon,
                            "file_raw": file_raw,
                            "file": fpath_norm,
                            "cmd": cmd,
                            "edits": edits,
                            "delegation": canon.lower() in insight.DELEGATION_TOOLS,
                        })
                        decision = tfd.get("userDecision")
                        if decision == "rejected":
                            signals["vetoes"] += 1
                            events.append({"kind": "veto", "ts": ts, "count": 1})
                        status = str(tfd.get("status") or "").lower()
                        raw_res = tfd.get("result") or tfd.get("rawResult") or ""
                        out_txt = _result_text(raw_res) if isinstance(raw_res, (dict, list)) else str(raw_res or "")
                        is_err = (status in ("error", "failed", "cancelled")) or (decision == "rejected")
                        exit_code = raw_res.get("exitCode") if isinstance(raw_res, dict) else None
                        if status or out_txt or exit_code is not None or is_err:
                            events.append({
                                "kind": "tool_result",
                                "ts": ts,
                                "tool_id": tid,
                                "output": out_txt,
                                "is_error": is_err,
                                "exit_code": exit_code,
                            })
                    elif ts:
                        events.append({"kind": "assistant_tick", "ts": ts})

                if events:
                    sessions.append({
                        "source": "cursor",
                        "session_id": composer_id,
                        "project": project,
                        "cwd_raw": cwd_raw.rstrip("/\\") if cwd_raw else None,
                        "models": sorted(models),
                        "tokens": {},
                        "signals": dict(signals),
                        "events": events,
                    })
        elif "ItemTable" in tables:
            sid = os.path.basename(os.path.dirname(path)) or "cursor-workspace"
            row = conn.execute("SELECT value FROM ItemTable WHERE key = 'aiService.prompts' LIMIT 1").fetchone()
            if row:
                try:
                    prompts = json.loads(row[0])
                except (ValueError, TypeError):
                    prompts = []
                events = []
                if isinstance(prompts, list):
                    for p in prompts:
                        txt = ((p.get("text") if isinstance(p, dict) else str(p)) or "").strip()
                        if txt and not insight._looks_injected(txt):
                            events.append({"kind": "prompt", "ts": None, "text": txt})
                if events:
                    sessions.append({
                        "source": "cursor",
                        "session_id": sid,
                        "project": "cursor",
                        "cwd_raw": None,
                        "models": [],
                        "tokens": {},
                        "signals": {},
                        "events": events,
                    })
    finally:
        if conn is not None:
            conn.close()
        shutil.rmtree(tmpdir, ignore_errors=True)
    return sessions


def discover_sources(source="auto", explicit_path=None):
    """Discover deduplicated files per source without mutating any archive."""
    out = {}
    if explicit_path:
        p = os.path.expanduser(explicit_path)
        if source in ("auto", "all"):
            if source == "auto":
                ad = insight.detect_adapter()
                files = insight._dedupe_sessions(ad.discover(p)) if getattr(ad, "archive_enabled", False) else ad.discover(p)
                if files:
                    out[ad.name] = files
            else:
                for name, ad in insight.ADAPTERS.items():
                    files = ad.discover(p)
                    if getattr(ad, "archive_enabled", False):
                        files = insight._dedupe_sessions(files)
                    if files:
                        out[name] = files
        else:
            ad = insight.get_adapter(source)
            if not ad:
                raise ValueError(f"Unknown source: {source}")
            files = ad.discover(p)
            if getattr(ad, "archive_enabled", False):
                files = insight._dedupe_sessions(files)
            if files:
                out[source] = files
        return out

    sources_to_scan = list(insight.ADAPTERS.keys()) if source == "all" else (
        [insight.detect_adapter().name] if source == "auto" else [source]
    )
    arch_dir = os.path.expanduser(os.environ.get("CLAUDE_INSIGHT_ARCHIVE", insight.DEFAULT_ARCHIVE_DIR))
    for name in sources_to_scan:
        ad = insight.get_adapter(name)
        if not ad:
            raise ValueError(f"Unknown source: {source}")
        files = ad.discover(None)
        if getattr(ad, "archive_enabled", False) and os.path.isdir(arch_dir):
            # Read-only merge with archive so we recover sessions beyond Claude's 30d window
            if name == "claude-desktop":
                arch_files = sorted(glob.glob(os.path.join(arch_dir, "**", "audit.jsonl"), recursive=True))
            else:
                arch_files = [
                    fp for fp in insight._filter_transcripts(
                        sorted(glob.glob(os.path.join(arch_dir, "**", "*.jsonl"), recursive=True))
                    )
                    if not insight._is_cowork(fp)
                ]
            files = insight._dedupe_sessions(list(files) + arch_files)
        if files:
            out[name] = files
    return out


def _extract_adapter_sessions(path, adapter):
    """Generic fallback extractor using any insight.ADAPTERS adapter's iter_events stream
    (automatically covers Google Antigravity, Vercel fx, and any future adapters)."""
    sessions = []
    cur = None
    last_ts = None

    def _flush(s):
        if s and s["events"]:
            sessions.append(s)

    for ev in adapter.iter_events(path):
        role = ev.get("role")
        if role == "session":
            _flush(cur)
            cur = {
                "source": adapter.name,
                "session_id": ev.get("session_id") or os.path.splitext(os.path.basename(path))[0],
                "project": _clean_project_name(ev.get("project") or adapter.name),
                "cwd_raw": None,
                "models": [],
                "tokens": {},
                "signals": {},
                "events": [],
            }
            last_ts = None
            continue
        if cur is None:
            cur = {
                "source": adapter.name,
                "session_id": os.path.splitext(os.path.basename(path))[0],
                "project": adapter.name,
                "cwd_raw": None,
                "models": [],
                "tokens": {},
                "signals": {},
                "events": [],
            }
        if role == "ts":
            ts = _parse_ts_any(ev.get("ts"))
            if ts is not None:
                last_ts = ts
                cur["events"].append({"kind": "ts", "ts": ts})
            continue
        if role == "user":
            text = (ev.get("text") or "").strip()
            if _CONTEXT_RESET_RE.match(text):
                cur["signals"]["context_resets"] = cur["signals"].get("context_resets", 0) + 1
                cur["events"].append({"kind": "context_reset", "ts": last_ts, "cmd": text.split()[0].lower()})
            elif text:
                cur["events"].append({"kind": "prompt", "ts": last_ts, "text": text})
            continue
        if role == "tool":
            name = (ev.get("name") or "unknown").lower()
            meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
            fpath = ev.get("file")
            cur["events"].append({
                "kind": "tool_use",
                "ts": last_ts,
                "tool_id": None,
                "name": name,
                "raw_name": ev.get("name") or name,
                "file_raw": fpath,
                "file": insight._normalize_path(fpath),
                "cmd": ev.get("cmd"),
                "edits": [],
                "delegation": (name in insight.DELEGATION_TOOLS or bool(meta.get("background"))),
            })
            continue
        if role == "signal":
            sname = ev.get("name", "signal")
            val = int(ev.get("value", 1) or 0)
            cur["signals"][sname] = cur["signals"].get(sname, 0) + val
            if sname in ("permission_denials", "tool_rejections"):
                cur["events"].append({"kind": "veto", "ts": last_ts, "count": val})
    _flush(cur)
    return sessions


def extract_raw_sessions(source="auto", explicit_path=None):
    """Extract raw enriched session dicts across discovered sources."""
    discovered = discover_sources(source=source, explicit_path=explicit_path)
    sessions = []
    for src_name, files in discovered.items():
        if src_name in ("claude-code", "claude-desktop"):
            for fp in files:
                rec = _extract_claude_records(fp, src_name)
                if rec and rec["events"]:
                    sessions.append(rec)
        elif src_name == "codex":
            for fp in files:
                rec = _extract_codex_records(fp)
                if rec and rec["events"]:
                    sessions.append(rec)
        elif src_name == "cursor":
            for fp in files:
                sessions.extend(_extract_cursor_sessions(fp))
        else:
            ad = insight.get_adapter(src_name)
            if ad is not None:
                for fp in files:
                    sessions.extend(_extract_adapter_sessions(fp, ad))
    return sessions


# --------------------------------------------------------------------------- #
# Episode segmentation & outcome metrics
# --------------------------------------------------------------------------- #

def _segment_events_into_episodes(events, episode_gap_seconds=DEFAULT_EPISODE_GAP_SECONDS):
    """Split a session event list into discrete task episodes."""
    episodes = []
    cur = []
    cur_has_work = False
    last_ts = None

    for ev in events:
        ts = ev.get("ts")
        kind = ev.get("kind")
        if kind == "context_reset":
            if cur and cur_has_work:
                episodes.append(cur)
                cur = []
                cur_has_work = False
            cur.append(ev)
            last_ts = ts or last_ts
            continue

        if ts is not None and last_ts is not None and cur and cur_has_work:
            gap = (ts - last_ts).total_seconds()
            if gap > episode_gap_seconds and kind == "prompt":
                episodes.append(cur)
                cur = []
                cur_has_work = False

        cur.append(ev)
        if kind in ("prompt", "tool_use"):
            cur_has_work = True
        if ts is not None:
            last_ts = ts

    if cur:
        episodes.append(cur)
    return [ep for ep in episodes if any(e.get("kind") == "prompt" for e in ep)]


def _summarize_episode(session_meta, ep_idx, events, redact_text=False, anonymizer=None):
    """Compute outcome, churn, review latency, and behavioral metrics for one episode."""
    raw_sid = session_meta["session_id"]
    sid = anonymizer.session(raw_sid) if anonymizer else raw_sid
    ep_id = f"{sid}::ep{ep_idx:02d}"
    source = session_meta["source"]
    raw_proj = _clean_project_name(session_meta["project"])
    project = anonymizer.project(raw_proj) if anonymizer else raw_proj

    tool_by_id = {}
    tool_outcomes = []
    prompts = []
    tss = [e["ts"] for e in events if e.get("ts") is not None]
    tss_sorted = sorted(tss)

    active_s = 0.0
    for i in range(len(tss_sorted) - 1):
        active_s += min(max(0.0, (tss_sorted[i + 1] - tss_sorted[i]).total_seconds()), insight.GAP_CAP_SECONDS)

    # First pass: index tool_use by tool_id so tool_result can resolve command & verify status
    for ev in events:
        if ev.get("kind") == "tool_use" and ev.get("tool_id"):
            tool_by_id[ev["tool_id"]] = ev

    # Timing: agent compute vs human review latency
    agent_s = 0.0
    human_review_s = 0.0
    post_edit_review_gaps = []
    rubber_stamps = 0
    pending_edit_lines = 0
    last_actor = None
    last_actor_ts = None

    # Verification & Edit/Churn tracking
    verify_attempts = verify_passes = verify_failures = verify_unknown = 0
    tests_passed = tests_failed = tests_skipped = 0
    open_edit_ep = False
    unverified_edit_episodes = 0
    last_verify_status = None
    pending_fail_recovery = False
    recovery_high = recovery_low = 0

    edit_events = write_events = 0
    edit_lines_added = edit_lines_removed = 0
    write_lines_added = 0
    file_edit_counts = Counter()
    edited_raw_files = {}       # norm_file -> raw_path (for local git lookup only)
    ai_line_keys = defaultdict(set)  # norm_file -> normalized lines the AI wrote (git attribution only)
    prior_old_sigs = defaultdict(set)
    prior_new_sigs = defaultdict(set)
    self_reverts = 0
    thrash_files = set()
    recent_fail_or_veto = False
    edits_after_fail = set()

    context_resets = 0
    vetoes = 0
    tool_calls = 0
    delegation_events = 0
    read_events = 0
    web_events = 0
    saw_source_gather = False
    source_grounded_writes = 0
    code_edited = doc_edited = config_edited = 0
    code_reads = doc_reads = 0
    last_tool_was_action = False
    corrections = 0
    high_info_corrections = 0
    low_info_corrections = 0
    rewrite_cues = 0
    last_prompt_was_pushback = False
    last_tool_is_error = False
    last_action_was_veto = False

    brief_constraint = brief_artifact = brief_intent = 0
    prompt_lengths = []

    for ev in events:
        kind = ev.get("kind")
        ts = ev.get("ts")

        if kind == "context_reset":
            context_resets += 1
            continue

        if kind == "veto":
            vetoes += int(ev.get("count") or 1)
            recent_fail_or_veto = True
            last_action_was_veto = True
            continue

        if kind == "prompt":
            text = ev.get("text", "")
            prompts.append(text)
            prompt_lengths.append(len(text))
            if insight._has_constraint(text):
                brief_constraint += 1
            if insight.ARTIFACT_RE.search(text):
                brief_artifact += 1
            if insight._has_intent(text):
                brief_intent += 1

            # Human review latency: agent/tool finished -> human replied
            if ts is not None and last_actor == "agent" and last_actor_ts is not None:
                gap = (ts - last_actor_ts).total_seconds()
                if 0 <= gap <= HUMAN_REVIEW_CAP_SECONDS:
                    human_review_s += gap
                    if pending_edit_lines > 0:
                        post_edit_review_gaps.append(gap)
                        if gap <= RUBBER_STAMP_MAX_SECONDS and pending_edit_lines >= RUBBER_STAMP_MIN_LINES:
                            rubber_stamps += 1
            pending_edit_lines = 0
            last_actor = "user"
            if ts is not None:
                last_actor_ts = ts

            # Correction, rewrite-cue & fail-recovery classification
            head = text[:160]
            high_info = bool(
                re.search(r"\d", text)
                or insight.ARTIFACT_RE.search(text)
                or len(text.split()) >= 8
                or insight._has_intent(text)
            )
            is_praise = bool(insight.PRAISE_CUE.search(head))
            is_corr = bool(insight.CORRECTION_CUE.search(head) and not is_praise and last_tool_was_action)
            is_rew = bool(_REWRITE_CUE_RE.search(text) and not is_praise and (last_tool_was_action or len(prompts) >= 2))
            if is_corr:
                corrections += 1
                if high_info:
                    high_info_corrections += 1
                else:
                    low_info_corrections += 1
            if is_rew:
                rewrite_cues += 1
            last_prompt_was_pushback = (is_corr or is_rew)

            if pending_fail_recovery:
                if high_info:
                    recovery_high += 1
                else:
                    recovery_low += 1
                pending_fail_recovery = False

            if open_edit_ep and (insight._VERIFY_PROMPT_RE.search(text) or insight._VERIFY_EVIDENCE_RE.search(text)):
                open_edit_ep = False
            last_tool_was_action = False
            continue

        if kind in ("tool_use", "tool_result", "assistant_tick"):
            if ts is not None and last_actor_ts is not None and last_actor in ("user", "agent"):
                gap = (ts - last_actor_ts).total_seconds()
                if 0 <= gap <= AGENT_WORK_CAP_SECONDS:
                    agent_s += gap
            last_actor = "agent"
            if ts is not None:
                last_actor_ts = ts

        if kind == "tool_use":
            tool_calls += 1
            last_tool_was_action = True
            last_action_was_veto = False
            if ev.get("delegation"):
                delegation_events += 1

            tname = (ev.get("name") or "").lower()
            cmd = _cmd_text(ev.get("cmd"))
            is_verify_cmd = (tname == "bash" and check_kind(cmd) is not None)

            if tname in insight.READ_TOOLS:
                read_events += 1
                saw_source_gather = True
                rf_kind = _file_kind(ev.get("file"))
                if rf_kind == "code":
                    code_reads += 1
                elif rf_kind == "doc":
                    doc_reads += 1
            elif tname in _WEB_TOOLS:
                web_events += 1
                saw_source_gather = True

            # Track edits & churn
            if ev.get("edits"):
                for ed in ev["edits"]:
                    act = ed.get("action", "edit")
                    add_n = int(ed.get("added") or 0)
                    rem_n = int(ed.get("removed") or 0)
                    if act == "write":
                        write_events += 1
                        write_lines_added += add_n
                        if saw_source_gather:
                            source_grounded_writes += 1
                    else:
                        edit_events += 1
                        edit_lines_added += add_n
                        edit_lines_removed += rem_n
                    pending_edit_lines += add_n + rem_n
                    open_edit_ep = True
                    nf = ed.get("file") or ev.get("file")
                    rf = ed.get("file_raw") or ev.get("file_raw")
                    if nf:
                        fk = _file_kind(nf)
                        if fk == "code":
                            code_edited += 1
                        elif fk == "doc":
                            doc_edited += 1
                        elif fk == "config":
                            config_edited += 1
                        file_edit_counts[nf] += 1
                        if rf and nf not in edited_raw_files:
                            edited_raw_files[nf] = rf
                        for ln in ed.get("added_lines") or ():
                            k = _ai_line_key(ln)
                            if k:
                                ai_line_keys[nf].add(k)
                        if recent_fail_or_veto:
                            edits_after_fail.add(nf)
                        if ed.get("new_sig") and ed["new_sig"] in prior_old_sigs[nf]:
                            self_reverts += 1
                        if ed.get("old_sig"):
                            prior_old_sigs[nf].add(ed["old_sig"])
                        if ed.get("new_sig"):
                            prior_new_sigs[nf].add(ed["new_sig"])
            elif tname in insight.EDIT_TOOLS:
                if tname == "write":
                    write_events += 1
                    if saw_source_gather:
                        source_grounded_writes += 1
                else:
                    edit_events += 1
                open_edit_ep = True
                nf = ev.get("file")
                rf = ev.get("file_raw")
                if nf:
                    fk = _file_kind(nf)
                    if fk == "code":
                        code_edited += 1
                    elif fk == "doc":
                        doc_edited += 1
                    elif fk == "config":
                        config_edited += 1
                    file_edit_counts[nf] += 1
                    if rf and nf not in edited_raw_files:
                        edited_raw_files[nf] = rf
                    if recent_fail_or_veto:
                        edits_after_fail.add(nf)

            # Fallback if no paired tool_result exists (e.g., partial logs): track command invocation
            if is_verify_cmd and not ev.get("tool_id"):
                verify_attempts += 1
                verify_unknown += 1
                open_edit_ep = False
            continue

        if kind == "tool_result":
            src_tool = tool_by_id.get(ev.get("tool_id"))
            cmd = _cmd_text((src_tool or {}).get("cmd"))
            tname = (src_tool or {}).get("name") or ""
            ck = check_kind(cmd) if tname == "bash" else None
            is_verify = ck is not None
            parsed = parse_command_outcome(
                ev.get("output", ""),
                is_error=ev.get("is_error"),
                exit_code=ev.get("exit_code"),
                is_verify=is_verify,
            )
            last_tool_is_error = bool(parsed["is_error"])

            if is_verify:
                verify_attempts += 1
                tests_passed += parsed["tests_passed"]
                tests_failed += parsed["tests_failed"]
                tests_skipped += parsed["tests_skipped"]
                st = parsed["verify_status"] or "unknown"
                last_verify_status = st
                if st == "pass":
                    verify_passes += 1
                    open_edit_ep = False
                    pending_fail_recovery = False
                    recent_fail_or_veto = False
                elif st == "fail":
                    verify_failures += 1
                    pending_fail_recovery = True
                    recent_fail_or_veto = True
                    open_edit_ep = False
                else:
                    verify_unknown += 1
                    open_edit_ep = False
            elif parsed["is_error"]:
                recent_fail_or_veto = True

            if is_verify or parsed["is_error"]:
                tool_outcomes.append({
                    "episode_id": ep_id,
                    "session_id": sid,
                    "source": source,
                    "tool": tname or "unknown",
                    "cmd": None if anonymizer else (insight._scrub_paths(cmd[:200]) if cmd else None),
                    "is_verify": is_verify,
                    "check_kind": ck,
                    "verify_status": parsed["verify_status"],
                    "is_error": parsed["is_error"],
                    "exit_code": parsed["exit_code"],
                    "tests_passed": parsed["tests_passed"],
                    "tests_failed": parsed["tests_failed"],
                })

    if open_edit_ep:
        unverified_edit_episodes += 1

    # Handle verify tools that had a tool_id but no corresponding tool_result record in logs
    seen_verify_ids = {
        ev.get("tool_id") for ev in events
        if ev.get("kind") == "tool_result" and ev.get("tool_id")
    }
    for ev in events:
        if (
            ev.get("kind") == "tool_use"
            and ev.get("tool_id")
            and ev.get("tool_id") not in seen_verify_ids
            and ev.get("name") == "bash"
            and check_kind(ev.get("cmd")) is not None
        ):
            verify_attempts += 1
            verify_unknown += 1

    for nf, cnt in file_edit_counts.items():
        if cnt >= 3 or (cnt >= 2 and nf in edits_after_fail):
            thrash_files.add(nf)

    n_prompts = len(prompts)
    total_edits = edit_events + write_events
    re_edits = sum(max(0, cnt - 1) for cnt in file_edit_counts.values())
    lines_added = edit_lines_added + write_lines_added
    lines_removed = edit_lines_removed

    work_track = _classify_work_track(
        source=source,
        prompts=prompts,
        tool_calls=tool_calls,
        verify_attempts=verify_attempts,
        code_edited=code_edited,
        doc_edited=doc_edited,
        config_edited=config_edited,
        code_reads=code_reads,
        doc_reads=doc_reads,
        web_events=web_events,
        edit_events=edit_events,
        write_events=write_events,
    )
    complexity_tier = _classify_complexity_tier(
        work_track=work_track,
        prompt_count=n_prompts,
        tool_calls=tool_calls,
        distinct_files_edited=len(file_edit_counts),
        edit_lines_added=edit_lines_added,
        edit_lines_removed=edit_lines_removed,
        write_lines_added=write_lines_added,
        verify_attempts=verify_attempts,
        read_events=read_events,
        web_events=web_events,
    )

    ended_with_verify_pass = bool(verify_attempts > 0 and last_verify_status == "pass" and not open_edit_ep)
    ended_with_verify_fail = bool(verify_attempts > 0 and last_verify_status == "fail")
    ended_with_unverified_edits = bool(total_edits > 0 and verify_attempts == 0) or open_edit_ep
    first_pass_clean = bool(
        n_prompts > 0 and corrections == 0 and rewrite_cues == 0 and vetoes == 0 and verify_failures == 0
    )
    ended_cleanly = bool(
        not ended_with_verify_fail and not last_prompt_was_pushback and not last_action_was_veto
        and (ended_with_verify_pass or not last_tool_is_error)
    )
    has_deliverable = bool(total_edits > 0)
    source_grounded_rate = round(min(1.0, source_grounded_writes / write_events), 4) if write_events > 0 else None

    edited_files_out = sorted(
        (anonymizer.file(f) for f in file_edit_counts.keys()) if anonymizer else file_edit_counts.keys()
    )

    first_p = prompts[0] if prompts else ""
    first_prompt_has_constraint = bool(first_p and insight._has_constraint(first_p))
    first_prompt_has_artifact = bool(first_p and insight.ARTIFACT_RE.search(first_p))
    first_prompt_has_intent = bool(first_p and insight._has_intent(first_p))

    record = {
        "episode_id": ep_id,
        "session_id": sid,
        "source": source,
        "project": project,
        "work_track": work_track,
        "complexity_tier": complexity_tier,
        "models": session_meta["models"],
        "start_ts": _iso_utc(tss_sorted[0]) if tss_sorted else None,
        "end_ts": _iso_utc(tss_sorted[-1]) if tss_sorted else None,
        "active_seconds": round(active_s, 2),
        "agent_work_seconds": round(agent_s, 2),
        "human_review_seconds": round(human_review_s, 2),
        "post_edit_review_median_s": (
            round(statistics.median(post_edit_review_gaps), 2) if post_edit_review_gaps else None
        ),
        "fast_rubber_stamps": rubber_stamps,
        "prompt_count": n_prompts,
        "first_prompt_chars": len(first_p),
        "first_prompt_has_constraint": first_prompt_has_constraint,
        "first_prompt_has_artifact": first_prompt_has_artifact,
        "first_prompt_has_intent": first_prompt_has_intent,
        "avg_prompt_chars": round(sum(prompt_lengths) / n_prompts, 1) if n_prompts else 0.0,
        "constraint_rate": round(brief_constraint / n_prompts, 4) if n_prompts else 0.0,
        "artifact_rate": round(brief_artifact / n_prompts, 4) if n_prompts else 0.0,
        "intent_rate": round(brief_intent / n_prompts, 4) if n_prompts else 0.0,
        "correction_count": corrections,
        "high_info_corrections": high_info_corrections,
        "low_info_corrections": low_info_corrections,
        "rewrite_cues": rewrite_cues,
        "recovery_after_fail_high_info": recovery_high,
        "recovery_after_fail_low_info": recovery_low,
        "tool_calls": tool_calls,
        "read_events": read_events,
        "web_events": web_events,
        "delegation_events": delegation_events,
        "context_resets": context_resets,
        "vetoes": vetoes,
        "edit_events": edit_events,
        "write_events": write_events,
        "total_edits": total_edits,
        "has_deliverable": has_deliverable,
        "source_grounded_writes": source_grounded_writes,
        "source_grounded_rate": source_grounded_rate,
        "code_file_touches": code_edited + code_reads,
        "doc_file_touches": doc_edited + doc_reads,
        "config_file_touches": config_edited,
        "distinct_files_edited": len(file_edit_counts),
        "re_edits": re_edits,
        "thrash_files_count": len(thrash_files),
        "self_reverts": self_reverts,
        "edit_lines_added": edit_lines_added,
        "edit_lines_removed": edit_lines_removed,
        "write_lines_added": write_lines_added,
        "lines_added": lines_added,
        "lines_removed": lines_removed,
        "verify_attempts": verify_attempts,
        "verify_passes": verify_passes,
        "verify_failures": verify_failures,
        "verify_unknown": verify_unknown,
        "verify_pass_rate": (
            round(verify_passes / (verify_passes + verify_failures), 4)
            if (verify_passes + verify_failures) else None
        ),
        "tests_passed": tests_passed,
        "tests_failed": tests_failed,
        "tests_skipped": tests_skipped,
        "unverified_edit_episodes": unverified_edit_episodes,
        "first_pass_clean": first_pass_clean,
        "ended_cleanly": ended_cleanly,
        "ended_with_verify_pass": ended_with_verify_pass,
        "ended_with_verify_fail": ended_with_verify_fail,
        "ended_with_unverified_edits": ended_with_unverified_edits,
        "edited_files": edited_files_out,
    }
    if not redact_text and not anonymizer:
        record["prompt_previews"] = [insight._scrub_paths(p[:180]) for p in prompts[:5]]

    # Internal metadata used only for local git survival join (stripped before serializing)
    internal = {
        "cwd_raw": session_meta.get("cwd_raw"),
        "edited_raw_files": edited_raw_files,
        "ai_line_keys": dict(ai_line_keys),
        "start_dt": tss_sorted[0] if tss_sorted else None,
        "end_dt": tss_sorted[-1] if tss_sorted else None,
    }
    return record, tool_outcomes, internal


# --------------------------------------------------------------------------- #
# Exogenous Git Ground Truth: commit match & HEAD line survival (git blame)
# --------------------------------------------------------------------------- #

def _run_git(args, cwd, timeout=5):
    try:
        cp = subprocess.run(
            ["git", "--no-pager", *args],
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return cp.returncode, cp.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _resolve_git_root(cwd_raw, edited_raw_files, explicit_repo_root=None):
    if explicit_repo_root:
        rp = os.path.abspath(os.path.expanduser(explicit_repo_root))
        rc, top = _run_git(["rev-parse", "--show-toplevel"], rp)
        if rc == 0 and top.strip():
            return os.path.realpath(top.strip())
    candidates = []
    if cwd_raw and os.path.isdir(cwd_raw):
        candidates.append(cwd_raw)
    for fp in edited_raw_files.values():
        if isinstance(fp, str):
            d = os.path.dirname(fp)
            if os.path.isdir(d):
                candidates.append(d)
                break
    for cand in candidates:
        rc, top = _run_git(["rev-parse", "--show-toplevel"], cand)
        if rc == 0 and top.strip():
            return os.path.realpath(top.strip())
    return None


def _to_repo_rel(raw_path, repo_root, cwd_raw):
    if not isinstance(raw_path, str) or not raw_path:
        return None
    cand = raw_path
    if not os.path.isabs(cand) and cwd_raw:
        cand = os.path.join(cwd_raw, cand)
    if not os.path.isabs(cand):
        cand = os.path.join(repo_root, cand)
    real_p = os.path.realpath(cand)
    try:
        rel = os.path.relpath(real_p, repo_root)
    except ValueError:
        return None
    if rel.startswith("..") or rel == ".":
        return None
    return rel.replace("\\", "/")


def _commit_added_lines(repo_root, sha, rel_files):
    """Count lines added/modified per file in commit `sha` within `rel_files`."""
    rc, out = _run_git(["show", "--numstat", "--format=", sha, "--", *rel_files], repo_root)
    added = Counter()
    if rc != 0:
        return added
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        add_s, _, path_s = parts[0], parts[1], parts[2]
        if add_s.isdigit():
            added[path_s.replace("\\", "/")] += int(add_s)
    return added


def _blame_survival(repo_root, rel_file, window_shas, ai_keys=None):
    """Return (total_lines_in_head, lines_blamed_to_window_shas, ai_lines_blamed_to_window_shas)
    for `rel_file` at HEAD. A line counts as AI-written when its normalized text matches a
    line the agent wrote in this episode."""
    rc, out = _run_git(["blame", "--line-porcelain", "HEAD", "--", rel_file], repo_root, timeout=10)
    if rc != 0 or not out:
        return 0, 0, 0
    total = 0
    surviving = 0
    ai_surviving = 0
    cur_in_window = False
    for line in out.splitlines():
        # Porcelain header lines begin with 40-char SHA followed by orig_line final_line [group_lines]
        if len(line) >= 42 and line[40] == " " and all(c in "0123456789abcdef" for c in line[:40]):
            total += 1
            cur_in_window = line[:40] in window_shas
            if cur_in_window:
                surviving += 1
        elif line.startswith("\t"):
            if cur_in_window and ai_keys:
                k = _ai_line_key(line[1:])
                if k and k in ai_keys:
                    ai_surviving += 1
    return total, surviving, ai_surviving


def _commit_ai_lines(repo_root, sha, rel_files, ai_keys_by_rel):
    """Count lines added in commit `sha` whose text matches a line the agent wrote."""
    rc, out = _run_git(["show", "-U0", "--no-color", "--format=", sha, "--", *rel_files], repo_root)
    hits = Counter()
    if rc != 0:
        return hits
    cur = None
    for line in out.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip()
            cur = path[2:] if path.startswith("b/") else None
            continue
        if cur and line.startswith("+"):
            k = _ai_line_key(line[1:])
            if k and k in ai_keys_by_rel.get(cur, ()):
                hits[cur] += 1
    return hits


_GIT_AI_DEFAULTS = {
    "ai_lines_committed": 0,
    "ai_lines_surviving_in_head": 0,
    "ai_line_survival_rate": None,
    "ai_share_of_committed_lines": None,
    "survival_mature": False,
}


def compute_git_survival(episode_record, internal, explicit_repo_root=None,
                         commit_window_hours=DEFAULT_COMMIT_WINDOW_HOURS, now_dt=None,
                         survival_min_age_days=SURVIVAL_MIN_AGE_DAYS):
    """Join one episode's edited files & timestamps against local git history + HEAD blame.

    Two survival numbers come out:
      - line_survival_rate: every line added to the edited files by commits in the window
        (includes lines a human or another session wrote in those commits).
      - ai_line_survival_rate: only lines whose text matches what the agent wrote in this
        episode. This is the one that means "the AI's code survived".
    survival_mature is True once the episode is at least `survival_min_age_days` old; a
    survival rate measured the same day the code was written is ~100% by construction."""
    out = _compute_git_survival(episode_record, internal, explicit_repo_root,
                                commit_window_hours, now_dt)
    merged = dict(_GIT_AI_DEFAULTS)
    merged.update(out)
    age = merged.get("age_days")
    merged["survival_mature"] = bool(age is not None and age >= survival_min_age_days)
    return merged


def _compute_git_survival(episode_record, internal, explicit_repo_root=None,
                          commit_window_hours=DEFAULT_COMMIT_WINDOW_HOURS, now_dt=None):
    now_dt = now_dt or _now_utc()
    raw_files = internal.get("edited_raw_files") or {}
    if not raw_files:
        return {
            "git_status": "no_edits",
            "git_repo": None,
            "matched_commits": 0,
            "committed_files": 0,
            "commit_file_ratio": None,
            "lines_committed_in_window": 0,
            "lines_surviving_in_head": 0,
            "line_survival_rate": None,
            "subsequent_commits_on_files": 0,
            "age_days": None,
        }

    repo_root = _resolve_git_root(internal.get("cwd_raw"), raw_files, explicit_repo_root=explicit_repo_root)
    if not repo_root:
        return {
            "git_status": "no_repo_on_disk",
            "git_repo": None,
            "matched_commits": 0,
            "committed_files": 0,
            "commit_file_ratio": None,
            "lines_committed_in_window": 0,
            "lines_surviving_in_head": 0,
            "line_survival_rate": None,
            "subsequent_commits_on_files": 0,
            "age_days": None,
        }

    rel_files = []
    ai_keys_by_rel = {}
    raw_ai_keys = internal.get("ai_line_keys") or {}
    for nf, rf in raw_files.items():
        rel = _to_repo_rel(rf, repo_root, internal.get("cwd_raw"))
        if rel and rel not in rel_files:
            rel_files.append(rel)
        if rel:
            ai_keys_by_rel.setdefault(rel, set()).update(raw_ai_keys.get(nf) or ())

    repo_name = os.path.basename(repo_root)
    start_dt = internal.get("start_dt")
    end_dt = internal.get("end_dt") or start_dt
    if not rel_files or start_dt is None:
        return {
            "git_status": "insufficient_metadata",
            "git_repo": repo_name,
            "matched_commits": 0,
            "committed_files": 0,
            "commit_file_ratio": None,
            "lines_committed_in_window": 0,
            "lines_surviving_in_head": 0,
            "line_survival_rate": None,
            "subsequent_commits_on_files": 0,
            "age_days": None,
        }

    since_epoch = int(start_dt.timestamp()) - 60
    until_epoch = int(end_dt.timestamp() + commit_window_hours * 3600.0)
    rc, log_out = _run_git(
        ["log", f"--since=@{since_epoch}", f"--until=@{until_epoch}", "--format=%H\t%ct", "--", *rel_files],
        repo_root,
    )
    if rc != 0:
        return {
            "git_status": "git_error",
            "git_repo": repo_name,
            "matched_commits": 0,
            "committed_files": 0,
            "commit_file_ratio": None,
            "lines_committed_in_window": 0,
            "lines_surviving_in_head": 0,
            "line_survival_rate": None,
            "subsequent_commits_on_files": 0,
            "age_days": None,
        }

    window_shas = set()
    for line in log_out.splitlines():
        parts = line.split("\t")
        if parts and len(parts[0]) == 40:
            window_shas.add(parts[0])

    age_days = round(max(0.0, (now_dt - end_dt).total_seconds()) / 86400.0, 2)

    if not window_shas:
        return {
            "git_status": "no_commits_in_window",
            "git_repo": repo_name,
            "matched_commits": 0,
            "committed_files": 0,
            "commit_file_ratio": 0.0,
            "lines_committed_in_window": 0,
            "lines_surviving_in_head": 0,
            "line_survival_rate": None,
            "subsequent_commits_on_files": 0,
            "age_days": age_days,
        }

    # Sum lines committed per file in the window & check subsequent commits after window
    committed_per_file = Counter()
    ai_committed_per_file = Counter()
    for sha in window_shas:
        committed_per_file.update(_commit_added_lines(repo_root, sha, rel_files))
        if any(ai_keys_by_rel.values()):
            ai_committed_per_file.update(_commit_ai_lines(repo_root, sha, rel_files, ai_keys_by_rel))

    rc_after, after_out = _run_git(
        ["log", f"--since=@{until_epoch + 1}", "--format=%H", "--", *rel_files],
        repo_root,
    )
    after_shas = [s for s in after_out.splitlines() if len(s.strip()) == 40] if rc_after == 0 else []

    committed_files = [f for f, cnt in committed_per_file.items() if cnt > 0]
    total_committed_lines = sum(committed_per_file.values())

    # Blame HEAD for each committed file (handles missing/deleted files as 0 surviving lines)
    rc_head_files, head_ls = _run_git(["ls-tree", "-r", "--name-only", "HEAD", "--", *rel_files], repo_root)
    head_existing = set(head_ls.splitlines()) if rc_head_files == 0 else set()

    surviving_lines = 0
    ai_surviving_lines = 0
    for rf in committed_files:
        if rf in head_existing:
            _, surv, ai_surv = _blame_survival(repo_root, rf, window_shas, ai_keys_by_rel.get(rf))
            # Cap per-file surviving lines to lines added in window (handles multi-commit overlap)
            surviving_lines += min(surv, committed_per_file[rf])
            ai_surviving_lines += min(ai_surv, ai_committed_per_file[rf])
    ai_committed = sum(ai_committed_per_file.values())

    denom_files = max(1, len(rel_files))
    survival_rate = (
        round(min(1.0, surviving_lines / total_committed_lines), 4)
        if total_committed_lines > 0 else None
    )

    return {
        "git_status": "matched",
        "git_repo": repo_name,
        "matched_commits": len(window_shas),
        "committed_files": len(committed_files),
        "commit_file_ratio": round(min(1.0, len(committed_files) / denom_files), 4),
        "lines_committed_in_window": total_committed_lines,
        "lines_surviving_in_head": surviving_lines,
        "line_survival_rate": survival_rate,
        "subsequent_commits_on_files": len(after_shas),
        "age_days": age_days,
        "ai_lines_committed": ai_committed,
        "ai_lines_surviving_in_head": ai_surviving_lines,
        "ai_line_survival_rate": (
            round(min(1.0, ai_surviving_lines / ai_committed), 4) if ai_committed > 0 else None
        ),
        "ai_share_of_committed_lines": (
            round(min(1.0, ai_committed / total_committed_lines), 4) if total_committed_lines > 0 else None
        ),
    }


# --------------------------------------------------------------------------- #
# Full Extraction Pipeline
# --------------------------------------------------------------------------- #

def build_benchmark_extract(
    source="auto",
    explicit_path=None,
    repo_root=None,
    use_git=True,
    redact_text=False,
    anonymize=False,
    anonymize_salt=None,
    episode_gap_seconds=DEFAULT_EPISODE_GAP_SECONDS,
    commit_window_hours=DEFAULT_COMMIT_WINDOW_HOURS,
    now_dt=None,
    survival_min_age_days=SURVIVAL_MIN_AGE_DAYS,
):
    """Run Step 1 extraction and return the structured benchmark extract dict."""
    raw_sessions = extract_raw_sessions(source=source, explicit_path=explicit_path)
    anon = _Anonymizer(salt=anonymize_salt) if anonymize else None
    episodes_out = []
    sessions_out = []
    tool_outcomes_out = []

    for sess in raw_sessions:
        ep_chunks = _segment_events_into_episodes(sess["events"], episode_gap_seconds=episode_gap_seconds)
        sess_ep_ids = []
        sess_verify_att = sess_verify_pass = sess_verify_fail = 0
        sess_edits = sess_writes = 0
        sess_edit_added = sess_edit_removed = sess_write_added = 0
        sess_lines_added = sess_lines_removed = 0
        sess_review_s = sess_agent_s = 0.0

        for idx, ep_events in enumerate(ep_chunks, start=1):
            ep_rec, ep_outcomes, internal = _summarize_episode(
                sess, idx, ep_events, redact_text=(redact_text or anonymize), anonymizer=anon
            )
            if use_git:
                git_info = compute_git_survival(
                    ep_rec, internal, explicit_repo_root=repo_root,
                    commit_window_hours=commit_window_hours, now_dt=now_dt,
                    survival_min_age_days=survival_min_age_days,
                )
            else:
                git_info = {
                    "git_status": "skipped", "git_repo": None, "matched_commits": 0,
                    "committed_files": 0, "commit_file_ratio": None,
                    "lines_committed_in_window": 0, "lines_surviving_in_head": 0,
                    "line_survival_rate": None, "subsequent_commits_on_files": 0,
                    "age_days": None,
                }
                git_info.update(_GIT_AI_DEFAULTS)
            if anon and git_info.get("git_repo"):
                git_info = dict(git_info, git_repo=anon.repo(git_info["git_repo"]))
            if anon:
                # Exact timestamps let anyone line an episode up with public commit times
                # (and so re-identify the repo). Share-safe exports keep the day only.
                ep_rec["start_ts"] = (ep_rec.get("start_ts") or "")[:10] or None
                ep_rec["end_ts"] = (ep_rec.get("end_ts") or "")[:10] or None
                if git_info.get("age_days") is not None:
                    git_info = dict(git_info, age_days=int(git_info["age_days"]))
            ep_rec["git"] = git_info
            episodes_out.append(ep_rec)
            tool_outcomes_out.extend(ep_outcomes)
            sess_ep_ids.append(ep_rec["episode_id"])

            sess_verify_att += ep_rec["verify_attempts"]
            sess_verify_pass += ep_rec["verify_passes"]
            sess_verify_fail += ep_rec["verify_failures"]
            sess_edits += ep_rec["edit_events"]
            sess_writes += ep_rec["write_events"]
            sess_edit_added += ep_rec["edit_lines_added"]
            sess_edit_removed += ep_rec["edit_lines_removed"]
            sess_write_added += ep_rec["write_lines_added"]
            sess_lines_added += ep_rec["lines_added"]
            sess_lines_removed += ep_rec["lines_removed"]
            sess_review_s += ep_rec["human_review_seconds"]
            sess_agent_s += ep_rec["agent_work_seconds"]

        clean_proj = _clean_project_name(sess["project"])
        sessions_out.append({
            "session_id": anon.session(sess["session_id"]) if anon else sess["session_id"],
            "source": sess["source"],
            "project": anon.project(clean_proj) if anon else clean_proj,
            "models": sess["models"],
            "tokens": sess["tokens"],
            "signals": sess["signals"],
            "episode_count": len(sess_ep_ids),
            "episode_ids": sess_ep_ids,
            "verify_attempts": sess_verify_att,
            "verify_passes": sess_verify_pass,
            "verify_failures": sess_verify_fail,
            "edit_events": sess_edits,
            "write_events": sess_writes,
            "total_edits": sess_edits + sess_writes,
            "edit_lines_added": sess_edit_added,
            "edit_lines_removed": sess_edit_removed,
            "write_lines_added": sess_write_added,
            "lines_added": sess_lines_added,
            "lines_removed": sess_lines_removed,
            "agent_work_seconds": round(sess_agent_s, 2),
            "human_review_seconds": round(sess_review_s, 2),
        })

    # Top-level corpus summary
    sources_seen = sorted({s["source"] for s in sessions_out})
    total_verify_att = sum(e["verify_attempts"] for e in episodes_out)
    total_verify_pass = sum(e["verify_passes"] for e in episodes_out)
    total_verify_fail = sum(e["verify_failures"] for e in episodes_out)
    matched_git_eps = [e for e in episodes_out if (e.get("git") or {}).get("git_status") == "matched"]
    surv_rates = [
        e["git"]["line_survival_rate"] for e in matched_git_eps
        if e["git"].get("line_survival_rate") is not None
    ]
    ai_surv_mature = [
        e["git"]["ai_line_survival_rate"] for e in matched_git_eps
        if e["git"].get("ai_line_survival_rate") is not None and e["git"].get("survival_mature")
    ]
    total_tokens = Counter()
    for s in sessions_out:
        total_tokens.update(s["tokens"])

    track_counts = Counter(e["work_track"] for e in episodes_out)
    tier_counts = Counter(e["complexity_tier"] for e in episodes_out)

    summary = {
        "sources": sources_seen,
        "sessions": len(sessions_out),
        "episodes": len(episodes_out),
        "work_track_counts": dict(track_counts),
        "complexity_counts": dict(tier_counts),
        "prompts": sum(e["prompt_count"] for e in episodes_out),
        "edit_events": sum(e["edit_events"] for e in episodes_out),
        "write_events": sum(e["write_events"] for e in episodes_out),
        "total_edits": sum(e["total_edits"] for e in episodes_out),
        "edit_lines_added": sum(e["edit_lines_added"] for e in episodes_out),
        "edit_lines_removed": sum(e["edit_lines_removed"] for e in episodes_out),
        "write_lines_added": sum(e["write_lines_added"] for e in episodes_out),
        "lines_added": sum(e["lines_added"] for e in episodes_out),
        "lines_removed": sum(e["lines_removed"] for e in episodes_out),
        "thrash_files_total": sum(e["thrash_files_count"] for e in episodes_out),
        "self_reverts_total": sum(e["self_reverts"] for e in episodes_out),
        "verify_attempts": total_verify_att,
        "verify_passes": total_verify_pass,
        "verify_failures": total_verify_fail,
        "verify_pass_rate": (
            round(total_verify_pass / (total_verify_pass + total_verify_fail), 4)
            if (total_verify_pass + total_verify_fail) else None
        ),
        "tests_passed_total": sum(e["tests_passed"] for e in episodes_out),
        "tests_failed_total": sum(e["tests_failed"] for e in episodes_out),
        "ended_with_verify_pass_episodes": sum(1 for e in episodes_out if e["ended_with_verify_pass"]),
        "ended_with_verify_fail_episodes": sum(1 for e in episodes_out if e["ended_with_verify_fail"]),
        "ended_with_unverified_edits_episodes": sum(1 for e in episodes_out if e["ended_with_unverified_edits"]),
        "first_pass_clean_episodes": sum(1 for e in episodes_out if e["first_pass_clean"]),
        "ended_cleanly_episodes": sum(1 for e in episodes_out if e["ended_cleanly"]),
        "fast_rubber_stamps_total": sum(e["fast_rubber_stamps"] for e in episodes_out),
        "tokens": dict(total_tokens),
        "git_matched_episodes": len(matched_git_eps),
        "git_mean_line_survival_rate": round(sum(surv_rates) / len(surv_rates), 4) if surv_rates else None,
        "git_survival_min_age_days": survival_min_age_days,
        "git_ai_survival_mature_episodes": len(ai_surv_mature),
        "git_mean_ai_line_survival_rate_mature": (
            round(sum(ai_surv_mature) / len(ai_surv_mature), 4) if ai_surv_mature else None
        ),
        "anonymized": bool(anonymize),
    }

    return {
        "schema": SCHEMA_VERSION,
        "extracted_at": (_iso_utc(now_dt or _now_utc())[:10] if anonymize else _iso_utc(now_dt or _now_utc())),
        "summary": summary,
        "sessions": sessions_out,
        "episodes": episodes_out,
        "tool_outcomes": tool_outcomes_out,
    }


def _flatten_episode_for_jsonl(ep):
    """Flatten nested git metrics so each JSONL row loads cleanly into DuckDB / Parquet."""
    row = dict(ep)
    git = row.pop("git", None) or {}
    for k, v in git.items():
        row[k] = v
    return row


def main(argv=None):
    insight._configure_stdio()
    p = argparse.ArgumentParser(
        description="Extract outcome-aware benchmark episodes (exit codes, churn, latency, tokens, git survival)."
    )
    p.add_argument("path", nargs="?", default=None, help="Optional transcript file or directory")
    p.add_argument(
        "--source", default="auto",
        choices=["auto", "all", *insight.ADAPTERS.keys()],
        help="Transcript source to scan (default: auto; use 'all' for all tools)",
    )
    p.add_argument("--repo", default=None, help="Explicit git repository root for survival lookup")
    p.add_argument("--no-git", action="store_true", help="Skip local git log / blame survival checks")
    p.add_argument("--redact-text", action="store_true", help="Omit prompt_previews from output for privacy")
    p.add_argument(
        "--anonymize", action="store_true",
        help="Share-safe export: hash project/session/repo/file names, drop prompt_previews & shell commands",
    )
    p.add_argument("--episode-gap-min", type=float, default=15.0, help="Idle gap (minutes) to split episodes")
    p.add_argument("--commit-window-hours", type=float, default=24.0, help="Hours after episode to match commits")
    p.add_argument(
        "--survival-min-age-days", type=float, default=SURVIVAL_MIN_AGE_DAYS,
        help="Only episodes at least this old count toward the headline AI-line survival rate",
    )
    p.add_argument("--out", default=None, help="Write full structured JSON extract to path")
    p.add_argument("--episodes-jsonl", default=None, help="Write flat NDJSON/JSONL episode table for DuckDB/Parquet")
    p.add_argument("--json", action="store_true", help="Emit full JSON bundle to stdout")
    p.add_argument("--quiet", action="store_true", help="Suppress human summary on stdout")
    args = p.parse_args(argv)

    bundle = build_benchmark_extract(
        source=args.source,
        explicit_path=args.path,
        repo_root=args.repo,
        use_git=(not args.no_git),
        redact_text=(args.redact_text or args.anonymize),
        anonymize=args.anonymize,
        episode_gap_seconds=max(60.0, args.episode_gap_min * 60.0),
        commit_window_hours=max(0.5, args.commit_window_hours),
        survival_min_age_days=max(0.0, args.survival_min_age_days),
    )

    if args.out:
        out_dir = os.path.dirname(os.path.abspath(args.out))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(bundle, fh, indent=2)

    if args.episodes_jsonl:
        jdir = os.path.dirname(os.path.abspath(args.episodes_jsonl))
        if jdir:
            os.makedirs(jdir, exist_ok=True)
        with open(args.episodes_jsonl, "w", encoding="utf-8") as fh:
            for ep in bundle["episodes"]:
                fh.write(json.dumps(_flatten_episode_for_jsonl(ep)) + "\n")

    if args.json:
        print(json.dumps(bundle, indent=2))
        return 0

    if not args.quiet:
        sm = bundle["summary"]
        if sm["episodes"] == 0:
            print("No coding-agent transcripts found for extraction.")
            return 0
        print(
            f"\n  Extracted {sm['episodes']} episodes across {sm['sessions']} sessions "
            f"({', '.join(sm['sources'])})."
        )
        wt = sm.get("work_track_counts") or {}
        print(
            f"  Work tracks: {wt.get('build_code', 0)} build/code · "
            f"{wt.get('create_knowledge', 0)} create/knowledge · "
            f"{wt.get('explore_personal', 0)} explore/personal"
        )
        vp = f"{sm['verify_passes']}/{sm['verify_attempts']}" if sm["verify_attempts"] else "0/0"
        print(
            f"  Verify outcomes: {vp} passed "
            f"(tests passed: {sm['tests_passed_total']}, failed: {sm['tests_failed_total']})"
        )
        print(
            f"  Edits & writes: +{sm['edit_lines_added']}/-{sm['edit_lines_removed']} lines across {sm['edit_events']} edits; "
            f"+{sm['write_lines_added']} lines across {sm['write_events']} file writes "
            f"(thrash files: {sm['thrash_files_total']}, self-reverts: {sm['self_reverts_total']})"
        )
        if sm["git_matched_episodes"]:
            surv = f"{sm['git_mean_line_survival_rate']*100:.1f}%" if sm["git_mean_line_survival_rate"] is not None else "n/a"
            print(
                f"  Git ground truth: {sm['git_matched_episodes']} episodes matched "
                f"(all lines in matched commits still in HEAD: {surv})"
            )
        if sm.get("git_ai_survival_mature_episodes"):
            print(
                f"  AI-written lines still in HEAD after >= {sm['git_survival_min_age_days']:g} days: "
                f"{sm['git_mean_ai_line_survival_rate_mature']*100:.1f}% "
                f"(n={sm['git_ai_survival_mature_episodes']} episodes)"
            )
        if args.out:
            print(f"  JSON bundle: {args.out}")
        if args.episodes_jsonl:
            print(f"  Episodes JSONL: {args.episodes_jsonl}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
