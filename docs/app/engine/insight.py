#!/usr/bin/env python3
"""
AI Fluency v2 — one-command, zero-install analyzer of how skillfully you build with AI.

    python3 insight.py

Reads your local Claude Code transcripts (~/.claude/projects/**/*.jsonl),
estimates how skillfully you drive an AI coding agent, and writes a single
self-contained HTML report (./ai_fluency_report.html) that opens in your browser.

Design principles (see README "Methodology"):
  * It measures SKILL, not activity. Every score input is a per-prompt or
    per-opportunity RATE pushed through a saturating curve, so using the agent
    MORE can never raise your score — only using it BETTER can.
  * It only looks at YOUR real typed prompts and Claude's real tool actions.
    Tool-results, subagent turns, slash-command stubs, injected system text and
    pasted walls of text are filtered out before anything is scored.
  * Every number is auditable: baselines are recomputed from your corpus at
    runtime, formulas are documented, and thin signals are flagged "low data"
    and pulled toward a neutral 50 instead of faking confidence.

Pure Python standard library — no pip, no Ollama, no API key. One command runs the
whole pass: de-contaminate and scrub your transcripts, score them, and (as
`/ai-fluency` in Claude Code) write a Sonnet+Opus skill map grounded in the AI
Fluency framework on top. The only thing it writes is
the HTML report and a local copy of your transcripts in an archive
(~/.claude/insight-archive) so history survives Claude Code's 30-day cleanup —
pass --no-archive to skip that and read your transcripts without copying them.
"""

import argparse
import base64
import glob
import hashlib
import html
import json
import math
import os
import re
import functools
import shlex
import shutil
import sqlite3
import statistics
import sys
import tempfile
import urllib.parse
import webbrowser
from collections import Counter, defaultdict
from datetime import datetime, timezone

# --------------------------------------------------------------------------- #
# Constants & tunables (documented; shown in the report's methodology appendix)
# --------------------------------------------------------------------------- #

DEFAULT_DIRS = ["~/.claude/projects", "~/.claude/sessions"]

# Claude Code deletes transcripts older than its `cleanupPeriodDays` setting (default 30),
# so by default only ~30 days of history is ever on disk. We mirror each run's transcripts
# into this persistent archive so history accumulates indefinitely and survives the cleanup.
# Keep this on a PRIVATE, per-person path. A single archive folder shared between different
# people or computers (e.g. a synced team Dropbox) merges everyone's transcripts into one
# analysis — so each person must point --archive at their own location, not a shared one.
DEFAULT_ARCHIVE_DIR = "~/.claude/insight-archive"

GAP_CAP_SECONDS = 300          # idle gaps longer than this are NOT counted as active time
MAX_HUMAN_PROMPT_CHARS = 6000  # anything longer is treated as a paste/injection, not a typed prompt
PROVISIONAL_MIN_PROMPTS = 30   # below this the headline score is shown as a hedged range

EDIT_TOOLS = {"edit", "write", "multiedit", "notebookedit"}
READ_TOOLS = {"read", "grep", "glob"}

# Text that marks a "user"-role record as injected/system rather than typed by the human.
INJECTION_MARKERS = (
    "<task-notification>", "<command-name>", "<command-message>", "<command-args>",
    "<local-command-caveat>", "<local-command-stdout>", "<system-reminder>",
    "<bash-input>", "<bash-stdout>", "caveat: the messages below",
    "[request interrupted", "base directory for this skill", "<user-prompt-submit-hook>",
    "<user-memory-input>", "this session is being continued",
)

# Subagent system prompts get stored as plain user-role text with no other marker.
# They almost always open with "You are <role>…". This catches the back-door inflation.
_INJECTED_HEAD = re.compile(
    r"^\s*(you are\b|<[a-z][\w-]*>|base directory for this skill)", re.I
)

# Broad, project-extensible verification matcher (matched against real Bash commands).
VERIFY_RE = re.compile(
    r"\b("
    r"pytest|unittest|jest|vitest|mocha|go test|cargo (test|build|check)|"
    r"npm (run )?(test|build|lint)|yarn (test|build|lint)|pnpm (test|build|lint)|"
    r"ruff|eslint|flake8|mypy|tsc\b|make (test|lint|build|check)|playwright|"
    r"phpunit|pest\b|phpstan|psalm|php\s+-l\b|php\s+\S+\.php|php\s+artisan\s+test|"
    r"composer\s+(?:run-script\s+)?(?:test|lint|check|analyse|phpstan)|"
    r"python\d? -m \w|\.venv/bin/python|lsof -ti|curl .*(localhost|127\.0\.0\.1)|"
    r"docker compose|docker-compose|"
    r"docker\s+(?:run|exec)\b.*\b(?:php|phpunit|pytest|python\d?|node|npm|yarn|pnpm|go|cargo|rspec|bundle|sh|bash|test|lint|check)\b|"
    r"pre-commit"
    r")",
    re.I,
)
# Clean-teardown of a live system (small bonus, folded into Verification).
TEARDOWN_RE = re.compile(r"(lsof -ti.*kill|pkill|kill -9|docker compose down|docker-compose down)", re.I)
# Verification cues inside a human prompt (used to score and highlight high-craft prompts).
_VERIFY_PROMPT_RE = re.compile(
    r"\b(run it|does it work|did it work|run (the )?(tests?|suite|build|lint|checks?)|"
    r"verify|confirm|make sure .* pass|check (it|that)|show me the output|paste the output|"
    r"before (you )?finish|"
    r"corre\s+(?:los\s+)?tests?|ejecuta\s+(?:las?\s+)?pruebas?|verifica|confirma|pru[eé]balo|comprueba|"
    r"rode\s+os\s+testes)\b",
    re.I,
)
# Conservative recognizer for user-supplied verification evidence pasted after running locally.
_VERIFY_EVIDENCE_RE = re.compile(
    r"\b(\d+\s+(?:passed|passing|failed|failing|tests?\s+passed|assertions?|pasaron|fallaron|aprobados?|passaram|falharam)|"
    r"all\s+tests?\s+pass(?:ed|ing)?|0\s+failed|0\s+errors?|0\s+failures?|"
    r"here(?:'s| is)\s+the\s+(?:output|response|result|log)|"
    r"ya\s+lo\s+(?:corr[ií]|prob[eé]|ejecut[eé]|test[eé])|pas[oó]\s+todo|corri[oó]\s+bien|funcion[oó]\s+bien|"
    r"rodou\s+e\s+passou|passou\s+tudo)\b",
    re.I,
)

# Direction (prompt-quality) cues.
ARTIFACT_RE = re.compile(
    r"([\w./\-]+\.(py|js|ts|tsx|jsx|html|css|md|json|sh|ya?ml|toml|rs|go|java|cpp|c|rb|sql|php))"
    r"|((?:/[\w.\-]+){2,})"        # multi-segment paths (not bare /word or </tag>)
    r"|(`[^`]+`)"                  # inline code / quoted token
    r"|(\b\w+\(\))",               # function() reference
    re.I,
)
CONSTRAINT_CUE = re.compile(
    r"\b(only|must|should|shouldn't|don't|do not|never|always|keep|ensure|instead of|"
    r"at most|at least|exactly|without|except|make sure|no more than|leave .* as is|"
    r"s[oó]lo(?!\s+(?:una\s+(?:duda|pregunta|cosa)|quiero\s+saber|para\s+saber|por\s+curiosidad|un\s+(?:momento|segundo)|dime)\b)|"
    r"solamente|[uú]nicamente|debe[ns]?|deber[ií]a[ns]?|"
    r"no\s+(?:toques?|tocar|rompas?|romper|cambies?|cambiar|modifiques?|modificar|borres?|borrar|elimines?|eliminar|uses?|usar|agregues?|agregar|hagas?|hacer|se\s+rompa)|"
    r"nunca|jam[aá]s|siempre|mant[eé]n|mantener|aseg[uú]rate|en\s+vez\s+de|en\s+lugar\s+de|"
    r"como\s+m[aá]ximo|al\s+menos|exactamente|"
    r"sin\s+(?:tocar|romper|cambiar|modificar|afectar|borrar|eliminar)|excepto|salvo|con\s+cuidado|"
    r"apenas|somente|deve[m]?|n[aã]o\s+(?:toque|mexa|quebre|altere|mude|remova|apague|use)|"
    r"garanta|certifique-se|no\s+m[aá]ximo|pelo\s+menos|sem\s+(?:tocar|quebrar|alterar|mudar))\b", re.I,
)
_DIRECTIVE_CONSTRAINT_RE = re.compile(
    r"\b(no\s+(?:toques?|tocar|rompas?|romper|cambies?|cambiar|modifiques?|modificar|borres?|borrar|elimines?|eliminar|se\s+rompa)|"
    r"aseg[uú]rate|n[aã]o\s+(?:toque|mexa|quebre|altere|mude|remova|apague)|garanta|certifique-se)\b",
    re.I,
)
INTENT_CUE = re.compile(
    r"\b(so that|because|the goal is|in order to|for the demo|for my|for the|so i can|so we can|"
    r"so it|i need|i want .* so|"
    r"para\s+que|el\s+objetivo\s+es|la\s+idea\s+es|con\s+el\s+fin\s+de|"
    r"para\s+(?:evitar|prevenir|poder|la\s+demo|el\s+deploy)|"
    r"as[ií]\s+(?:puedo|podemos|se\s+evita|no\s+se)|necesito\s+(?:que|un|una)|quiero\s+.*\s+para|"
    r"o\s+objetivo\s+[eé]|a\s+ideia\s+[eé]|para\s+evitar|preciso\s+que)\b", re.I,
)
_CAUSAL_PORQUE_RE = re.compile(r"\bporque\b", re.I)
_QUESTION_PORQUE_RE = re.compile(
    r"(?:^\s*¿|\?\s*$|\b(?:recu[eé]rdame|dime|expl[ií]came|sabes|por\s+qu[eé])\b.*\bporque\b)",
    re.I,
)
ACTION_VERB = re.compile(
    r"\b(add|create|build|make|implement|write|fix|change|update|refactor|remove|delete|run|"
    r"generate|set up|setup|install|deploy|edit|rename|move|clean|stitch|speed up|merge|split|"
    r"haz|hacer|crea|crear|agrega|agregar|a[nñ]ade|a[nñ]adir|implementa|implementar|escribe|escribir|"
    r"arregla|arreglar|corrige|corregir|cambia|cambiar|actualiza|actualizar|refactoriza|refactorizar|"
    r"elimina|eliminar|borra|borrar|quita|quitar|ejecuta|ejecutar|corre|correr|genera|generar|"
    r"configura|configurar|instala|instalar|despliega|desplegar|edita|editar|renombra|renombrar|"
    r"mueve|mover|limpia|limpiar|mergea|mergear|fusiona|fusionar|divide|dividir|revisa|revisar|"
    r"fa[cç]a|fazer|cria|criar|adiciona|adicionar|atualize|atualizar|remova|remover|exclua|excluir|"
    r"rode|rodar|conserta|consertar|corrija)\b", re.I,
)

# Iteration cues.
CORRECTION_CUE = re.compile(
    r"(?:^\s*no(?:\s*[,.!:\-]|\s+(?:that|it|this|eso|es|era|funciona|sirve|as[ií])\b|\s*$))|"
    r"\b(nope|wrong|not quite|that's not|thats not|actually|instead|revert|undo|redo|try again|"
    r"too (aggressive|agressive|much|many|slow|fast|big|small)|still (broken|failing|wrong|not)|"
    r"doesn't work|does not work|not working|"
    r"incorrecto|est[aá]\s+mal|no\s+funciona|sigue\s+(?:fallando|roto|mal|sin\s+funcionar)|"
    r"revierte|deshaz|intenta\s+de\s+nuevo|otra\s+vez|"
    r"errado|n[aã]o\s+funciona|continua\s+(?:falhando|quebrado)|reverta|desfa[cç]a)\b", re.I,
)
PRAISE_CUE = re.compile(
    r"\b(great|perfect|love it|nice|awesome|excellent|beautiful|exactly|"
    r"genial|perfecto|excelente|buen[ií]simo|me\s+encanta|exacto|perfeito|[oó]timo)\b", re.I,
)
CORRECTION_RATE_CEILING = 0.35   # a "high" correction rate; lower is better

# Delegation / planning tool signals.
DELEGATION_TOOLS = {"agent", "task", "workflow", "exitplanmode", "enterplanmode", "browser_subagent"}
# Tools that check work by looking at the running result (a browser or screenshot), counted as a
# check when they follow an edit. De-namespaced names, so MCP browser tools match too.
BROWSER_CHECK_RE = re.compile(
    r"^(browser_subagent|playwright\w*|browser_(take_)?screenshot|browser_snapshot|"
    r"take_screenshot|preview_(screenshot|snapshot))$", re.I)

# What an Antigravity browser_subagent task says when it is checking the running result.
_BROWSER_CHECK_TASK_RE = re.compile(
    r"localhost|127\.0\.0\.1|0\.0\.0\.0|file://|\bpreview\b|\bverif|\bcheck|\btest|screenshot", re.I)

# Dimension weights (sum to 1.0).
WEIGHTS = {
    "Direction": 0.24,
    "Verification": 0.22,
    "Context": 0.22,
    "Iteration": 0.18,
    "Toolcraft": 0.14,
}
# Opportunity-count targets for per-dimension confidence shrinkage.
TARGET_N = {"Direction": 60, "Verification": 15, "Context": 25, "Iteration": 12, "Toolcraft": 40}

# User-facing labels. "Direction" is shown as "Briefing" so it never collides with the
# "Director" archetype (the dimension measures how well you brief; the archetype, that
# you delegate — different things).
DISPLAY_NAMES = {"Direction": "Briefing", "Verification": "Verification",
                 "Context": "Context-setting", "Iteration": "Iteration", "Toolcraft": "Toolcraft"}

def disp(name):
    return DISPLAY_NAMES.get(name, name)

# Teacher content for each skill (kind, plain-English, with before/after examples and a
# weekly practice). Used to make the report explain what to improve and exactly how.
SKILL_TEACH = {
    "Direction": {
        "what_it_is": "Telling the agent what you want and giving it something to aim at: a goal plus a file, a constraint, or a way to know it worked.",
        "why_it_matters": "When your goal and your limits are clear up front, the agent gets it right the first time instead of guessing and pulling you into rounds of fixes.",
        "how_to_improve": "Before you hit enter, add one anchor to your goal: the file to touch, a rule it must not break, or a 'done when…' line. One line is plenty.",
        "examples": [
            {"before": "fix the login bug", "after": "Users stay logged out after a correct password on Safari. The check lives in src/auth/session.ts. Fix it so a valid login sets the session cookie, and keep the current tests green."},
            {"before": "add caching to the API", "after": "Cache GET /products responses in api/products.py for 60s to ease DB load on repeat reads. Don't cache authed requests, and add a test that a second call within 60s skips the DB."},
        ],
        "practice": "Before sending a prompt, add one anchor to your goal: a file path, a constraint, or a 'done when…' line.",
        "good_looks_like": "Every request says what you want plus where to work or how success is judged, so the agent acts instead of guessing.",
    },
    "Verification": {
        "what_it_is": "Having the agent prove its own work — run the tests, build, lint, or launch the app — before it tells you it's done.",
        "why_it_matters": "Code that looks right but was never run is where most AI bugs hide; checking it turns “probably works” into “I watched it work.”",
        "how_to_improve": "In the same prompt that asks for the change, name the exact command that proves it (a test, build, lint, or curl) and tell the agent to run it and show you the output before stopping.",
        "examples": [
            {"before": "Fix the off-by-one in the pagination helper.", "after": "Fix the off-by-one in the pagination helper, then run `pytest tests/test_pagination.py -x` and paste the output. Don't call it fixed until that test passes."},
            {"before": "Add a /health endpoint to the FastAPI server.", "after": "Add a /health endpoint to the FastAPI server. Start it on port 8000, curl `localhost:8000/health`, and show me the response. Run `ruff check` too and confirm it's clean before you finish."},
        ],
        "practice": "Before you accept any change, ask: “How did you verify this? Run it and show me the output.”",
        "good_looks_like": "Every change ends with proof — a passing test, a green build, a real response — pasted back to you, not just a claim.",
    },
    "Context": {
        "what_it_is": "Pointing the agent at the real code — a file, a function, a line area — and having it read that before it changes anything.",
        "why_it_matters": "When the agent sees the actual current code first, its edits fit what's really there instead of a guess, so they apply cleanly the first time.",
        "how_to_improve": "Before any edit, name the exact file (and the function or area if you can) and tell the agent to read it first. Let it look before it leaps.",
        "examples": [
            {"before": "Add retry logic to the API client.", "after": "Read src/api/client.ts first, then add retry-with-backoff to the request() method. Show me the change before you apply it."},
            {"before": "Fix the timezone bug in the date formatter.", "after": "Open src/utils/date.ts and find formatDate(). Read how it handles timezones now, then fix the off-by-one so UTC inputs render in the user's local zone."},
        ],
        "practice": "Start your next edit request with “Read <file> first, then…” so the agent grounds itself before touching anything.",
        "good_looks_like": "Every edit lands on code the agent just read, so diffs apply cleanly with nothing broken around them.",
    },
    "Iteration": {
        "what_it_is": "When the agent goes the wrong way, steering it back with a precise correction — naming what broke and the rule to follow — instead of just “no” or “try again.”",
        "why_it_matters": "A precise correction lands the fix in one round; a vague “no” makes the agent guess again, and you burn turns while the code drifts further off.",
        "how_to_improve": "When a result is wrong, say three things in one message: the symptom you saw, the rule it broke, and what to do instead. Then let it run.",
        "examples": [
            {"before": "no that's not right, try again", "after": "The retry loop catches the exception but never re-raises after the last attempt, so failures look like successes. Re-raise the original error once retries run out, and keep the existing backoff."},
            {"before": "this is wrong, fix the test", "after": "The test passes because you mocked the function under test instead of the network call. Don't mock get_user — mock requests.get inside it, and assert it was called with the real URL."},
        ],
        "practice": "Before sending a correction, check it names both the symptom and the rule. If it only says “no,” add the missing half.",
        "good_looks_like": "One sharp correction — symptom, rule, and the fix — and the agent lands it on the next try.",
    },
    "Toolcraft": {
        "what_it_is": "Letting the agent use the right tool for each step — searching the code, running commands, starting the app, working in the background — instead of forcing everything through chat.",
        "why_it_matters": "The agent works faster and more reliably when it searches and runs things for real, rather than reasoning about the code from memory.",
        "how_to_improve": "Tell the agent which action to take first — search the codebase, run the suite, start the server — so it gathers facts and checks its work with the tool built for each step.",
        "examples": [
            {"before": "How does login work in this app?", "after": "Search the codebase for the login flow (grep for auth, session, login), read the files you find, then explain how a request goes from form submit to a logged-in session."},
            {"before": "Add a retry to the API client, and make sure the tests still pass.", "after": "Add retry-with-backoff to the API client. Then run the suite in the background; if anything fails, read the failure, fix it, and report back when it's green."},
        ],
        "practice": "Add one line to your next task telling the agent which action to take first: “search for…”, “run the tests”, or “start the server and check.”",
        "good_looks_like": "You hand off a whole job and the agent searches, edits, runs, and verifies on its own — each step using the tool made for it.",
    },
}

BANDS = [
    ("Operator", 0, 39, "You use the agent as fast hands. Prompts are short and underspecified, "
     "edits often happen without reading the file first, and changes are rarely verified. The "
     "fastest gains live right here: state a goal plus one constraint, and let the agent read "
     "before it edits."),
    ("Developing", 40, 54, "Real back-and-forth is emerging and one or two habits are solid. Some "
     "prompts carry a file path or a constraint; verification happens occasionally. The gap to the "
     "next level is consistency — doing the right thing by default, not just sometimes."),
    ("Proficient", 55, 69, "You drive the agent deliberately. Most prompts are specific, edits "
     "usually follow a read of the same file, and you verify more often than not. Solid, reliable "
     "AI-assisted engineering. Remaining gains are about altitude (saying why) and orchestration."),
    ("Advanced", 70, 84, "You orchestrate rather than operate. Prompts encode goals, constraints "
     "and acceptance criteria; reading precedes editing as a habit; verification is near-automatic; "
     "you use planning and delegation fluently. You brief the agent like a senior teammate."),
    ("Expert", 85, 100, "You treat the agent as a managed engineering system: consistently "
     "high-context prompts with explicit success criteria, disciplined read→edit→verify loops, "
     "deliberate delegation, and almost no wasted correction cycles."),
]

# Archetype axes and prototypes.
# The archetype describes YOUR DRIVING STYLE, so it is built only from signals you
# control and DISCOUNTS the habits Claude does on its own. Verification and Context
# (read-before-edit, running tests) are largely the agent's defaults, so they carry
# low "agency" weight; how you brief (Direction), correct (Iteration), reach for tools
# (Toolcraft) and hand off work (Delegation) carry full weight.
ARCHETYPE_AXES = ["Direction", "Verification", "Context", "Iteration", "Toolcraft", "Delegation"]
AGENCY = {"Direction": 1.0, "Verification": 0.35, "Context": 0.15,
          "Iteration": 1.0, "Toolcraft": 0.8, "Delegation": 1.0}

# Prototype vectors over ARCHETYPE_AXES (0-100). Delegation is the axis that separates
# a hands-off delegator from a hands-on builder. These are the five explicit, recognizable
# builder archetypes; the classifier picks the nearest one from your AGENCY-WEIGHTED vector.
PROTOTYPES = {
    "Autonomous Agent": {"emoji": "🤖", "vec": [58, 65, 62, 62, 85, 96],
        "blurb": "You delegate whole, end-to-end jobs and trust the agent to run them — you set the outcome and let Claude pick the steps."},
    "Architect":        {"emoji": "🏗️", "vec": [80, 66, 88, 65, 60, 48],
        "blurb": "You plan and explore before you build — you read and design first, so changes land on a clear structure."},
    "Debugger":         {"emoji": "🐛", "vec": [62, 88, 82, 85, 60, 28],
        "blurb": "You hunt problems methodically — read to diagnose, change, verify, and repeat until it's truly fixed."},
    "Collaborator":     {"emoji": "🤝", "vec": [66, 62, 66, 80, 55, 38],
        "blurb": "You work with the agent like a teammate — ask for options, give feedback, and steer toward alignment."},
    "Sprinter":         {"emoji": "⚡", "vec": [45, 38, 52, 46, 62, 30],
        "blurb": "You move fast and direct — terse prompts, quick turns, low ceremony. Great velocity; briefing and verification are the growth edges."},
}
ARCHETYPE_MARGIN = 0.06   # cosine-similarity margin below which we emit a blended label


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #

def _parse_ts(s):
    if s is None or s == "" or isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        if s <= 0:
            return None
        sec = s / 1000.0 if s >= 1e11 else float(s)
        try:
            return datetime.fromtimestamp(sec, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _text_of(content):
    """Concatenate the text blocks of a message content (str or list)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def _is_tool_result(content):
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content
    )


_CHAT_STAMP_RE = re.compile(
    r"(?:\[\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?\]|^\s*\S.{0,40}\s+\d{1,2}:\d{2}\s*(?:AM|PM)\b)",
    re.I | re.M,
)


def _looks_pasted_thread(text):
    if "\n" not in text:
        return False
    stamps = len(_CHAT_STAMP_RE.findall(text))
    if stamps >= 2:
        return True
    return text.count("\xa0") >= 3 and stamps >= 1


def _looks_injected(text):
    head = text[:200].lstrip()
    if len(text) > MAX_HUMAN_PROMPT_CHARS:
        return True
    if _INJECTED_HEAD.match(head):
        return True
    if _looks_pasted_thread(text):
        return True
    low = text.lower()
    return any(m in low for m in INJECTION_MARKERS)


def _denamespace_tool(name):
    """mcp__<hash>__slack_read_thread -> slack_read_thread; keep core names as-is."""
    if name.startswith("mcp__"):
        parts = name.split("__")
        return parts[-1] if parts else name
    return name


def _normalize_path(p):
    """Strip machine-identifying home prefixes from a PATH so nothing personal leaks into
    the corpus/evidence: /Users/<name>/x -> ~/x, bare /Users/<name> -> ~ (else basename
    would surface the username). Sources whose logs embed absolute paths (Codex diffs,
    Cursor tool args) must run every path through this before emitting an event."""
    if not p or not isinstance(p, str):
        return p
    p = re.sub(r"^(?:/Users/|/home/)[^/]+(?=/|$)", "~", p)
    p = re.sub(r"^[A-Za-z]:\\Users\\[^\\]+(?=\\|$)", "~", p)
    return p


# Redact machine-identifying home paths from free text before it is shown in the report or
# written to the evidence bundle. Applied only at PRESENTATION, never to the scored corpus,
# so scores stay byte-identical.
_HOME_PATH_RE = re.compile(r"(?:/Users/|/home/)[^/\s]+")
_WIN_HOME_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+")


def _scrub_paths(text):
    """/Users/<name>/x -> ~/x ; bare /Users/<name> -> ~ ; same for /home/<name> and Windows."""
    if not isinstance(text, str):
        return text
    text = _HOME_PATH_RE.sub("~", text)
    text = _WIN_HOME_RE.sub("~", text)
    return text


class Corpus:
    """Everything we measured from the transcripts, cleanly separated from scoring."""

    def __init__(self):
        self.files = 0
        self.projects = set()
        self.total_bytes = 0
        self.user_records = 0
        self.filtered = Counter()       # why user records were not counted as prompts
        self.real_prompts = []          # list of dicts: text, project, session, idx
        self.tool_usage = Counter()     # de-namespaced tool name -> count
        self.total_tool_calls = 0
        self.delegation_events = 0
        self.first_ts = None
        self.last_ts = None
        self.active_seconds = 0.0
        self.signals = Counter()        # source-specific extras (e.g. permission_denials)
        # Per-session ordered timelines of {"kind": "prompt"|"tool", ...}
        self.sessions = {}              # session_id -> {"project","timeline":[...]}
        self.session_ts = {}            # session_id -> earliest parsed timestamp
        self.v2_timelines = {}          # session id -> task and outcome events
        self.source = None              # adapter for an unmerged corpus
        self.session_caps = {}          # session_id -> optional capabilities dict (combined runs)
        self.session_models = {}        # session_id -> {model key: display name}, from an allowlist only


# Agent-to-agent transcripts (Claude Code subagents, Workflow runs) live under a
# ".../subagents/..." path. They are NOT the user's own prompts — counting them would
# contaminate the assessment and inflate counts every time a workflow is run — so they
# are excluded from discovery (an explicitly named single file is still honored).
_SUBAGENT_RE = re.compile(r"[/\\]subagents[/\\]")


def _filter_transcripts(paths):
    return [p for p in paths if not _SUBAGENT_RE.search(p)]


def discover_files(explicit):
    if explicit:
        p = os.path.expanduser(explicit)
        if os.path.isfile(p) and p.endswith(".jsonl"):
            return [p]
        if os.path.isdir(p):
            return _filter_transcripts(sorted(glob.glob(os.path.join(p, "**", "*.jsonl"), recursive=True)))
        return []
    env = os.environ.get("CLAUDE_PROJECTS_DIR")
    roots = [env] if env else DEFAULT_DIRS
    files = []
    for r in roots:
        rp = os.path.expanduser(r)
        if os.path.isdir(rp):
            files.extend(glob.glob(os.path.join(rp, "**", "*.jsonl"), recursive=True))
    return _filter_transcripts(sorted(set(files)))


def _is_cowork(path):
    """Cowork (Claude desktop agent-mode) sessions are always named audit.jsonl, while Claude
    Code sessions are named <session-uuid>.jsonl. The basename alone discriminates the two
    sources, and it keeps working after a file is mirrored into the persistent archive."""
    return os.path.basename(path) == "audit.jsonl"


def _session_key(path):
    """A stable per-session identity used to de-duplicate live + archived copies.

    Claude Code filenames ARE globally-unique session ids, so the basename is the key.
    Cowork files are ALL named audit.jsonl — the unique id is the enclosing per-session
    folder (e.g. local_<uuid>), which the archive mirrors, so the key survives archiving.
    The 'cowork:' prefix keeps the two namespaces from ever colliding."""
    if _is_cowork(path):
        parent = os.path.basename(os.path.dirname(path))
        return "cowork:" + (parent or "audit")
    return os.path.basename(path)


def _dedupe_sessions(files):
    """When the same session shows up in more than one root (the live ~/.claude/projects dir
    AND the persistent archive — possibly under a since-renamed project folder, a different-case
    path, or a synced copy from another machine), keep a single copy of it: the largest one,
    since transcripts only ever grow, so the biggest file is the most complete. Claude Code
    session filenames are globally-unique IDs (Cowork sessions key on their unique per-session
    folder instead — see _session_key), which is what makes the dedupe robust to all of the above."""
    best = {}
    for path in files:
        key = _session_key(path)
        try:
            size = os.path.getsize(path)
        except OSError:
            size = -1
        cur = best.get(key)
        if cur is None or size > cur[0]:
            best[key] = (size, path)
    return sorted(p for _, p in best.values())


def archive_transcripts(live_files, archive_dir):
    """Copy live transcripts into a persistent archive so they survive Claude Code's
    `cleanupPeriodDays` deletion. Each file is mirrored to
    <archive>/<project folder>/<session>.jsonl. We copy only when the archived copy is
    missing or strictly smaller than the live one (transcripts only grow, so a >= archive copy
    is the more complete one and must never be overwritten with a smaller/equal one). We write
    via a temp file + atomic replace, re-checking the archive size just before the swap so a
    concurrent run can't clobber a larger copy, and always clean up the temp file.
    Returns (n_new, n_updated); a stderr note is printed if any file could not be archived."""
    arch_root = os.path.expanduser(archive_dir)
    new = updated = failed = 0
    for path in live_files:
        project = os.path.basename(os.path.dirname(path)) or "default"
        dest_dir = os.path.join(arch_root, project)
        dest = os.path.join(dest_dir, os.path.basename(path))
        try:
            live_size = os.path.getsize(path)
        except OSError:
            continue
        arch_size = os.path.getsize(dest) if os.path.exists(dest) else -1
        if arch_size >= live_size:
            continue  # already archived an equal-or-more-complete copy
        tmp = dest + ".tmp"
        try:
            os.makedirs(dest_dir, exist_ok=True)
            shutil.copyfile(path, tmp)
            # Another run may have grown the archive while we were copying — don't shrink it.
            current = os.path.getsize(dest) if os.path.exists(dest) else -1
            if current >= live_size:
                continue
            os.replace(tmp, dest)  # atomic; never leaves a half-written archive copy
        except OSError:
            failed += 1
            continue
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        if arch_size < 0:
            new += 1
        else:
            updated += 1
    if failed:
        print(f"  Note: {failed} transcript(s) could not be archived to {archive_dir} "
              f"(check permissions / disk space). They were still analyzed from disk.",
              file=sys.stderr)
    return new, updated


# --------------------------------------------------------------------------- #
# Source adapters
#
# Each source of transcripts (Claude Code today; Cowork/Codex/Cursor as they land) is a
# small adapter that normalizes its on-disk format into one event stream:
#
#   {"role": "session", "project": str, "session_id": str}   — starts a session
#   {"role": "ts",      "ts": <raw timestamp>}               — active-time tick
#   {"role": "user",    "text": str}                         — a real, human-typed prompt
#   {"role": "tool",    "name": str, "file": ..., "cmd": ..., "meta": {...}}
#   {"role": "drop",    "reason": str}                       — a de-contaminated user record
#
# De-contamination lives IN the adapter (each source knows its own noise); scoring
# consumes only the normalized stream, so the scorers never learn about sources.
# --------------------------------------------------------------------------- #

# Shared task and command-result helpers for the report and benchmark extractor.
DEFAULT_EPISODE_GAP_SECONDS = 15 * 60

# Control/context commands detected before de-contamination drops them
_CONTEXT_RESET_RE = re.compile(r"^\s*/(?:clear|compact|rewind|reset|new)\b", re.I)

# Exit code patterns across shell runners
_EXIT_CODE_RE = re.compile(
    r"(?:exit(?:ed with)?\s*(?:code|status)|return\s*code|status)\s*[:=]?\s*(-?\d+)",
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
_UNITTEST_FAIL_RE = re.compile(
    r"FAILED\s*\((?:failures=(?P<failures>\d+))?(?:,\s*)?(?:errors=(?P<errors>\d+))?\)"
)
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


def parse_command_outcome(output_text, is_error=None, exit_code=None, is_verify=False, strict=False):
    """Extract exit status and (for verify/test commands only) test-runner pass/fail counts."""
    text = output_text or ""
    code = exit_code
    if code is None and text:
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
                f_cnt = int(fm.group("failures") or 0)
                e_cnt = int(fm.group("errors") or 0)
                failed = max(failed, f_cnt)
                errors = max(errors, e_cnt)
                passed = max(passed, max(0, ran - f_cnt - e_cnt))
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
        elif _GO_SUMMARY_FAIL_RE.search(text) or _GENERIC_FAIL_RE.search(text):
            verify_status = "fail"
        elif recognized and passed > 0 and failed == 0 and errors == 0:
            verify_status = "pass"
        elif strict and (recognized or re.search(
                r"(?:\bno tests? (?:ran|collected|found|to run)|\[no test files\])", text, re.I)):
            verify_status = "unknown"
        elif _GO_SUMMARY_OK_RE.search(text) or (code == 0 and err is False):
            verify_status = "pass"
        elif not strict and err is False and text.strip():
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


def _segment_events_into_episodes(events, episode_gap_seconds=DEFAULT_EPISODE_GAP_SECONDS,
                                   include_unattended=False):
    """Split a session event list into discrete task episodes."""
    episodes = []
    cur = []
    cur_has_work = False
    last_ts = None

    for ev in events:
        ts = ev.get("ts")
        kind = ev.get("kind")
        if kind in ("context_reset", "automation"):
            if cur and cur_has_work:
                if include_unattended and kind == "context_reset":
                    cur.append(ev)
                episodes.append(cur)
                cur = []
                cur_has_work = False
            cur.append(ev)
            last_ts = ts or last_ts
            continue

        if ts is not None and last_ts is not None and cur and cur_has_work:
            gap = (ts - last_ts).total_seconds()
            if (gap > episode_gap_seconds and kind == "prompt"
                    and (not include_unattended or not _V2_FOLLOWUP_RE.fullmatch(ev.get("text", "")))):
                if include_unattended:
                    cur.append({"kind": "episode_boundary", "ts": ts})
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
    return [ep for ep in episodes
            if any(e.get("kind") == "prompt" or
                   (include_unattended and e.get("kind") == "tool_use") for e in ep)]


_AUTOMATION_RE = re.compile(
    r"^(?:automations?|scheduled(?:[_ -]task(?:[_ -]fire)?)?|cron|loop|background(?:[_ -](?:run|agent))?)$", re.I)
_POLL_SESSION_RE = re.compile(r"(?m)^Process running with session ID (\w+)\b")


def _automation_source(value):
    return isinstance(value, str) and bool(_AUTOMATION_RE.fullmatch(value))


def _result_event(call_id, raw, is_error=None, exit_code=None, meta=None):
    event = {"role": "tool_result", "id": call_id, "output": raw,
             "error": is_error, "exit_code": exit_code}
    if meta:
        event["meta"] = meta
    return event


def _claude_result_meta(raw):
    """The few structured result fields the outcome rules read: a subagent's status and
    whether a command or agent went to the background. No output text is kept."""
    meta = {}
    if isinstance(raw.get("status"), str):
        meta["status"] = raw["status"]
    if raw.get("backgroundTaskId") or raw.get("isAsync") is True:
        meta["background_id"] = str(raw.get("backgroundTaskId") or raw.get("agentId") or "async")
    if isinstance(raw.get("agentId"), str):
        meta["agent_id"] = raw["agentId"]
    return meta


_CLAUDE_NOTIFICATION_RE = re.compile(
    r"<task-notification>.*?<tool-use-id>\s*([^<\s]+)\s*</tool-use-id>.*?<status>\s*(\w+)\s*</status>", re.S)
_NOTIFICATION_EXIT_RE = re.compile(r"\(exit code (-?\d+)\)")


def _claude_notification_result(text):
    """Background commands and agents report back in a <task-notification> message. Turn it
    into the result of the call that started them; the message itself stays out of the prompts."""
    match = _CLAUDE_NOTIFICATION_RE.search(text[:4000])
    if not match:
        return None
    body = re.search(r"<result>(.*?)(?:</result>|$)", text, re.S)
    summary = re.search(r"<summary>(.*?)</summary>", text, re.S)
    output = "\n".join(part.group(1).strip() for part in (summary, body) if part)
    status = match.group(2).lower()
    code = _NOTIFICATION_EXIT_RE.search(summary.group(1) if summary else "")
    return _result_event(match.group(1), output or status,
                         True if status in ("failed", "killed", "error", "cancelled") else None,
                         int(code.group(1)) if code else None,
                         {"status": status, "notification": True})


def _claude_result_events(record, content):
    raw = record.get("toolUseResult") or record.get("tool_use_result")
    raw = raw if isinstance(raw, dict) else {}
    results = [block for block in content if isinstance(block, dict)
               and block.get("type") == "tool_result"] if isinstance(content, list) else []
    for block in results:
        error = block.get("is_error")
        if len(results) == 1:
            output = block.get("content") or raw
            exit_code = raw.get("exitCode")
            if (exit_code is None and error is False and raw.get("interrupted") is False and "stdout" in raw
                    and not raw.get("backgroundTaskId")):
                # Claude Bash reports success through the tool result when it omits a code.
                exit_code = 0
            yield _result_event(block.get("tool_use_id"), output,
                                True if raw.get("interrupted") else error, exit_code,
                                _claude_result_meta(raw))
        else:
            yield _result_event(block.get("tool_use_id"), block.get("content"), error)
    if not results and raw and raw.get("tool_use_id"):
        yield _result_event(raw["tool_use_id"], raw, raw.get("isError"), raw.get("exitCode"))


_CLAUDE_COMMAND_RE = re.compile(r"<command-name>/?([a-z][\w-]*)</command-name>", re.I)
_V2_FOLLOWUP_RE = re.compile(
    r"\s*(?:yes|ok(?:ay)?|go ahead|do it|continue|keep going|looks good|thanks?|"
    r"s[ií]|dale|de acuerdo|adelante|contin[uú]a|sigue|gracias)[.!\s]*", re.I)


def _claude_prompt_events(text):
    command = _CLAUDE_COMMAND_RE.search(text[:500])
    if command:
        name = command.group(1).lower()
        if _CONTEXT_RESET_RE.match("/" + name):
            yield {"role": "context_reset"}
        else:
            yield {"role": "procedure", "name": name}
    if _CONTEXT_RESET_RE.match(text):
        yield {"role": "context_reset"}
    if _looks_injected(text):
        yield {"role": "drop", "reason": "injected / pasted"}
    else:
        yield {"role": "user", "text": text}


def _claude_tool_event(b):
    """Map one Claude-style tool_use block to a normalized tool event. `name` keeps its
    de-namespaced case for tool_usage; parse() lowercases it for the canonical vocabulary.
    mcp__<ns>__bash de-namespaces to 'bash', so its input.command is picked up for free."""
    raw = b.get("name", "unknown")
    name = _denamespace_tool(raw)
    inp = b.get("input", {}) if isinstance(b.get("input"), dict) else {}
    fpath = inp.get("file_path") or inp.get("path") or inp.get("notebook_path")
    cmd = inp.get("command") if name.lower() == "bash" else None
    meta = {}
    if inp.get("run_in_background"):
        meta["async"] = True
        if name.lower() == "bash":
            meta["background"] = True   # a hand-off: counts toward legacy delegation
    if name.lower() in EDIT_TOOLS and _V2_RULE_FILE_RE.search(fpath or ""):
        meta["rule_text"] = inp.get("new_string") or inp.get("content")
    if name.lower() in DELEGATION_TOOLS or name.lower() == "skill":
        meta["task"] = inp.get("prompt") or inp.get("task")
        meta["procedure"] = inp.get("skill")
        if isinstance(inp.get("subagent_type"), str):
            meta["agent_type"] = inp["subagent_type"]
    return {"role": "tool", "name": name, "file": fpath, "cmd": cmd, "meta": meta,
            "id": b.get("id")}


class ClaudeCodeAdapter:
    """Claude Code — ~/.claude/projects/**/*.jsonl. The original (and reference) source."""

    name = "claude-code"
    archive_enabled = True
    capabilities = {"prompts": True, "edits": True, "verify": True,
                    "reads": True, "delegation": True}

    @staticmethod
    def detect():
        if os.environ.get("CLAUDE_PROJECTS_DIR"):
            return True
        return any(os.path.isdir(os.path.expanduser(d)) for d in DEFAULT_DIRS)

    @staticmethod
    def owns_file(path):
        base = os.path.basename(path)
        if _is_cowork(path) or base in ("transcript.jsonl", "transcript_full.jsonl", "events.jsonl"):
            return False
        if base.startswith("rollout-"):
            return False
        return True

    @staticmethod
    def discover(explicit):
        files = discover_files(explicit)
        if explicit:
            p = os.path.expanduser(explicit)
            if os.path.isfile(p):
                return files   # an explicitly named single file is always honored
        # A directory scan skips other sources' files (a Cowork audit.jsonl mirrored into
        # the archive, or sitting inside a user-supplied directory, is not Claude Code data).
        return [p for p in files if ClaudeCodeAdapter.owns_file(p)]

    @staticmethod
    def iter_events(path):
        # The header carries the project (parent-dir name) and session id (filename) and is
        # yielded before opening the file, so even an unreadable file still registers its project.
        project = os.path.basename(os.path.dirname(path)) or "default"
        session_id = os.path.splitext(os.path.basename(path))[0]
        yield {"role": "session", "project": project, "session_id": session_id}
        try:
            fh = open(path, encoding="utf-8")
        except OSError:
            return
        headless_seen = False
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = e.get("timestamp")
                if ts is not None:
                    yield {"role": "ts", "ts": ts}
                if not headless_seen and e.get("entrypoint"):
                    headless_seen = True
                    if e["entrypoint"] == "sdk-cli":
                        # `claude -p` started by a script (a loop or a schedule), not typed in a chat.
                        yield {"role": "automation"}
                if e.get("type") == "system" and _automation_source(e.get("subtype") or e.get("source")):
                    yield {"role": "automation"}
                if e.get("type") == "system" and e.get("subtype") == "compact_boundary":
                    yield {"role": "context_reset"}
                attachment = e.get("attachment") if isinstance(e.get("attachment"), dict) else {}
                if (attachment.get("type") == "queued_command" and isinstance(attachment.get("prompt"), str)
                        and attachment["prompt"].lstrip().startswith("<task-notification>")):
                    notification = _claude_notification_result(attachment["prompt"].lstrip())
                    if notification:
                        yield notification
                    continue
                msg = e.get("message") if isinstance(e.get("message"), dict) else {}
                role = e.get("role") or msg.get("role") or e.get("type")
                content = msg.get("content", e.get("content"))

                if role == "assistant":
                    if msg.get("model") and e.get("isSidechain") is not True:
                        yield {"role": "model", "name": msg["model"]}
                    if isinstance(content, list):
                        for b in content:
                            if isinstance(b, dict) and b.get("type") == "tool_use":
                                yield _claude_tool_event(b)
                    if msg.get("stop_reason") == "end_turn":
                        yield {"role": "complete"}
                    continue

                if role != "user":
                    continue
                if _is_tool_result(content):
                    yield from _claude_result_events(e, content)
                    yield {"role": "drop", "reason": "tool results"}
                    continue
                if e.get("isSidechain") is True:
                    yield {"role": "drop", "reason": "subagent turns"}
                    continue
                if e.get("isMeta") is True:
                    yield {"role": "drop", "reason": "meta-injected"}
                    continue
                text = _text_of(content).strip()
                if not text:
                    yield {"role": "drop", "reason": "empty"}
                    continue
                if text.startswith("<task-notification>"):
                    notification = _claude_notification_result(text)
                    if notification:
                        yield notification
                yield from _claude_prompt_events(text)


# --- Claude Desktop (agent mode / "Cowork") ------------------------------------------------ #

_DEFAULT_DESKTOP_ROOT = "~/Library/Application Support/Claude/local-agent-mode-sessions"
_DESKTOP_ROOT = _DEFAULT_DESKTOP_ROOT
_UPLOADED_RE = re.compile(r"<uploaded_files>.*?</uploaded_files>", re.S)


def _desktop_roots():
    """Candidate Cowork session directories across macOS, Linux, and Windows.
    When _DESKTOP_ROOT is overridden (e.g. in tests), only inspect that explicit path."""
    roots = [_DESKTOP_ROOT]
    if _DESKTOP_ROOT == _DEFAULT_DESKTOP_ROOT:
        roots.append("~/.config/Claude/local-agent-mode-sessions")
        appdata = os.environ.get("APPDATA")
        if appdata:
            roots.append(os.path.join(appdata, "Claude", "local-agent-mode-sessions"))
    return [os.path.expanduser(r) for r in roots]


def _strip_uploaded_files(text):
    """Cowork prepends an <uploaded_files> manifest to the prompt that attached them —
    harness text, not something the user typed."""
    if not text:
        return text
    return _UPLOADED_RE.sub("", text)


class ClaudeDesktopAdapter:
    """Claude Desktop agent-mode ("Cowork") sessions — .../local-agent-mode-sessions/**/audit.jsonl.
    Records share Claude Code's message/tool_use shape, so tool extraction is reused; the
    differences are the harness envelopes (system/result/rate_limit_event/tool_use_summary),
    `_audit_timestamp` as the clock, nested subagent turns inlined in the same file (marked by
    parent_tool_use_id), and the isReplay/isSynthetic de-contamination. Files carry an
    `_audit_hmac` integrity field — read-only, never rewrite them."""

    name = "claude-desktop"
    archive_enabled = True   # sessions archive under their unique local_<uuid> folder
    capabilities = {"prompts": True, "edits": True, "verify": True,
                    "reads": True, "delegation": True}

    @staticmethod
    def detect():
        return any(os.path.isdir(r) for r in _desktop_roots())

    @staticmethod
    def owns_file(path):
        return _is_cowork(path)

    @staticmethod
    def discover(explicit):
        if explicit:
            p = os.path.expanduser(explicit)
            if os.path.isfile(p) and p.endswith(".jsonl"):
                return [p]
            if os.path.isdir(p):
                return sorted(glob.glob(os.path.join(p, "**", "audit.jsonl"), recursive=True))
            return []
        files = []
        for root in _desktop_roots():
            if os.path.isdir(root):
                files.extend(glob.glob(os.path.join(root, "**", "audit.jsonl"), recursive=True))
        return sorted(set(files))

    @staticmethod
    def _project_of(path):
        """Project = basename of the session's cwd, read from the system/init record (usually
        the first line) — but only when the session ran in a real user folder. Cowork normally
        runs each session inside its own managed sandbox (…/local_<uuid>/outputs), which carries
        no project signal, so those label as flat 'claude-desktop'."""
        try:
            with open(path, encoding="utf-8") as fh:
                for _ in range(10):
                    line = fh.readline()
                    if not line:
                        break
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if e.get("type") == "system" and isinstance(e.get("cwd"), str) and e.get("cwd"):
                        cwd = e["cwd"].rstrip("/\\")
                        in_sandbox = any(r in cwd for r in _desktop_roots())
                        base = os.path.basename(cwd)
                        if in_sandbox or not base:
                            return "claude-desktop"
                        return base
        except OSError:
            pass
        return "claude-desktop"

    @staticmethod
    def iter_events(path):
        # One audit.jsonl == one session; the unique per-session directory is the session id.
        session_id = os.path.basename(os.path.dirname(path)) or os.path.splitext(os.path.basename(path))[0]
        yield {"role": "session", "project": ClaudeDesktopAdapter._project_of(path),
               "session_id": session_id}
        try:
            fh = open(path, encoding="utf-8")
        except OSError:
            return
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = e.get("timestamp") or e.get("_audit_timestamp")
                if ts is not None:
                    yield {"role": "ts", "ts": ts}
                typ = e.get("type")
                if typ == "system" and _automation_source(e.get("subtype") or e.get("source")):
                    yield {"role": "automation"}
                if typ == "result":
                    if not e.get("parent_tool_use_id") and not e.get("is_error"):
                        yield {"role": "complete"}
                    pd = e.get("permission_denials")
                    if isinstance(pd, list) and pd:
                        # The user vetoing agent actions — a Discernment signal.
                        yield {"role": "signal", "name": "permission_denials", "value": len(pd)}
                    continue
                if typ in ("system", "rate_limit_event", "tool_use_summary"):
                    continue   # init/status envelopes and summaries — never prompts or actions
                if e.get("parent_tool_use_id"):
                    # A nested subagent turn inlined in the parent's file (Claude Code keeps
                    # these in separate subagents/ files; Cowork inlines them). Not the user's
                    # own prompting, and its tool calls aren't the top-level agent's either.
                    if typ == "user":
                        yield {"role": "drop", "reason": "subagent turns"}
                    continue
                if e.get("type") == "system" and _automation_source(e.get("subtype") or e.get("source")):
                    yield {"role": "automation"}
                if e.get("type") == "system" and e.get("subtype") == "compact_boundary":
                    yield {"role": "context_reset"}
                msg = e.get("message") if isinstance(e.get("message"), dict) else {}
                role = msg.get("role") or typ
                content = msg.get("content")

                if role == "assistant":
                    if msg.get("model"):
                        yield {"role": "model", "name": msg["model"]}
                    if isinstance(content, list):
                        for b in content:
                            if isinstance(b, dict) and b.get("type") == "tool_use":
                                yield _claude_tool_event(b)
                    if msg.get("stop_reason") == "end_turn":
                        yield {"role": "complete"}
                    continue

                if role != "user":
                    continue
                if _is_tool_result(content) or e.get("tool_use_result") is not None:
                    yield from _claude_result_events(e, content)
                    yield {"role": "drop", "reason": "tool results"}
                    continue
                if e.get("isReplay"):
                    yield {"role": "drop", "reason": "replays"}
                    continue
                if e.get("isSynthetic"):
                    yield {"role": "drop", "reason": "meta-injected"}
                    continue
                if e.get("isSidechain") or e.get("subagent_type"):
                    yield {"role": "drop", "reason": "subagent turns"}
                    continue
                text = _strip_uploaded_files(_text_of(content)).strip()
                if not text:
                    yield {"role": "drop", "reason": "empty"}
                    continue
                yield from _claude_prompt_events(text)


# --- OpenAI Codex (CLI + the post-2026-07-09 ChatGPT desktop app) --------------------------- #

_CODEX_ROOTS = ["~/.codex/sessions", "~/.codex/archived_sessions"]
# NEVER widen discovery beyond rollout-*.jsonl under these roots: ~/.codex/auth.json holds
# live OAuth tokens and config.toml can hold MCP credentials — they must not be ingested.

# Wrappers the Codex harness injects into otherwise-user-role text (not human-typed).
_CODEX_INJECT_PREFIXES = ("<environment_context>", "<turn_aborted>", "# in app browser:", "<image")
# The AGENTS.md wrapper: "# AGENTS.md instructions for <path>" (older), or a bare
# "# AGENTS.md instructions" header followed by an <INSTRUCTIONS> block (newer). A person who
# starts a prompt with that heading but no <INSTRUCTIONS> block is still a person.
_CODEX_AGENTS_MD_RE = re.compile(
    r"^# agents\.md instructions(?: for \S[^\n]*(?:\n|$)| *\n\s*<instructions>)", re.I)


def _codex_args(a):
    """Codex tool arguments arrive as a JSON-encoded STRING (sometimes already a dict)."""
    if isinstance(a, dict):
        return a
    if isinstance(a, str):
        try:
            return json.loads(a)
        except (ValueError, TypeError):
            return {}
    return {}


def _codex_message_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") in ("input_text", "text"))
    return ""


def _codex_is_injected(text):
    if _looks_injected(text):
        return True
    low = text.lstrip().lower()
    if _CODEX_AGENTS_MD_RE.match(low):
        return True
    if low.startswith("[t3 code: the agent in t3 thread ") and "sent this message, not the user.]" in low[:250]:
        return True
    return any(low.startswith(p) for p in _CODEX_INJECT_PREFIXES)


def _codex_apply_patch_events(patch):
    """A unified-diff string -> one edit/write event per file the patch touches."""
    out = []
    if not isinstance(patch, str):
        return out
    for line in patch.splitlines():
        s = line.strip()
        for marker, canon in (("*** Add File:", "write"),
                              ("*** Update File:", "edit"),
                              ("*** Delete File:", "edit")):
            if s.startswith(marker):
                path = _normalize_path(s[len(marker):].strip())
                meta = {}
                if _V2_RULE_FILE_RE.search(path or ""):
                    meta["rule_text"] = "\n".join(line[1:] for line in patch.splitlines()
                                                   if line.startswith("+") and not line.startswith("+++"))[:6000]
                out.append({"role": "tool", "name": canon, "file": path, "cmd": None, "meta": meta})
                break
    return out


def _codex_project(repo, cwd):
    if isinstance(repo, str) and repo:
        base = repo.rstrip("/").split("/")[-1]
        if base.endswith(".git"):
            base = base[:-4]
        if base:
            return base
    if isinstance(cwd, str) and cwd:
        return os.path.basename(cwd.rstrip("/")) or "codex"
    return "codex"


def _codex_response_events(payload):
    """Map one Codex `response_item` payload to a list of normalized events (possibly empty)."""
    ptype = payload.get("type")
    if ptype == "message":
        role = payload.get("role")
        if role == "user":
            text = _codex_message_text(payload.get("content")).strip()
            if not text:
                return [{"role": "drop", "reason": "empty"}]
            if _codex_is_injected(text):
                return [{"role": "drop", "reason": "injected / pasted"}]
            return [{"role": "user", "text": text}]
        if role == "assistant" and payload.get("phase") == "final_answer":
            return [{"role": "complete"}]
        if role in ("developer", "system"):
            return [{"role": "drop", "reason": "system"}]   # harness prose; counted for transparency
        return []   # assistant prose -> skipped (not a prompt, not an action)
    if ptype == "function_call":
        name = (payload.get("name") or "").strip()
        args = _codex_args(payload.get("arguments"))
        if name == "exec_command":
            return [{"role": "tool", "name": "bash", "file": None,
                     "cmd": args.get("cmd") or args.get("command"),
                     "meta": {"workdir": args.get("workdir")}}]
        if name == "update_plan":
            return [{"role": "tool", "name": "enterplanmode", "file": None, "cmd": None, "meta": {}}]
        if name:
            fpath = _normalize_path(args.get("path")) if isinstance(args, dict) else None
            meta = {}
            if isinstance(args, dict) and name in ("wait", "wait_agent", "t3_thread_wait"):
                meta["waiting"] = args.get("ids") or args.get("targets") or args.get("threadId")
            return [{"role": "tool", "name": name.lower(), "file": fpath, "cmd": None, "meta": meta}]
        return []
    if ptype == "custom_tool_call":
        name = (payload.get("name") or "").strip()
        if name == "apply_patch":
            return _codex_apply_patch_events(payload.get("input", ""))
        if name:
            return [{"role": "tool", "name": name.lower(), "file": None, "cmd": None, "meta": {}}]
        return []
    if ptype == "web_search_call":
        action = payload.get("action") if isinstance(payload.get("action"), dict) else {}
        return [{"role": "tool", "name": "web_search", "file": None, "cmd": None,
                 "meta": {"query": action.get("query")}}]
    if ptype == "tool_search_call":
        return [{"role": "tool", "name": "tool_search", "file": None, "cmd": None, "meta": {}}]
    if ptype == "image_generation_call":
        return [{"role": "tool", "name": "image_generation", "file": None, "cmd": None, "meta": {}}]
    if ptype in ("function_call_output", "custom_tool_call_output"):
        return [_result_event(payload.get("call_id"), payload.get("output"),
                              payload.get("is_error"), payload.get("exit_code"))]
    return []   # reasoning is ciphertext; unknown payloads are ignored


class CodexAdapter:
    """OpenAI Codex — ~/.codex/sessions/**/rollout-*.jsonl, written by both the Codex CLI and
    the ChatGPT desktop app (which IS the Codex app since 2026-07-09). We read the
    `response_item` stream only (the `event_msg` stream is parallel telemetry — using both
    double-counts). `reads` is False: Codex has no read tool (files are read via shell), so
    read-before-edit grounding (Context) is not reliably observable and is honestly marked
    not-measurable rather than scored."""

    name = "codex"
    archive_enabled = False   # date-foldered and not auto-deleted; nothing to preserve
    capabilities = {"prompts": True, "edits": True, "verify": True,
                    "reads": False, "delegation": True}

    @staticmethod
    def detect():
        return any(os.path.isdir(os.path.expanduser(r)) for r in _CODEX_ROOTS)

    @staticmethod
    def owns_file(path):
        return os.path.basename(path).startswith("rollout-")

    @staticmethod
    def discover(explicit):
        if explicit:
            p = os.path.expanduser(explicit)
            if os.path.isfile(p) and p.endswith(".jsonl"):
                return [p]
            if os.path.isdir(p):
                got = sorted(glob.glob(os.path.join(p, "**", "rollout-*.jsonl"), recursive=True))
                return got or sorted(glob.glob(os.path.join(p, "**", "*.jsonl"), recursive=True))
            return []
        files = []
        for r in _CODEX_ROOTS:
            rp = os.path.expanduser(r)
            if os.path.isdir(rp):
                files.extend(glob.glob(os.path.join(rp, "**", "rollout-*.jsonl"), recursive=True))
        return sorted(set(files))

    @staticmethod
    def iter_events(path):
        session_id = os.path.splitext(os.path.basename(path))[0]
        header = None
        pending = []   # events seen before session_meta is known -> attributed to the real session

        try:
            fh = open(path, encoding="utf-8")
        except OSError:
            yield {"role": "session", "project": "codex", "session_id": session_id}
            return
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                typ = e.get("type")
                payload = e.get("payload") if isinstance(e.get("payload"), dict) else {}
                ts = e.get("timestamp")

                if typ == "session_meta":
                    git = payload.get("git") if isinstance(payload.get("git"), dict) else {}
                    repo = git.get("repository_url") if git else None
                    header = {"role": "session",
                              "project": _codex_project(repo, payload.get("cwd")),
                              "session_id": payload.get("id") or session_id}
                    yield header
                    if _automation_source(payload.get("thread_source")) or _automation_source(payload.get("source")):
                        yield {"role": "automation"}
                    if ts is not None:
                        yield {"role": "ts", "ts": ts}
                    for ev in pending:   # records seen before the header belong to this session
                        yield ev
                    pending = []
                    continue

                evs = []
                if ts is not None:
                    evs.append({"role": "ts", "ts": ts})
                if typ == "response_item":
                    for event in _codex_response_events(payload):
                        if event.get("role") == "user" and _CONTEXT_RESET_RE.match(event["text"]):
                            evs.append({"role": "context_reset"})
                        if event.get("role") == "tool":
                            event["id"] = payload.get("call_id")
                            name = payload.get("name")
                            if name in ("spawn_agent", "delegate_task", "write_stdin"):
                                arguments = _codex_args(payload.get("arguments"))
                                if isinstance(arguments, dict):
                                    event["meta"]["task"] = arguments.get("message") or arguments.get("task")
                                    event["meta"]["process"] = arguments.get("session_id")
                        evs.append(event)
                elif typ == "turn_context" and isinstance(payload.get("model"), str):
                    evs.append({"role": "model", "name": payload["model"]})
                elif ((typ == "event_msg" and payload.get("type") == "context_compacted")
                      or typ == "compacted"):
                    evs.append({"role": "context_reset"})
                elif typ == "event_msg" and payload.get("type") in ("task_complete", "turn_complete"):
                    evs.append({"role": "complete"})
                elif (typ == "event_msg" and payload.get("type") == "turn_aborted"
                      and payload.get("reason") == "interrupted"):
                    # The person stopped the agent mid-turn: a steering signal, not noise.
                    # (Other reasons, like a turn replaced by a new one, aren't the person.)
                    evs.append({"role": "signal", "name": "interrupts", "value": 1})
                    evs.append({"role": "interrupt"})
                # other event_msg / compacted records contribute only their timestamp
                if header is None:
                    pending.extend(evs)
                else:
                    for ev in evs:
                        yield ev
        if header is None:
            # no session_meta anywhere -> fall back to a default header, then the buffered events
            yield {"role": "session", "project": "codex", "session_id": session_id}
            for ev in pending:
                yield ev


# --- Cursor IDE ----------------------------------------------------------------------------- #

_DEFAULT_CURSOR_GLOBAL = "~/Library/Application Support/Cursor/User/globalStorage/state.vscdb"
_DEFAULT_CURSOR_WORKSPACES = "~/Library/Application Support/Cursor/User/workspaceStorage"
_CURSOR_GLOBAL = _DEFAULT_CURSOR_GLOBAL
_CURSOR_WORKSPACES = _DEFAULT_CURSOR_WORKSPACES


def _cursor_global_paths():
    """Candidate Cursor globalStorage DBs across macOS, Linux, and Windows.
    When _CURSOR_GLOBAL is overridden (e.g. in tests), only inspect that explicit path."""
    paths = [_CURSOR_GLOBAL]
    if _CURSOR_GLOBAL == _DEFAULT_CURSOR_GLOBAL:
        paths.append("~/.config/Cursor/User/globalStorage/state.vscdb")
        appdata = os.environ.get("APPDATA")
        if appdata:
            paths.append(os.path.join(appdata, "Cursor", "User", "globalStorage", "state.vscdb"))
    return [os.path.expanduser(p) for p in paths]


def _cursor_workspace_dirs():
    """Candidate Cursor workspaceStorage roots across macOS, Linux, and Windows."""
    dirs = [_CURSOR_WORKSPACES]
    if _CURSOR_WORKSPACES == _DEFAULT_CURSOR_WORKSPACES:
        dirs.append("~/.config/Cursor/User/workspaceStorage")
        appdata = os.environ.get("APPDATA")
        if appdata:
            dirs.append(os.path.join(appdata, "Cursor", "User", "workspaceStorage"))
    return [os.path.expanduser(d) for d in dirs]


class CursorAdapter:
    """Cursor IDE — SQLite state.vscdb. The global DB's cursorDiskKV table holds composer
    sessions (composerData:<id>) and messages (bubbleId:<composerId>:<bubbleId>); Cursor 3.x
    adds a composerHeaders SQL table (the cheap enumeration path, with isSubagent flags);
    older per-workspace DBs use ItemTable/aiService.*. The live DB can be tens of GB and
    WAL-mode while Cursor is open, so we COPY it first and open the copy strictly read-only.
    The agentKv:blob:* family (3.x runtime state, part binary) is deliberately ignored —
    bubbles remain the message store; if that ever migrates, parsing degrades to fewer
    sessions rather than crashing (every key is treated as optional)."""

    name = "cursor"
    archive_enabled = False   # cumulative store with no TTL; nothing to preserve
    capabilities = {"prompts": True, "edits": True, "verify": True,
                    "reads": True, "delegation": True}

    @staticmethod
    def capabilities_observed(corpus):
        """Chat-only Cursor data (no agent/composer tool events at all) can't show edits,
        verification, grounding, or tool breadth — mask them rather than score silence."""
        if corpus.total_tool_calls:
            return CursorAdapter.capabilities
        return {"prompts": True, "edits": False, "verify": False,
                "reads": False, "delegation": False}

    @staticmethod
    def detect():
        if any(os.path.exists(g) for g in _cursor_global_paths()):
            return True
        return any(glob.glob(os.path.join(ws, "*", "state.vscdb")) for ws in _cursor_workspace_dirs())

    @staticmethod
    def discover(explicit):
        if explicit:
            p = os.path.expanduser(explicit)
            if os.path.isfile(p) and p.endswith(".vscdb"):
                return [p]
            if os.path.isdir(p):
                return sorted(glob.glob(os.path.join(p, "**", "state.vscdb"), recursive=True))
            return []
        out = []
        for g in _cursor_global_paths():
            if os.path.exists(g) and g not in out:
                out.append(g)
        ws_dbs = []
        for ws in _cursor_workspace_dirs():
            ws_dbs.extend(glob.glob(os.path.join(ws, "*", "state.vscdb")))
        out.extend(sorted(set(ws_dbs)))
        return out

    @staticmethod
    def iter_events(path):
        tmpdir = tempfile.mkdtemp(prefix="insight-cursor-")
        tmpdb = os.path.join(tmpdir, "state.vscdb")
        conn = None
        try:
            try:
                shutil.copyfile(path, tmpdb)
                # The live DB is WAL-mode while Cursor is open: recently-committed rows live
                # in the -wal sidecar, not the main file. Copy the sidecars too (and DON'T use
                # immutable=1, which makes SQLite ignore the WAL) so a running Cursor's
                # newest history is still read. Verified failure mode: the .vscdb alone can
                # look empty/stale.
                for sfx in ("-wal", "-shm"):
                    side = path + sfx
                    if os.path.exists(side):
                        try:
                            shutil.copyfile(side, tmpdb + sfx)
                        except OSError:
                            pass
            except OSError:
                return
            try:
                conn = sqlite3.connect(f"file:{tmpdb}?mode=ro", uri=True)
            except sqlite3.Error:
                return
            try:
                tables = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
            except sqlite3.Error:
                return
            if "cursorDiskKV" in tables:
                yield from CursorAdapter._iter_disk_kv(conn, "composerHeaders" in tables)
            elif "ItemTable" in tables:
                yield from CursorAdapter._iter_item_table(conn, path)
        finally:
            if conn is not None:
                conn.close()
            shutil.rmtree(tmpdir, ignore_errors=True)

    @staticmethod
    def _composer_rows(conn, has_headers):
        """Yield (composer_id, composerData dict) for every top-level (non-subagent) session.
        Cursor 3.x: enumerate via the composerHeaders table (has an isSubagent flag). Older:
        scan composerData: keys and exclude any id another composer lists as a sub-composer."""
        inner = conn.cursor()
        if has_headers:
            try:
                ids = [r[0] for r in conn.execute(
                    "SELECT composerId FROM composerHeaders "
                    "WHERE COALESCE(isSubagent, 0) = 0 ORDER BY COALESCE(createdAt, 0)")]
            except sqlite3.Error:
                ids = None
            if ids is not None:
                for cid in ids:
                    try:
                        row = inner.execute("SELECT value FROM cursorDiskKV WHERE key = ? LIMIT 1",
                                            (f"composerData:{cid}",)).fetchone()
                    except sqlite3.Error:
                        continue
                    if not row:
                        continue
                    try:
                        yield cid, json.loads(row[0])
                    except (ValueError, TypeError):
                        continue
                return
        # Fallback: no headers table (pre-3.x) — materialize the composer list (dozens of
        # rows; the heavy data is in bubbles) and exclude ids referenced as sub-composers.
        try:
            rows = conn.execute(
                "SELECT key, value FROM cursorDiskKV WHERE key LIKE 'composerData:%'").fetchall()
        except sqlite3.Error:
            return
        parsed = []
        subagents = set()
        for key, value in rows:
            try:
                data = json.loads(value)
            except (ValueError, TypeError):
                continue
            cid = key.split(":", 1)[1] if ":" in key else key
            parsed.append((cid, data))
            for field in ("subagentComposerIds", "subComposerIds"):
                v = data.get(field)
                if isinstance(v, list):
                    subagents.update(x for x in v if isinstance(x, str))
        for cid, data in parsed:
            if cid in subagents:
                continue
            yield cid, data

    @staticmethod
    def _composer_project(data):
        wsi = data.get("workspaceIdentifier")
        if isinstance(wsi, dict):
            uri = wsi.get("uri")
            fsp = uri.get("fsPath") if isinstance(uri, dict) else None
            if isinstance(fsp, str) and fsp:
                base = os.path.basename(fsp.rstrip("/\\"))
                if base:
                    return base
        return "cursor"

    @staticmethod
    def _iter_disk_kv(conn, has_headers):
        inner = conn.cursor()
        for composer_id, data in CursorAdapter._composer_rows(conn, has_headers):
            yield {"role": "session", "project": CursorAdapter._composer_project(data),
                   "session_id": composer_id}
            headers = data.get("fullConversationHeadersOnly") or data.get("conversation") or []
            bubble_ids = [h["bubbleId"] for h in headers
                          if isinstance(h, dict) and h.get("bubbleId")] if isinstance(headers, list) else []
            if not bubble_ids:
                try:
                    brows = inner.execute("SELECT key FROM cursorDiskKV WHERE key LIKE ?",
                                          (f"bubbleId:{composer_id}:%",)).fetchall()
                    bubble_ids = [k.split(":")[-1] for (k,) in brows]
                except sqlite3.Error:
                    bubble_ids = []
            for bid in bubble_ids:
                try:
                    brow = inner.execute("SELECT value FROM cursorDiskKV WHERE key = ? LIMIT 1",
                                         (f"bubbleId:{composer_id}:{bid}",)).fetchone()
                except sqlite3.Error:
                    continue
                if not brow:
                    continue
                try:
                    bubble = json.loads(brow[0])
                except (ValueError, TypeError):
                    continue
                yield from CursorAdapter._bubble_events(bubble)

    @staticmethod
    def _iter_item_table(conn, path):
        # Legacy pre-Composer chat panel (workspace ItemTable / aiService.prompts): prompts
        # only — no tool calls, no timestamps. Kept as a fallback for old installs.
        sid = os.path.basename(os.path.dirname(path)) or "cursor-workspace"
        yield {"role": "session", "project": "cursor", "session_id": sid}
        try:
            row = conn.execute(
                "SELECT value FROM ItemTable WHERE key = 'aiService.prompts' LIMIT 1").fetchone()
        except sqlite3.Error:
            return
        if not row:
            return
        try:
            prompts = json.loads(row[0])
        except (ValueError, TypeError):
            return
        if not isinstance(prompts, list):
            return
        for p in prompts:
            text = (p.get("text") if isinstance(p, dict) else str(p)) or ""
            text = text.strip()
            if not text:
                continue
            if _looks_injected(text):
                yield {"role": "drop", "reason": "injected / pasted"}
                continue
            yield {"role": "user", "text": text}

    @staticmethod
    def _bubble_events(bubble):
        if not isinstance(bubble, dict):
            return
        ts = bubble.get("createdAt")
        if ts:
            yield {"role": "ts", "ts": ts}
        info = bubble.get("modelInfo")
        if isinstance(info, dict) and isinstance(info.get("modelName"), str):
            # The model that answered this message. The composer's own modelConfig is only the
            # current pick, which can differ from what earlier messages used, so it is not read.
            yield {"role": "model", "name": info["modelName"]}
        if bubble.get("type") == 1:   # user message
            text = (bubble.get("text") or "").strip()
            if not text:
                return
            if _looks_injected(text):
                yield {"role": "drop", "reason": "injected / pasted"}
                return
            yield {"role": "user", "text": text}
            return
        tfd = bubble.get("toolFormerData")
        if isinstance(tfd, dict):
            canon, fpath, cmd = CursorAdapter._map_tool(tfd.get("name") or tfd.get("toolName") or "", tfd)
            meta = {}
            decision = tfd.get("userDecision")
            if decision:
                meta["decision"] = decision
            yield {"role": "tool", "name": canon, "file": fpath, "cmd": cmd, "meta": meta,
                   "id": "cursor-inline"}
            result = tfd.get("result") or tfd.get("rawResult") or tfd.get("output")
            status = str(tfd.get("status") or "").lower()
            if result is not None and result != "":
                yield _result_event("cursor-inline", result, is_error=True if status in ("error", "failed") else None)
            elif status in ("error", "failed"):
                yield _result_event("cursor-inline", None, is_error=True)
            if decision == "rejected":
                # The user vetoing an agent action — a Discernment signal.
                yield {"role": "signal", "name": "tool_rejections", "value": 1}

    @staticmethod
    def _map_tool(name, tfd):
        n = (name or "").lower()
        params = tfd.get("params") or tfd.get("rawArgs") or {}
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except (ValueError, TypeError):
                params = {}
        if not isinstance(params, dict):
            params = {}
        f = params.get("target_file") or params.get("path") or params.get("file_path")
        if n in ("run_terminal_cmd", "run_terminal_command", "terminal"):
            return "bash", None, params.get("command")
        if n in ("read_file", "read"):
            return "read", _normalize_path(f), None
        if n in ("write", "write_file", "create_file"):
            return "write", _normalize_path(f), None
        if n in ("edit_file", "apply_diff", "search_replace", "edit", "str_replace", "multi_edit"):
            return "edit", _normalize_path(f), None
        return (n or "tool"), _normalize_path(f), None


# --- Google Antigravity (CLI + Desktop IDE) ------------------------------------------------- #

_DEFAULT_ANTIGRAVITY_ROOTS = [
    "~/.gemini/antigravity",
    "~/.gemini/antigravity-cli",
    "~/.gemini/antigravity-ide",
]
_ANTIGRAVITY_ROOTS = list(_DEFAULT_ANTIGRAVITY_ROOTS)

_AG_USER_REQ_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.S)
_AG_META_BLOCK_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>",
    re.S,
)


def _antigravity_conv_id(path):
    """Extract <conversation-id> from .../brain/<cid>/.system_generated/logs/transcript.jsonl."""
    parts = os.path.normpath(path).split(os.sep)
    if ".system_generated" in parts:
        idx = len(parts) - 1 - parts[::-1].index(".system_generated")
        if idx > 0 and parts[idx - 1]:
            return parts[idx - 1]
    if "brain" in parts:
        idx = len(parts) - 1 - parts[::-1].index("brain")
        if idx + 1 < len(parts) and parts[idx + 1]:
            return parts[idx + 1]
    return os.path.splitext(os.path.basename(path))[0]


def _antigravity_app_root(path):
    """Return the enclosing Antigravity root (parent of brain/) for a transcript path, or None."""
    parts = os.path.normpath(path).split(os.sep)
    if "brain" in parts:
        idx = len(parts) - 1 - parts[::-1].index("brain")
        if idx > 0:
            return os.sep.join(parts[:idx]) or os.sep
    return None


def _antigravity_workspace_project(uris_json):
    """Parse workspace_uris JSON array (['file:///.../repo']) into a local project basename."""
    if not uris_json or not isinstance(uris_json, str):
        return None
    try:
        uris = json.loads(uris_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(uris, list) or not uris:
        return None
    names = set()
    for u in uris:
        if not isinstance(u, str):
            continue
        parsed = urllib.parse.urlsplit(u)
        if parsed.scheme == "file":
            fsp = urllib.parse.unquote(parsed.path or "").rstrip("/\\")
        elif u.startswith("/") or (len(u) > 2 and u[1] == ":"):
            fsp = u.rstrip("/\\")
        else:
            continue
        base = os.path.basename(fsp)
        if base:
            names.add(base)
    return next(iter(names)) if len(names) == 1 else None


def _antigravity_read_summaries(app_roots):
    """WAL-safely read conversation_summaries.db (+ history.jsonl fallback) across app_roots.
    Returns ({conv_id: project_name}, set_of_subagent_conv_ids). Never touches OAuth or MCP files."""
    projects = {}
    subagents = set()
    seen_roots = set()
    for root in app_roots:
        if not root or root in seen_roots or not os.path.isdir(root):
            continue
        seen_roots.add(root)
        # 1) Optional history.jsonl workspace fallback (only conversationId + workspace fields).
        hist_path = os.path.join(root, "history.jsonl")
        if os.path.isfile(hist_path):
            try:
                with open(hist_path, encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        cid = rec.get("conversationId")
                        ws = rec.get("workspace")
                        if isinstance(cid, str) and cid and isinstance(ws, str) and ws:
                            base = os.path.basename(ws.rstrip("/\\"))
                            if base and cid not in projects:
                                projects[cid] = base
            except OSError:
                pass
        # 2) conversation_summaries.db (WAL-safe temp copy, mode=ro).
        db_path = os.path.join(root, "conversation_summaries.db")
        if not os.path.isfile(db_path):
            continue
        tmpdir = tempfile.mkdtemp(prefix="insight-ag-")
        tmpdb = os.path.join(tmpdir, "conversation_summaries.db")
        conn = None
        try:
            shutil.copyfile(db_path, tmpdb)
            for sfx in ("-wal", "-shm"):
                side = db_path + sfx
                if os.path.exists(side):
                    try:
                        shutil.copyfile(side, tmpdb + sfx)
                    except OSError:
                        pass
            conn = sqlite3.connect(f"file:{tmpdb}?mode=ro", uri=True)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(conversation_summaries)")}
            if "conversation_id" not in cols:
                continue
            ws_col = "workspace_uris" if "workspace_uris" in cols else "NULL"
            par_col = "parent_conversation_id" if "parent_conversation_id" in cols else "NULL"
            for cid, ws_uris, parent_id in conn.execute(
                f"SELECT conversation_id, {ws_col}, {par_col} FROM conversation_summaries"
            ):
                if not isinstance(cid, str) or not cid:
                    continue
                if isinstance(parent_id, str) and parent_id.strip() and parent_id.strip() != cid:
                    subagents.add(cid)
                proj = _antigravity_workspace_project(ws_uris)
                if proj:
                    projects[cid] = proj
        except (OSError, sqlite3.Error):
            pass
        finally:
            if conn is not None:
                conn.close()
            shutil.rmtree(tmpdir, ignore_errors=True)
    return projects, subagents


def _antigravity_looks_like_transcript(path):
    """Require at least one step_index + string type record so non-Antigravity JSONL
    under ~/.gemini is never mis-claimed."""
    try:
        with open(path, encoding="utf-8") as fh:
            checked = 0
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                checked += 1
                if isinstance(obj, dict) and obj.get("step_index") is not None and isinstance(obj.get("type"), str):
                    return True
                if checked >= 10:
                    break
    except OSError:
        return False
    return False


def _antigravity_decode_args(raw):
    """Antigravity JSON-encodes each tool arg value individually as a string."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        if isinstance(v, str):
            try:
                out[k] = json.loads(v)
            except (ValueError, TypeError):
                out[k] = v
        else:
            out[k] = v
    return out


def _antigravity_unwrap_user(content):
    if not isinstance(content, str):
        return ""
    m = _AG_USER_REQ_RE.search(content)
    if m:
        return m.group(1).strip()
    cleaned = _AG_META_BLOCK_RE.sub("", content)
    return cleaned.strip()


def _antigravity_full_step_content(transcript_path, step_index):
    """When USER_INPUT was clipped in transcript.jsonl, read its untruncated content
    from sibling transcript_full.jsonl if present."""
    if step_index is None:
        return None
    full_path = os.path.join(os.path.dirname(transcript_path), "transcript_full.jsonl")
    if not os.path.isfile(full_path):
        return None
    try:
        with open(full_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("step_index") == step_index:
                    c = obj.get("content")
                    return c if isinstance(c, str) else None
    except OSError:
        return None
    return None


def _antigravity_map_tool(name, raw_args):
    n = (name or "").strip().lower()
    args = _antigravity_decode_args(raw_args)
    if n == "run_command":
        cmd = args.get("CommandLine") or args.get("command")
        meta = {}
        if args.get("IsDaemon"):
            meta["background"] = True
        return {"role": "tool", "name": "bash", "file": None, "cmd": cmd, "meta": meta}
    if n in ("view_file", "view_file_outline", "view_code_item", "read_file"):
        fpath = args.get("AbsolutePath") or args.get("File") or args.get("file_path") or args.get("path")
        return {"role": "tool", "name": "read", "file": _normalize_path(fpath), "cmd": None, "meta": {}}
    if n in ("grep_search", "grep_files"):
        fpath = args.get("SearchPath") or args.get("path")
        return {"role": "tool", "name": "grep", "file": _normalize_path(fpath), "cmd": None, "meta": {}}
    if n in ("find_by_name", "list_dir", "glob_files"):
        fpath = args.get("SearchDirectory") or args.get("DirectoryPath") or args.get("path")
        return {"role": "tool", "name": "glob", "file": _normalize_path(fpath), "cmd": None, "meta": {}}
    if n == "write_to_file":
        fpath = args.get("TargetFile") or args.get("file_path") or args.get("path")
        meta = {"rule_text": args.get("CodeContent") or args.get("content")} if (
            _V2_RULE_FILE_RE.search(fpath or "")) else {}
        return {"role": "tool", "name": "write", "file": _normalize_path(fpath), "cmd": None, "meta": meta}
    if n in ("replace_file_content", "multi_replace_file_content", "edit_file"):
        fpath = args.get("TargetFile") or args.get("file_path") or args.get("path")
        return {"role": "tool", "name": "edit", "file": _normalize_path(fpath), "cmd": None, "meta": {}}
    if n == "browser_subagent":
        # It counts as a check only when its task points at the running result (a local
        # page, a preview, or words like "verify"), not when it browses the web for research.
        task = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else str(args or "")
        meta = {"checks_result": True} if _BROWSER_CHECK_TASK_RE.search(task) else {}
        return {"role": "tool", "name": "browser_subagent", "file": None, "cmd": None, "meta": meta}
    if n in ("invoke_subagent", "swarm"):
        return {"role": "tool", "name": "agent", "file": None, "cmd": None, "meta": {}}
    if n == "search_web":
        return {"role": "tool", "name": "web_search", "file": None, "cmd": None, "meta": {}}
    if n in ("read_url_content", "browse"):
        return {"role": "tool", "name": "web_fetch", "file": None, "cmd": None, "meta": {}}
    fpath = args.get("TargetFile") or args.get("AbsolutePath") or args.get("File") or args.get("path")
    return {"role": "tool", "name": n or "tool", "file": _normalize_path(fpath), "cmd": None, "meta": {}}


class AntigravityAdapter:
    """Google Antigravity (CLI + Desktop IDE) — ~/.gemini/antigravity*/brain/*/.system_generated/logs/transcript.jsonl.
    Step-based JSONL logs with <USER_REQUEST> prompt envelopes, per-value JSON-encoded tool args,
    and optional conversation_summaries.db sidecar for project attribution and subagent exclusion.
    Never reads OAuth tokens, MCP configs, or encrypted loose .pb blobs."""

    name = "antigravity"
    archive_enabled = False   # brain/ logs have no 30-day auto-cleanup TTL
    capabilities = {"prompts": True, "edits": True, "verify": True,
                    "reads": True, "delegation": True}

    @staticmethod
    def _roots():
        return [os.path.expanduser(r) for r in _ANTIGRAVITY_ROOTS]

    @staticmethod
    def detect():
        for root in AntigravityAdapter._roots():
            if os.path.isdir(root) and glob.glob(
                os.path.join(root, "brain", "*", ".system_generated", "logs", "transcript.jsonl")
            ):
                return True
        return False

    @staticmethod
    def owns_file(path):
        return os.path.basename(path) in ("transcript.jsonl", "transcript_full.jsonl")

    @staticmethod
    def discover(explicit):
        if explicit:
            p = os.path.expanduser(explicit)
            if os.path.isfile(p) and p.endswith(".jsonl"):
                return [p]
            if os.path.isdir(p):
                raw = sorted(glob.glob(os.path.join(p, "**", "transcript.jsonl"), recursive=True))
                if not raw:
                    raw = [f for f in sorted(glob.glob(os.path.join(p, "**", "*.jsonl"), recursive=True))
                           if _antigravity_looks_like_transcript(f)]
            else:
                return []
            roots = []
            for f in raw:
                ar = _antigravity_app_root(f)
                if ar:
                    roots.append(ar)
            roots.append(p)
        else:
            raw = []
            roots = AntigravityAdapter._roots()
            for root in roots:
                if os.path.isdir(root):
                    raw.extend(glob.glob(
                        os.path.join(root, "brain", "*", ".system_generated", "logs", "transcript.jsonl")
                    ))
        if not raw:
            return []
        _, subagents = _antigravity_read_summaries(roots)
        # Deduplicate across sibling roots (antigravity / antigravity-cli / antigravity-ide) by
        # conversation ID, keeping the largest (most complete) transcript.
        best = {}
        for path in raw:
            cid = _antigravity_conv_id(path)
            if cid in subagents:
                continue
            try:
                st = os.stat(path)
                rank = (st.st_size, st.st_mtime)
            except OSError:
                rank = (-1, -1.0)
            cur = best.get(cid)
            if cur is None or rank > cur[0]:
                best[cid] = (rank, path)
        return sorted(p for _, p in best.values())

    @staticmethod
    def iter_events(path):
        cid = _antigravity_conv_id(path)
        app_root = _antigravity_app_root(path)
        projects, _ = _antigravity_read_summaries([app_root] if app_root else [])
        project = projects.get(cid, "antigravity")
        yield {"role": "session", "project": project, "session_id": cid}
        if not _antigravity_looks_like_transcript(path):
            return
        try:
            fh = open(path, encoding="utf-8")
        except OSError:
            return
        pending_command = None
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(e, dict):
                    continue
                ts = e.get("created_at")
                if ts is not None:
                    yield {"role": "ts", "ts": ts}
                typ = e.get("type")
                if typ == "USER_INPUT":
                    src = e.get("source")
                    if src and src != "USER_EXPLICIT":
                        if _automation_source(src):
                            yield {"role": "automation"}
                        yield {"role": "drop", "reason": "meta-injected"}
                        continue
                    content = e.get("content")
                    tfields = e.get("truncated_fields")
                    if isinstance(tfields, list) and "content" in tfields:
                        full = _antigravity_full_step_content(path, e.get("step_index"))
                        if full:
                            content = full
                    text = _antigravity_unwrap_user(content)
                    if not text:
                        yield {"role": "drop", "reason": "empty"}
                        continue
                    if _looks_injected(text):
                        yield {"role": "drop", "reason": "injected / pasted"}
                        continue
                    yield {"role": "user", "text": text}
                elif typ == "PLANNER_RESPONSE":
                    calls = e.get("tool_calls")
                    pending_command = None
                    terminal_calls = [call for call in calls if isinstance(call, dict)
                                      and call.get("name") == "run_command"] if isinstance(calls, list) else []
                    if isinstance(calls, list):
                        for call in calls:
                            if isinstance(call, dict) and call.get("name"):
                                event = _antigravity_map_tool(call.get("name"), call.get("args"))
                                event["id"] = call.get("id") or call.get("call_id")
                                if len(terminal_calls) == 1 and call is terminal_calls[0] and not event["id"]:
                                    pending_command = f"antigravity-command-{e.get('step_index')}"
                                    event["id"] = pending_command
                                yield event
                    if not calls and (e.get("status") == "DONE" or e.get("stop_reason") in ("end_turn", "STOP")):
                        yield {"role": "complete"}
                elif typ == "GENERIC" and pending_command and e.get("status") in ("DONE", "ERROR"):
                    output = e.get("content")
                    if isinstance(output, str) and _EXIT_CODE_RE.search(output):
                        yield _result_event(pending_command, output, e.get("status") == "ERROR")
                        pending_command = None
                elif typ in ("TOOL_RESULT", "TOOL_RESPONSE"):
                    call_id = e.get("tool_call_id") or e.get("call_id")
                    yield _result_event(call_id, e.get("output") or e.get("content"),
                                        e.get("is_error"), e.get("exit_code"))


# --- Vercel fx (vercel-labs/fx) ------------------------------------------------------------- #

_DEFAULT_FX_ROOTS = ["~/.fx/sessions"]
_FX_ROOTS = list(_DEFAULT_FX_ROOTS)
_FX_RESERVED_DIRS = {"latest", "v2"}


def _fx_durable_str(val):
    """Decode fx's durable-bytes representation: plain str, or {"encoding":"base64","data":...}."""
    if isinstance(val, str):
        return val
    if isinstance(val, dict) and val.get("encoding") == "base64" and isinstance(val.get("data"), str):
        try:
            raw = base64.b64decode(val["data"], validate=True)
            return raw.decode("utf-8", errors="replace")
        except (ValueError, TypeError):
            return None
    return None


def _fx_resolve_path(fpath, workspace_root):
    """Resolve workspace-relative fx tool paths against workspace_root before home-path scrubbing,
    so read_file('src/a.ts') and edit_file('/Users/.../repo/src/a.ts') match in Context scoring."""
    if not fpath or not isinstance(fpath, str):
        return None
    p = fpath.strip()
    if not p:
        return None
    is_abs = p.startswith("/") or p.startswith("~") or (len(p) > 2 and p[1] == ":" and p[2] in ("/", "\\"))
    if not is_abs and isinstance(workspace_root, str) and workspace_root.strip():
        p = os.path.normpath(os.path.join(workspace_root.strip(), p))
    return _normalize_path(p)


def _fx_read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _fx_child_ids(session_dir):
    """Read subagent/children.json to identify internal child sessions excluded from discovery."""
    cpath = os.path.join(session_dir, "subagent", "children.json")
    if not os.path.isfile(cpath):
        return set()
    try:
        with open(cpath, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return set()
    out = set()
    items = data if isinstance(data, list) else (data.get("children") if isinstance(data, dict) else None)
    if isinstance(items, list):
        for it in items:
            if isinstance(it, str) and it:
                out.add(it)
            elif isinstance(it, dict):
                for k in ("session_id", "id", "child_session_id"):
                    if isinstance(it.get(k), str) and it[k]:
                        out.add(it[k])
    elif isinstance(data, dict):
        for v in data.values():
            if isinstance(v, str) and v:
                out.add(v)
            elif isinstance(v, dict):
                for k in ("session_id", "id", "child_session_id"):
                    if isinstance(v.get(k), str) and v[k]:
                        out.add(v[k])
    return out


def _fx_session_file(session_dir):
    """Return the discovery unit for one fx session dir (checkpoint.json or schema-4 events.jsonl)."""
    manifest = os.path.join(session_dir, "session.json")
    if not os.path.isfile(manifest):
        return None
    ckpt = os.path.join(session_dir, "checkpoint.json")
    if os.path.isfile(ckpt):
        return ckpt
    # Schema-3 directories without a checkpoint keep authority.json; their events.jsonl is
    # write-ahead infrastructure, not a conversation log.
    if os.path.isfile(os.path.join(session_dir, "authority.json")):
        return None
    ev = os.path.join(session_dir, "events.jsonl")
    if not os.path.isfile(ev):
        return None
    meta = _fx_read_json(manifest)
    sv = meta.get("schema_version")
    if isinstance(sv, int) and sv < 4:
        return None
    return ev


def _fx_scan_sessions_root(root):
    if not os.path.isdir(root):
        return []
    candidates = []
    child_ids = set()
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return []
    for name in entries:
        if name.lower() in _FX_RESERVED_DIRS:
            continue
        sdir = os.path.join(root, name)
        if not os.path.isdir(sdir):
            continue
        child_ids.update(_fx_child_ids(sdir))
        sf = _fx_session_file(sdir)
        if sf:
            candidates.append((name, sf))
    return [sf for sid, sf in candidates if sid not in child_ids]


def _fx_map_tool(name, args, workspace_root):
    """Map an fx built-in or MCP tool call to normalized event(s)."""
    n = (name or "").strip().lower()
    if not isinstance(args, dict):
        args = {}
    if n in ("shell", "shell_runner", "shell_process_only", "shell_process_only_runner"):
        action = (args.get("action") or "run").lower()
        if action == "run":
            meta = {"background": True} if args.get("background") else {}
            return [{"role": "tool", "name": "bash", "file": None,
                     "cmd": args.get("command"), "meta": meta}]
        return [{"role": "tool", "name": f"shell_{action}", "file": None, "cmd": None, "meta": {}}]
    if n == "run_command":
        meta = {"background": True} if args.get("background") else {}
        return [{"role": "tool", "name": "bash", "file": None,
                 "cmd": args.get("command"), "meta": meta}]
    if n == "read_file":
        return [{"role": "tool", "name": "read",
                 "file": _fx_resolve_path(args.get("path"), workspace_root),
                 "cmd": None, "meta": {}}]
    if n in ("glob_files", "list_files"):
        return [{"role": "tool", "name": "glob",
                 "file": _fx_resolve_path(args.get("path"), workspace_root),
                 "cmd": None, "meta": {}}]
    if n == "grep_files":
        return [{"role": "tool", "name": "grep",
                 "file": _fx_resolve_path(args.get("path"), workspace_root),
                 "cmd": None, "meta": {}}]
    if n == "write_file":
        return [{"role": "tool", "name": "write",
                 "file": _fx_resolve_path(args.get("path"), workspace_root),
                 "cmd": None, "meta": {}}]
    if n == "edit_file":
        return [{"role": "tool", "name": "edit",
                 "file": _fx_resolve_path(args.get("path"), workspace_root),
                 "cmd": None, "meta": {}}]
    if n == "subagent":
        action = (args.get("action") or "").lower()
        if action == "deny":
            return [{"role": "signal", "name": "permission_denials", "value": 1}]
        if action == "message":
            return [{"role": "tool", "name": "agent", "file": None, "cmd": None, "meta": {}}]
        return [{"role": "tool", "name": f"subagent_{action or 'op'}", "file": None, "cmd": None, "meta": {}}]
    if n == "toolbox":
        run_target = args.get("run")
        if isinstance(run_target, str) and run_target.strip():
            return [{"role": "tool", "name": _denamespace_tool(run_target.strip()),
                     "file": None, "cmd": None, "meta": {}}]
        return [{"role": "tool", "name": "tool_search", "file": None, "cmd": None, "meta": {}}]
    if n in ("web_search", "web_fetch"):
        return [{"role": "tool", "name": n, "file": None, "cmd": None, "meta": {}}]
    fpath = _fx_resolve_path(args.get("path") or args.get("file_path"), workspace_root)
    return [{"role": "tool", "name": _denamespace_tool(n) or "tool", "file": fpath, "cmd": None, "meta": {}}]


class FxAdapter:
    """Vercel fx (vercel-labs/fx) — ~/.fx/sessions/<session-id>/.
    Supports both Schema 4 (fx 0.0.8+: session.json + events.jsonl ConversationEnvelope frames)
    and Schema 3 (fx <= 0.0.7: session.json + checkpoint.json). Excludes child subagent sessions
    registered in subagent/children.json and reserved latest/ & v2/ directories."""

    name = "fx"
    archive_enabled = False   # persistent local store with no auto-deletion TTL
    capabilities = {"prompts": True, "edits": True, "verify": True,
                    "reads": True, "delegation": True}

    @staticmethod
    def _roots():
        return [os.path.expanduser(r) for r in _FX_ROOTS]

    @staticmethod
    def detect():
        return any(_fx_scan_sessions_root(r) for r in FxAdapter._roots())

    @staticmethod
    def owns_file(path):
        return os.path.basename(path) in ("events.jsonl", "checkpoint.json")

    @staticmethod
    def discover(explicit):
        if explicit:
            p = os.path.expanduser(explicit)
            if os.path.isfile(p) and os.path.basename(p) in ("events.jsonl", "checkpoint.json"):
                return [p]
            if not os.path.isdir(p):
                return []
            # Single session directory?
            sf = _fx_session_file(p)
            if sf:
                return [sf]
            # Data root (~/.fx) containing sessions/?
            sub_sessions = os.path.join(p, "sessions")
            if os.path.isdir(sub_sessions):
                return _fx_scan_sessions_root(sub_sessions)
            return _fx_scan_sessions_root(p)
        out = []
        for r in FxAdapter._roots():
            out.extend(_fx_scan_sessions_root(r))
        return sorted(set(out))

    @staticmethod
    def iter_events(path):
        sdir = os.path.dirname(path)
        meta = _fx_read_json(os.path.join(sdir, "session.json"))
        session_id = os.path.basename(sdir) or meta.get("id") or "fx"
        ws = meta.get("workspace_root") or meta.get("origin_workspace_root") or ""
        if os.path.basename(path) == "checkpoint.json":
            ckpt = _fx_read_json(path)
            state = ckpt.get("state") if isinstance(ckpt.get("state"), dict) else {}
            if not ws:
                ws = state.get("workspace_root") or state.get("origin_workspace_root") or ""
            project = os.path.basename(ws.rstrip("/\\")) if isinstance(ws, str) and ws else "fx"
            yield {"role": "session", "project": project or "fx", "session_id": session_id}
            if meta.get("created_at_ms"):
                yield {"role": "ts", "ts": meta["created_at_ms"]}
            history = state.get("history") if isinstance(state.get("history"), list) else []
            for turn in history:
                if not isinstance(turn, dict):
                    continue
                user = turn.get("user")
                if isinstance(user, dict):
                    text = (_fx_durable_str(user.get("text")) or "").strip()
                    if not text:
                        yield {"role": "drop", "reason": "empty"}
                    elif _looks_injected(text):
                        yield {"role": "drop", "reason": "injected / pasted"}
                    else:
                        yield {"role": "user", "text": text}
                execution = turn.get("execution")
                if isinstance(execution, dict):
                    for step in execution.get("tool_steps") or []:
                        if not isinstance(step, dict):
                            continue
                        for call in step.get("tool_calls") or []:
                            if not isinstance(call, dict):
                                continue
                            cname = _fx_durable_str(call.get("name")) or ""
                            cargs = _codex_args(_fx_durable_str(call.get("arguments_json")))
                            for event in _fx_map_tool(cname, cargs, ws):
                                event["id"] = _fx_durable_str(call.get("id") or call.get("call_id"))
                                yield event
                        for res in step.get("tool_results") or []:
                            if isinstance(res, dict):
                                if res.get("created_at_ms"):
                                    yield {"role": "ts", "ts": res["created_at_ms"]}
                                yield _result_event(_fx_durable_str(res.get("call_id") or res.get("tool_call_id")),
                                                    res.get("output") or res.get("result"),
                                                    res.get("is_error"), res.get("exit_code"))
                if turn.get("completed") is True:
                    yield {"role": "complete"}
                dangling = turn.get("tool_call")
                if isinstance(dangling, dict):
                    cname = _fx_durable_str(dangling.get("name")) or ""
                    cargs = _codex_args(_fx_durable_str(dangling.get("arguments_json")))
                    yield from _fx_map_tool(cname, cargs, ws)
            if meta.get("updated_at_ms"):
                yield {"role": "ts", "ts": meta["updated_at_ms"]}
            return

        # Schema 4: events.jsonl
        project = os.path.basename(ws.rstrip("/\\")) if isinstance(ws, str) and ws else "fx"
        yield {"role": "session", "project": project or "fx", "session_id": session_id}
        try:
            fh = open(path, encoding="utf-8")
        except OSError:
            return
        saw_ts = False
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                ts = obj.get("timestamp_ms")
                if ts is not None:
                    saw_ts = True
                    yield {"role": "ts", "ts": ts}
                env = obj.get("event")
                if not isinstance(env, dict) or len(env) != 1:
                    continue
                kind, payload = next(iter(env.items()))
                if not isinstance(payload, dict):
                    continue
                if kind in ("user", "steering"):
                    text = (_fx_durable_str(payload.get("text")) or "").strip()
                    if not text:
                        yield {"role": "drop", "reason": "empty"}
                    elif _looks_injected(text):
                        yield {"role": "drop", "reason": "injected / pasted"}
                    else:
                        yield {"role": "user", "text": text}
                elif kind == "tool_call":
                    tname = _fx_durable_str(payload.get("tool_name")) or ""
                    raw_args = _fx_durable_str(payload.get("arguments_json"))
                    args = _codex_args(raw_args if raw_args is not None else payload.get("arguments"))
                    for event in _fx_map_tool(tname, args, ws):
                        event["id"] = _fx_durable_str(payload.get("call_id") or payload.get("tool_call_id"))
                        yield event
                elif kind == "tool_result":
                    yield _result_event(_fx_durable_str(payload.get("call_id") or payload.get("tool_call_id")),
                                        payload.get("output") or payload.get("result"),
                                        payload.get("is_error"), payload.get("exit_code"))
                elif kind in ("turn_completed", "interrupted"):
                    yield {"role": "complete" if kind == "turn_completed" else "interrupt"}
                    summary = payload.get("turn_summary")
                    if isinstance(summary, dict) and summary.get("started_at_ms"):
                        saw_ts = True
                        yield {"role": "ts", "ts": summary["started_at_ms"]}
        if not saw_ts:
            for k in ("created_at_ms", "updated_at_ms"):
                if meta.get(k):
                    yield {"role": "ts", "ts": meta[k]}


# Registry of available sources. Order matters for auto-detection (claude-code first).
ADAPTERS = {a.name: a for a in (
    ClaudeCodeAdapter, ClaudeDesktopAdapter, CodexAdapter, CursorAdapter,
    AntigravityAdapter, FxAdapter,
)}


def get_adapter(name):
    return ADAPTERS.get(name)


def detect_adapter():
    """First source whose data is present on this machine; claude-code wins ties."""
    for a in ADAPTERS.values():
        try:
            if a.detect():
                return a
        except Exception:
            continue
    return ClaudeCodeAdapter


def parse(files, adapter=None, outcomes=True):
    """Build a Corpus from `files` using `adapter` (default: Claude Code). Source-agnostic:
    it consumes the adapter's normalized event stream and accounts every field the scorers
    depend on, so adding a source never touches this function or the scorers."""
    if adapter is None:
        adapter = ClaudeCodeAdapter
    c = Corpus()
    c.files = len(files)
    c.source = adapter.name

    def _flush(cur):
        # Gap-capped active time is computed per session window; a new `session` header
        # flushes the prior one. Single-header sources (one session per file) flush once at
        # EOF, so their numbers are identical to the old per-file computation.
        ts_in = cur["ts"]
        if len(ts_in) >= 2:
            ts_in.sort()
            c.active_seconds += sum(
                min((ts_in[i + 1] - ts_in[i]).total_seconds(), GAP_CAP_SECONDS)
                for i in range(len(ts_in) - 1)
            )
        elif ts_in:
            ts_in.sort()
        sid = cur["session_id"]
        if cur["timeline"]:
            c.sessions[sid] = {"project": cur["project"], "timeline": cur["timeline"]}
            if ts_in:
                c.session_ts[sid] = ts_in[0]
            if outcomes:
                c.v2_timelines[sid] = cur["v2"]
            c.session_models[sid] = dict(cur["models"])

    def _new_session(project, sid):
        return {"project": project, "session_id": sid, "timeline": [], "ts": [],
                "idx": 0, "clock": None, "v2": [], "calls": defaultdict(list),
                "processes": {}, "models": {}}

    for path in files:
        try:
            c.total_bytes += os.path.getsize(path)
        except OSError:
            pass
        cur = _new_session("default", os.path.splitext(os.path.basename(path))[0])
        for ev in adapter.iter_events(path):
            role = ev.get("role")
            if role == "session":
                _flush(cur)
                cur = _new_session(ev.get("project") or "default",
                                   ev.get("session_id") or cur["session_id"])
                c.projects.add(cur["project"])
                continue
            if role == "ts":
                ts = _parse_ts(ev.get("ts"))
                if ts:
                    cur["clock"] = ts
                    cur["ts"].append(ts)
                    c.first_ts = ts if c.first_ts is None or ts < c.first_ts else c.first_ts
                    c.last_ts = ts if c.last_ts is None or ts > c.last_ts else c.last_ts
                continue
            if role == "tool_result":
                if outcomes:
                    _record_v2_result(cur, ev)
                continue
            if role in ("context_reset", "complete", "interrupt", "automation", "procedure"):
                if outcomes:
                    cur["v2"].append({"kind": role, "ts": cur["clock"], "name": ev.get("name")})
                continue
            if role == "signal":
                c.signals[ev.get("name", "signal")] += int(ev.get("value", 1) or 0)
                continue
            if role == "model":
                # Only the allowlisted label is kept; the raw model id never leaves this line.
                label = _v2_model_label(ev.get("name"))
                if label:
                    cur["models"][label[0]] = label[1]
                continue
            if role == "drop":
                c.user_records += 1
                c.filtered[ev.get("reason", "filtered")] += 1
                continue
            if role == "user":
                c.user_records += 1
                cur["idx"] += 1
                text = ev.get("text", "")
                rec = {"text": text, "project": cur["project"],
                       "session": cur["session_id"], "idx": cur["idx"]}
                c.real_prompts.append(rec)
                cur["timeline"].append({"kind": "prompt", "text": text, "rec": rec})
                if outcomes and not _CONTEXT_RESET_RE.match(text):
                    cur["v2"].append({"kind": "prompt", "text": text, "ts": cur["clock"]})
                continue
            if role == "tool":
                name = ev.get("name", "unknown")
                c.tool_usage[name] += 1
                c.total_tool_calls += 1
                lname = name.lower()
                if lname in DELEGATION_TOOLS:
                    c.delegation_events += 1
                if isinstance(ev.get("meta"), dict) and ev["meta"].get("background"):
                    c.delegation_events += 1
                step = {"kind": "tool", "name": lname, "file": ev.get("file"), "cmd": ev.get("cmd")}
                if isinstance(ev.get("meta"), dict) and ev["meta"].get("checks_result"):
                    step["checks_result"] = True
                cur["timeline"].append(step)
                if outcomes:
                    _record_v2_tool(cur, ev, step)
                continue
        _flush(cur)
    return c


# These patterns match commands that run work or publish it. Read-only commands,
# including ones that print a test command or look at a file, do not count.
_V2_TEST_CMD = re.compile(
    r"^(?:\S*/)?(?:pytest|py\.test|unittest|jest|vitest|mocha|phpunit|rspec|"
    r"playwright test|go test|cargo test|dotnet test|swift test|"
    r"(?:npm|pnpm|yarn|bun|make) (?:run )?(?:test(?:[:\w-]*)|check))(?=\s|$)", re.I)
_V2_BUILD_CMD = re.compile(
    r"^(?:(?:npm|pnpm|yarn|bun|make) (?:run )?(?:build|lint)(?:[:\w-]*)|"
    r"(?:go|cargo|dotnet|swift) (?:build|check)|docker (?:compose )?build|"
    r"(?:\S*/)?(?:tsc|ruff|eslint|flake8|mypy|pre-commit|shellcheck)|"
    r"python[\d.]* -m (?:compileall|py_compile)|php -l)(?=\s|$)", re.I)
_V2_RUN_CMD = re.compile(
    r"^(?:(?:\S*/)?(?:python[\d.]*|node|tsx|deno run|bun|ruby|php|bash|sh) "
    r"(?:-[IuOBqE]+ |--\S+ )*(?:[^\s-]\S*\.(?:py|[cm]?js|ts|rb|php|sh)|-m [\w.]+)(?=\s|$)|"
    r"(?:npm|pnpm|yarn|bun|uv) (?:run )?(?:start|dev)(?=\s|$)|"
    r"docker compose (?:up|run)\b|go run\b|cargo run\b|"
    r"\./[\w./-]+\.sh\b)", re.I)
_V2_RELEASE_CMD = re.compile(
    r"^(?:git (?:-C \S+ )?push(?:\s|$)|gh (?:pr (?:create|merge)|release create)\b|"
    r"(?:npm|pnpm|yarn|cargo|uv|twine) publish\b|twine upload\b|"
    r"(?:npx |pnpm exec )?(?:vercel (?:deploy\b|--prod\b)|wrangler deploy\b|netlify deploy\b)|"
    r"gcloud (?:run|app) deploy\b|fly(?:ctl)? deploy\b)", re.I)
_V2_RUN_WRAPPER = re.compile(r"^(?:(?:\w+=\S+|sudo|npx|uv run|pnpm exec|poetry run)\s+)+")
_V2_COMMAND_HINT = re.compile(
    r"test|build|lint|check|python|node|tsx|deno|bun|ruby|php|bash|curl|"
    r"\bsh\b|\.sh\b|docker|\b(?:dev|start|run|push|deploy|publish|upload)\b|"
    r"\bgh (?:pr|release)\b|tsc|ruff|flake8|mypy|vercel", re.I)
_V2_LOCAL_PAGE_RE = re.compile(r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0|file://)", re.I)
_V2_SPEC_FILE_RE = re.compile(r"(?:^|[/\\])[^/\\]*(?:plan|spec|requirements|brief)[^/\\]*\.(?:md|txt)$", re.I)
_V2_RULE_FILE_RE = re.compile(
    r"(?:^|[/\\])(?:AGENTS\.md|CLAUDE\.md|GEMINI\.md|\.cursorrules)$|"
    r"(?:^|[/\\])(?:\.cursor[/\\]rules|hooks)[/\\]", re.I)


_V2_HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1([^\n]*)\n(.*?)(?:\n[ \t]*\2[ \t]*(?=\n|$)|\Z)", re.S)
# Paths that hold scratch work. Changing them is not a change to the person's project.
_V2_SCRATCH_PATH_RE = re.compile(
    r"^(?:/dev/|/tmp/|/private/tmp/|/private/var/folders/|/var/folders/|\$\{?(?:TMPDIR|CLAUDE_JOB_DIR)\b)|"
    r"/scratchpad(?:/|$)|/\.claude/plans/|/\.claude/projects/[^/]+/memory/|"
    r"/\.gemini/antigravity/brain/|/\.codex/(?:sessions|memories)/|"
    r"(?:^|/)(?:build-output|outputs?|tmp|\.tmp|scratch|\.cache|__pycache__)(?:/|$)", re.I)
# Notes, logs, data dumps and media: a test or a run does not check these.
_V2_PROSE_FILE_RE = re.compile(
    r"\.(?:md|mdx|txt|rst|log|csv|tsv|png|jpe?g|gif|webp|heic|mp4|mov|webm|wav|mp3|m4a|pdf|zip)$", re.I)
_V2_SCRIPT_KIND = (
    ("browser", re.compile(r"shot|snap|capture|render|preview|clip|visual", re.I)),
    ("tests", re.compile(r"test|spec|smoke|e2e", re.I)),
    ("build", re.compile(r"build|compile|lint|typecheck|check|verify|validate", re.I)),
)
_V2_TEXT_FILTERS = {"cat", "echo", "printf", "sed", "awk", "jq", "envsubst", "tr", "cut", "sort",
                    "uniq", "head", "tail", "grep", "rg", "column", "base64"}
_V2_PIPE_FILTERS = _V2_TEXT_FILTERS | {"tee", "wc", "less", "more", "xargs"}
_V2_WRITE_CODE_RE = re.compile(
    r"open\([^)]*['\"][wa]b?\+?['\"]|\.write_(?:text|bytes)\(|writeFileSync\(|"
    r"writeFile\(|\bfs\.(?:writeFile|appendFile)|File\.write\(|shutil\.(?:copy|move)", re.S)
# Files an inline script names as the place it reads or writes: open('x'), Path('x'), p = 'x.md'.
_V2_PATH_LITERAL_RE = re.compile(
    r"(?:\bopen|\bPath|writeFileSync|writeFile|appendFile)\(\s*f?['\"]([^'\"\n]+)['\"]|"
    r"\b\w+\s*=\s*f?['\"]([^'\"\s]+\.[A-Za-z]{1,5})['\"]")
# Any quoted file name, for scripts that write through a helper: append('notes/LOG.md', ...).
_V2_ANY_PATH_LITERAL_RE = re.compile(r"['\"]((?:[\w.~-]+/)*[\w.-]+\.[A-Za-z]{1,5})['\"]")
_V2_SHELL_KEYWORDS = {"do", "then", "else", "elif", "{", "(", "!", "time", "nohup", "exec", "command",
                      "builtin"}
_V2_INTERPRETER_RE = re.compile(r"^(?:\S*/)?(?:python[\d.]*|node|deno|bun|ruby|perl|php|tsx|osascript)$")


_V2_TEMPDIR_RE = re.compile(r"\b(?:tempfile|mkdtemp|mkstemp|TemporaryDirectory|NamedTemporaryFile|tmp_path|os\.tmpdir)\b")


def _v2_scratch_path(path):
    return bool(_V2_SCRATCH_PATH_RE.search(path or ""))


def _v2_unwrap(words):
    """Drop shell keywords, variable assignments and wrappers in front of the real command."""
    words = list(words)
    while words:
        head = words[0]
        if head in _V2_SHELL_KEYWORDS or re.match(r"^[A-Za-z_]\w*=", head):
            words.pop(0)
        elif head in ("sudo", "env", "npx", "nice", "caffeinate"):
            words.pop(0)
        elif head == "timeout" or head == "gtimeout":
            words.pop(0)
            while words and (words[0].startswith("-") or re.match(r"^\d+[smh]?$", words[0])):
                words.pop(0)
        elif head in ("uv", "poetry", "pnpm") and len(words) > 1 and words[1] in ("run", "exec"):
            del words[:2]
        else:
            break
    return words


@functools.lru_cache(maxsize=8192)
def _v2_shell(command):
    """What one shell command does: checks it runs, files it changes, and releases.

    Read-only commands (cat, ls, grep, git status, sed -n) change nothing, writes to scratch
    folders and /dev/null are ignored, and an inline script that writes files is a change,
    not a check."""
    empty = {"checks": (), "release": False, "edit": False, "targets": (), "runs": (), "masked": False,
             "edit_first": False}
    if not isinstance(command, str) or not command.strip():
        return empty
    bodies = []

    def keep_marker(match):
        bodies.append(match.group(4))
        return "<<HEREDOC%d%s\n" % (len(bodies) - 1, match.group(3))

    text = _V2_HEREDOC_RE.sub(keep_marker, command)
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars="();<>|&\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return empty
    checks, targets, runs = [], [], []
    edit = release = edit_first = False
    variables = {}
    segments, segment = [], []
    for token in tokens + [";"]:
        if re.fullmatch(r"[;&|()\n]+", token):
            segments.append((segment, token))
            segment = []
        else:
            segment.append(token)
    masked = False
    cwd = ""

    def expand(path):
        return re.sub(r"\$\{?([A-Za-z_]\w*)\}?", lambda m: variables.get(m.group(1), m.group(0)), path)

    def scratch(path):
        path = expand(path)
        if cwd and not path.startswith(("/", "~", "$")):
            path = cwd.rstrip("/") + "/" + path
        return _v2_scratch_path(path)

    for position, (segment, separator) in enumerate(segments):
        if checks and segment and not masked:
            # A later command decides the exit status, so an earlier check's own status is hidden.
            masked = segments[position - 1][1] != "&&" or masked_next
        masked_next = separator not in ("&&",) and bool(checks)
        words, redirects, heredocs = [], [], []
        i = 0
        while i < len(segment):
            word = segment[i]
            if word in (">", ">>", "&>", ">|", "&>>") and i + 1 < len(segment):
                if words and re.fullmatch(r"\d", words[-1]):
                    words.pop()
                redirects.append(segment[i + 1])
                i += 2
                continue
            if word in (">&", "<&", "<") and i + 1 < len(segment):
                if word == ">&" and words and re.fullmatch(r"\d", words[-1]):
                    words.pop()
                i += 2
                continue
            if word in ("<<", "<<-") and i + 1 < len(segment):
                marker = re.match(r"HEREDOC(\d+)", segment[i + 1])
                if marker:
                    heredocs.append(bodies[int(marker.group(1))])
                i += 2
                continue
            if word.startswith("<<HEREDOC"):
                heredocs.append(bodies[int(re.match(r"<<HEREDOC(\d+)", word).group(1))])
                i += 1
                continue
            words.append(word)
            i += 1
        for name, value in [w.split("=", 1) for w in words if re.match(r"^[A-Za-z_]\w*=", w)]:
            variables[name] = value
        words = _v2_unwrap(words)
        if not words:
            continue

        head = os.path.basename(words[0])
        if head == "cd":
            target = expand(words[1]) if len(words) > 1 else "~"
            cwd = target if target.startswith(("/", "~", "$")) or not cwd else cwd.rstrip("/") + "/" + target
            continue
        args = [w for w in words[1:]]
        written = [expand(r) for r in redirects if not r.startswith("&")]
        if head in _V2_TEXT_FILTERS or head == "tee":
            if head == "tee":
                written += [expand(a) for a in args if not a.startswith("-")]
            changed = [path for path in written if not scratch(path)]
            if head == "sed" and any(re.match(r"^-[A-Za-z]*i", a) or a.startswith("--in-place") for a in args):
                scripted = any(a in ("-e", "-f") or re.match(r"^-[A-Za-z]*[ef]$", a) for a in args)
                files = [expand(a) for k, a in enumerate(args) if a and not a.startswith("-")
                         and not (k and args[k - 1] in ("-e", "-f"))]
                files = files if scripted else files[1:]
                changed += [path for path in files if not scratch(path)] or ([] if files else ["?"])
            if changed:
                edit = True
                targets += changed
            continue
        if head == "perl" and any(re.match(r"^-\w*i", a) for a in args):
            edit = True
            targets.append("?")
            continue
        if head in ("cp", "mv", "rm", "rsync", "ln", "install", "unzip", "tar", "mkdir", "touch", "chmod"):
            paths = [expand(a) for a in args if not a.startswith("-")]
            if head in ("cp", "rsync", "install", "ln"):
                paths = paths[-1:]
            elif head in ("mkdir", "touch", "chmod", "tar", "unzip"):
                paths = []
            changed = [path for path in paths if not scratch(path)]
            if changed:
                edit = True
                targets += changed
            continue
        if head in ("apply_patch", "patch"):
            edit = True
            targets.append("?")
            continue
        if head == "git":
            sub = [a for a in args if not a.startswith("-")]
            verb = sub[0] if sub else ""
            if (verb in ("apply", "am", "merge", "rebase", "cherry-pick", "pull", "revert", "restore")
                    or (verb == "stash" and sub[1:2] in (["pop"], ["apply"]))
                    or (verb == "reset" and "--hard" in args)
                    or (verb == "checkout" and "--" in args)):
                edit = True
                targets.append("?")
        if _V2_INTERPRETER_RE.match(head):
            inline = heredocs or ("-" in args[:1]) or any(a in ("-c", "-e", "--eval") for a in args[:2])
            script = "\n".join(heredocs) + " ".join(args)
            if inline:
                if _V2_WRITE_CODE_RE.search(script):
                    # Files named in the script, else the paths it was given, else unknown.
                    given = [a for k, a in enumerate(args) if a != "-" and not a.startswith("-")
                             and not (k and args[k - 1] in ("-c", "-e", "--eval"))]
                    in_scratch = bool(given) and all(scratch(a) for a in given)
                    named = ([a or b for a, b in _V2_PATH_LITERAL_RE.findall(script)] or given
                             or _V2_ANY_PATH_LITERAL_RE.findall(script)
                             or ([] if _V2_TEMPDIR_RE.search(script) else ["."]))
                    # A script handed only scratch folders works there unless it names a full path.
                    files = [path for path in named if not scratch(path)
                             and not (in_scratch and not path.startswith(("/", "~")))]
                    if files:
                        edit = True
                        targets += ["?" if path == "." else path for path in files]
                continue
        if "/node_modules/.bin/" in "/" + words[0]:
            words = [head] + words[1:]
        cmd = " ".join(words)
        script = None
        if head in ("bash", "sh", "zsh") and args and not args[0].startswith("-"):
            script = args[0]
        elif "/" in words[0] and not _V2_INTERPRETER_RE.match(head) and not re.match(
                r"^(?:/usr/|/bin/|/sbin/|/opt/homebrew/|/Applications/|/System/|/Library/)", words[0]):
            script = words[0]
        if written and head not in ("curl", "wget"):
            changed = [path for path in written if not scratch(path)]
            if changed and not _V2_INTERPRETER_RE.match(head):
                edit = True
                targets += changed
        # Ignore wrapper tracing, dry runs, and commands that only display help.
        if re.search(r"(?:^|\s)(?:--dry-run|--help|--version|--listTests|--collect-only)(?:\s|$)", cmd):
            continue
        if _V2_RELEASE_CMD.match(cmd):
            edit_first |= not release and edit
            release = True
        if (_V2_TEST_CMD.match(cmd) or re.match(
                r"^(?:\S*/)?python[\d.]* (?:-\w+ )*-m (?:pytest|unittest)\b", cmd)):
            checks.append("tests")
        elif _V2_BUILD_CMD.match(cmd):
            checks.append("build")
        elif head in ("curl", "wget") and _V2_LOCAL_PAGE_RE.search(cmd):
            checks.append("browser")
        elif script:
            # A project's own script: name it by what it says it does (test.sh, build.sh, screenshot.sh).
            if not scratch(script):
                stem = os.path.splitext(os.path.basename(script))[0]
                checks.append(next((kind for kind, pattern in _V2_SCRIPT_KIND if pattern.search(stem)), "run"))
                runs.append(os.path.basename(script))
        elif _V2_RUN_CMD.match(cmd):
            target = next((a for a in words[1:] if not a.startswith("-")), "")
            if not scratch(target):
                checks.append("run")
                runs.append(os.path.basename(expand(target)))
    # edit_first: a change came before the release in this command (edit && git push).
    return {"checks": tuple(dict.fromkeys(checks)), "release": release, "edit": edit, "masked": masked,
            "targets": tuple(targets), "runs": tuple(runs), "edit_first": edit_first}


def _v2_command_actions(command):
    result = _v2_shell(command)
    return list(result["checks"]), result["release"]


def _v2_result_payload(raw):
    """Read the small result envelope. The report keeps counts, never tool output."""
    if isinstance(raw, str) and raw.startswith("{"):
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
    meta = raw.get("metadata") if isinstance(raw, dict) else None
    if not isinstance(meta, dict):
        meta = {}
    if isinstance(raw, dict):
        meta = dict(raw, **meta)
        output = "\n".join(_result_text(raw[key]) for key in ("stdout", "stderr", "output", "text", "message")
                           if key in raw)
    else:
        output = _result_text(raw)
    if isinstance(raw, list) and any(isinstance(block, dict) and block.get("type") in ("image", "image_url")
                                     for block in raw):
        meta = dict(meta, image=True)
    return output, meta


_V2_HANDOFF_TOOLS = {
    "agent", "task", "workflow", "spawn_agent", "delegate_task", "subagent_spawn",
    "subagent_start", "invoke_subagent", "swarm",
}
_V2_WAIT_TOOLS = {"wait", "wait_agent", "t3_thread_wait", "subagent_wait", "subagent_join"}
_V2_TOOL_FAILURE_RE = re.compile(
    r"^\s*(?:Error(?:[:\s]|$)|Failed to\b|Permission denied\b|User rejected\b)", re.I)
_V2_JOIN_RE = re.compile(r"\b(?:completed|finished|succeeded|done)\b", re.I)
_V2_BACKGROUND_STARTED_RE = re.compile(
    r"^\s*(?:Command running in background with ID|Async agent launched successfully)\b", re.I)
_V2_PASS_MARK_RE = re.compile(r"\b(?:pass(?:ed|es)?|success(?:ful)?|succeeded|ok|green|all good)\b", re.I)
_V2_ERROR_MARK_RE = re.compile(
    r"Traceback \(most recent call last\)|^\s*(?:\w+Error|Error|error(?:\[\w+\])?|FAILED|FAIL)\b[:!]?|"
    r"command not found|npm ERR!|^panic:|Segmentation fault|Uncaught \w+", re.M)
# "3 failed" or "FAILED", but not "0 failed" or "no failures".
_V2_FAIL_WORD_RE = re.compile(r"(?<!\b0 )(?<!\bno )\bfail(?:ed|ures?)?\b", re.I)
_V2_LAUNCH_RE = re.compile(r"\b(?:launched|spawned|running|pending|in progress)\b", re.I)


def _v2_joined_handoff(call, output, meta):
    if meta.get("status") in ("completed", "finished", "succeeded"):
        return True
    if call["background"] or call["name"] in ("spawn_agent", "delegate_task", "subagent_spawn"):
        return bool(_V2_JOIN_RE.search(output[:500]) and not _V2_LAUNCH_RE.search(output[:500]))
    if call["name"] in _V2_WAIT_TOOLS:
        return bool(_V2_JOIN_RE.search(output[:500]))
    # A synchronous handoff returns work in its own result.
    return bool(output.strip() and not _V2_LAUNCH_RE.search(output[:500]))


def _record_v2_tool(cur, event, step):
    name = step["name"]
    meta = event.get("meta") or {}
    seen = cur.setdefault("seen_calls", set())
    marker = (event.get("id"), name, step.get("file"))
    if event.get("id") and event.get("id") != "cursor-inline" and marker in seen:
        # Some logs store one call twice, even after its result (the copy may add a cd prefix).
        return
    seen.add(marker)
    shell = _v2_shell(step["cmd"]) if name == "bash" else _v2_shell(None)
    checks, release = list(shell["checks"]), shell["release"]
    browser = (BROWSER_CHECK_RE.fullmatch(_denamespace_tool(name))
               and (name != "browser_subagent" or step.get("checks_result")))
    if browser:
        checks.append("browser")
    if name in ("deploy_project", "publish_site", "create_pull_request", "pull_request_create",
                "merge_pull_request", "push_files"):
        release = True
    tool = dict(step, kind="tool_use", ts=cur["clock"], checks=checks, release=release,
                background=bool(meta.get("background") or meta.get("async")),
                rejected=meta.get("decision") == "rejected",
                task=meta.get("task"), procedure=meta.get("procedure"), id=event.get("id"),
                process=meta.get("process"), rule_text=meta.get("rule_text"),
                waiting=meta.get("waiting"), masked=shell["masked"], runs=shell["runs"],
                agent_type=meta.get("agent_type"), late_edit=release and not shell["edit_first"])
    if cur["v2"] and tool["id"] and cur["v2"][-1].get("id") == tool["id"]:
        # Codex maps one patch to several edited files for v1. It is still one action.
        tool["same_call"] = True
    cur["v2"].append(tool)
    if tool["id"]:
        cur["calls"][tool["id"]].append(tool)


def _record_v2_result(cur, event):
    call_id = event.get("id")
    calls = cur["calls"].pop(call_id, []) if call_id else []
    if not calls:
        return
    call = calls[0]
    if call["process"] is not None:
        original = cur["processes"].pop(str(call["process"]), None)
        if original:
            calls = original
            call = original[0]
    if not (call["checks"] or call.get("background") or call["name"] in _V2_HANDOFF_TOOLS
            or call["name"] in _V2_WAIT_TOOLS or call["name"] in EDIT_TOOLS or call["release"]
            or (call["name"] == "read" and _V2_SPEC_FILE_RE.search(call["file"] or ""))):
        return
    output, meta = _v2_result_payload(event.get("output"))
    if isinstance(event.get("meta"), dict):
        meta = dict(meta, **event["meta"])
    process = _POLL_SESSION_RE.search(output[:512])
    if process:
        cur["processes"][process.group(1)] = calls
        return
    if (meta.get("background_id") or meta.get("status") == "async_launched"
            or _V2_BACKGROUND_STARTED_RE.search(output[:300])):
        # The work continues in the background. Its notification carries the real result.
        cur["calls"][call_id] = calls
        return
    if meta.get("running") is True or meta.get("status") in ("running", "pending"):
        return
    code = event.get("exit_code")
    if code is None:
        code = meta.get("exit_code", meta.get("exitCode"))
    try:
        code = int(code) if code is not None else None
    except (ValueError, TypeError):
        code = None
    error = event.get("error")
    if error is None:
        error = meta.get("is_error", meta.get("isError"))
    if meta.get("status") in ("error", "failed", "cancelled") or _V2_TOOL_FAILURE_RE.search(output[:500]):
        error = True
    checks = call["checks"]
    if checks or call["release"]:
        if checks and call.get("masked"):
            # A pipe or a later command hides the check's exit status. Read its output instead.
            outcome = parse_command_outcome(output, None, None, is_verify=True, strict=True)
            if outcome["verify_status"] == "pass" and not outcome["tests_passed"]:
                outcome["verify_status"] = "unknown"
            if outcome["verify_status"] == "unknown" and output.strip() and not outcome["tests_passed"]:
                if _V2_ERROR_MARK_RE.search(output) or _V2_FAIL_WORD_RE.search(output):
                    outcome["verify_status"] = "fail"
                elif "tests" not in checks or _V2_PASS_MARK_RE.search(output):
                    outcome["verify_status"] = "pass"
            if error and outcome["verify_status"] != "fail":
                outcome["verify_status"] = "unknown"
        else:
            outcome = parse_command_outcome(output, error, code, is_verify=bool(checks), strict=True)
            if (checks and outcome["verify_status"] == "pass" and "tests" not in checks
                    and _V2_ERROR_MARK_RE.search(output)):
                outcome["verify_status"] = "fail"
        code = outcome["exit_code"]
        status = outcome["verify_status"]
    else:
        status = None
    event_record = {"kind": "outcome", "ts": cur["clock"], "call": call,
                    "status": status, "failed": bool(error) or code not in (None, 0),
                    "completed": bool(output.strip() or meta.get("image")) or error is not None or code is not None}
    if (call["name"] == "read" and _V2_SPEC_FILE_RE.search(call["file"] or "")
            and not event_record["failed"]):
        event_record["brief"] = _v2_brief_parts(output)
    if call["name"] in _V2_HANDOFF_TOOLS or call["name"] in _V2_WAIT_TOOLS:
        event_record["joined"] = _v2_joined_handoff(call, output, meta)
        child = meta.get("agent_id") or meta.get("childThreadId") or meta.get("task_id")
        if not child and output.startswith("{"):
            try:
                child = json.loads(output).get("agent_id")
            except (ValueError, AttributeError):
                pass
        if isinstance(child, str):
            event_record["child"] = child
    if event_record["failed"]:
        for item in calls:
            if item["name"] not in _V2_HANDOFF_TOOLS:
                item["rejected"] = True
    cur["v2"].append(event_record)


# --------------------------------------------------------------------------- #
# Scoring helpers
# --------------------------------------------------------------------------- #

def squash(x, target):
    """Saturating curve: hitting `target` maxes the signal; exceeding adds nothing."""
    if target <= 0:
        return 0.0
    return max(0.0, min(1.0, x / target))


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _run_fingerprint(corpus):
    """A stable hash of THIS run's de-contaminated prompt set. It binds an AI analysis
    (the Opus-stage skill map) to the exact data it was written from, so a stale or
    foreign ``analysis.json`` — e.g. left over from a previous run or another person on a
    machine that reuses the fixed ``~/.claude/insight/`` paths — carries a different
    fingerprint and is refused at merge time. This is what stops one person's written
    verdict from ever rendering inside someone else's report."""
    h = hashlib.sha256()
    for p in sorted(corpus.real_prompts, key=lambda r: (r["session"], r["idx"])):
        h.update(f"{p['session']}\x1f{p['idx']}\x1f{p['text']}\x1e".encode("utf-8"))
    h.update(f"|n={len(corpus.real_prompts)}".encode("utf-8"))
    return h.hexdigest()[:16]


def _is_action_prompt(text):
    return bool(ACTION_VERB.search(text))


def _has_constraint(text):
    return bool(CONSTRAINT_CUE.search(text) and (ACTION_VERB.search(text) or _DIRECTIVE_CONSTRAINT_RE.search(text)))


def _has_intent(text):
    if INTENT_CUE.search(text):
        return True
    return bool(_CAUSAL_PORQUE_RE.search(text) and not _QUESTION_PORQUE_RE.search(text))


# --------------------------------------------------------------------------- #
# The five dimensions - each returns (score_0_100, detail_dict, evidence_list)
# --------------------------------------------------------------------------- #

def score_direction(corpus):
    prompts = corpus.real_prompts
    n = len(prompts)
    if n == 0:
        return 0.0, {"n": 0}, []
    constraint = artifact = intent = 0
    weak_examples = []
    for p in prompts:
        t = p["text"]
        has_artifact = bool(ARTIFACT_RE.search(t))
        has_constraint = _has_constraint(t)
        has_intent = _has_intent(t)
        artifact += 1 if has_artifact else 0
        constraint += 1 if has_constraint else 0
        intent += 1 if has_intent else 0
        if _is_action_prompt(t) and not (has_artifact or has_constraint or has_intent) and len(t) < 120:
            weak_examples.append(p)
    constraint_rate = constraint / n
    artifact_rate = artifact / n
    intent_rate = intent / n
    # front-loading: penalize rules first revealed via a high-info correction
    corr = _find_corrections(corpus)
    new_rule_corrections = sum(1 for x in corr if x["high_info"])
    action_prompts = max(1, sum(1 for p in prompts if _is_action_prompt(p["text"])))
    front_loading = 1 - clamp(new_rule_corrections / action_prompts, 0, 1)
    score = 100 * (
        0.30 * squash(constraint_rate, 0.45)
        + 0.20 * squash(artifact_rate, 0.45)
        + 0.25 * squash(intent_rate, 0.30)
        + 0.25 * front_loading
    )
    detail = {
        "n": n, "constraint_rate": constraint_rate, "artifact_rate": artifact_rate,
        "intent_rate": intent_rate, "front_loading": front_loading,
    }
    return score, detail, weak_examples[:6]


def _iter_sessions(corpus):
    for sid, s in corpus.sessions.items():
        yield sid, s["project"], s["timeline"]


def _find_corrections(corpus):
    """Correction turns: short rejections that follow an assistant action, praise-guarded."""
    out = []
    sess_src = getattr(corpus, "session_source", None) or {}
    for sid, project, timeline in _iter_sessions(corpus):
        saw_tool = False
        for ev in timeline:
            if ev["kind"] == "tool":
                saw_tool = True
                continue
            t = ev["text"]
            head = t[:160]
            if CORRECTION_CUE.search(head) and not PRAISE_CUE.search(head) and saw_tool:
                high_info = bool(
                    re.search(r"\d", t) or ARTIFACT_RE.search(t) or len(t.split()) >= 8
                    or _has_intent(t)
                )
                item = {"session": sid, "project": project, "text": t, "high_info": high_info}
                src = (ev.get("rec") or {}).get("source") or sess_src.get(sid)
                if src:
                    item["source"] = src
                out.append(item)
            saw_tool = False  # reset: correction must directly follow an action turn
    return out


def score_iteration(corpus):
    prompts = corpus.real_prompts
    n = len(prompts)
    corr = _find_corrections(corpus)
    k = len(corr)
    if n == 0:
        return 50.0, {"n": 0, "corrections": 0}, []
    rate = k / n
    specificity = (sum(1 for x in corr if x["high_info"]) / k) if k else 1.0
    score = 100 * (0.6 * (1 - clamp(rate / CORRECTION_RATE_CEILING, 0, 1)) + 0.4 * specificity)
    low_info = [x for x in corr if not x["high_info"]]
    # Confidence is keyed on prompt count n (the opportunity count), NOT correction count k:
    # a user with many clean prompts and zero corrections has STRONG evidence of good iteration,
    # so it must not be shrunk toward 50 as if it were "no data".
    detail = {"n": n, "corrections": k, "correction_rate": rate, "specificity": specificity}
    return score, detail, low_info[:4]


def score_context(corpus):
    total_edits = 0
    grounded = 0
    blind_examples = []
    sess_src = getattr(corpus, "session_source", None) or {}
    for sid, project, timeline in _iter_sessions(corpus):
        read_paths = set()
        edited_paths = set()
        written_paths = set()   # files the agent authored this session (grounded to edit)
        for ev in timeline:
            if ev["kind"] != "tool":
                continue
            name, fpath = ev["name"], ev.get("file")
            if name in READ_TOOLS and fpath:
                read_paths.add(fpath)
            elif name in EDIT_TOOLS:
                total_edits += 1
                if not fpath:
                    grounded += 1  # can't attribute; don't penalize
                    continue
                is_new_write = (name == "write" and fpath not in read_paths and fpath not in edited_paths)
                # grounded if it was read, OR authored earlier this session, OR is being created now
                if fpath in read_paths or fpath in written_paths or is_new_write:
                    grounded += 1
                else:
                    item = {"session": sid, "project": project, "file": fpath}
                    if sid in sess_src:
                        item["source"] = sess_src[sid]
                    blind_examples.append(item)
                if name == "write":
                    written_paths.add(fpath)
                edited_paths.add(fpath)
    if total_edits == 0:
        return 50.0, {"n": 0, "grounded": 0, "total_edits": 0, "rate": None}, []
    rate = grounded / total_edits
    score = 100 * squash(rate, 0.85)
    return score, {"n": total_edits, "grounded": grounded, "total_edits": total_edits, "rate": rate}, blind_examples[:4]


def score_verification(corpus):
    episodes = 0
    verified = 0
    teardown_bonus = 0
    unverified_examples = []
    sess_src = getattr(corpus, "session_source", None) or {}
    for sid, project, timeline in _iter_sessions(corpus):
        open_ep = False
        ep_files = []
        for ev in timeline:
            if ev["kind"] == "prompt":
                # A verify-seeking prompt or pasted human test/output evidence closes an open episode.
                if open_ep and (_VERIFY_PROMPT_RE.search(ev["text"]) or _VERIFY_EVIDENCE_RE.search(ev["text"])):
                    verified += 1
                    open_ep = False
                continue
            name = ev["name"]
            cmd = ev.get("cmd") or ""
            if name in EDIT_TOOLS:
                if not open_ep:
                    open_ep = True
                    episodes += 1
                    ep_files = []
                if ev.get("file"):
                    ep_files.append(os.path.basename(ev["file"]))
            elif name == "bash":
                if TEARDOWN_RE.search(cmd):
                    teardown_bonus = 5
                if open_ep and VERIFY_RE.search(cmd):
                    verified += 1
                    open_ep = False
            elif (open_ep and BROWSER_CHECK_RE.match(name or "")
                  and (name != "browser_subagent" or ev.get("checks_result"))):
                # looking at the running result in a browser or screenshot checks the change.
                # (Re-reading the file you just edited does not: it can't show the change works.)
                verified += 1
                open_ep = False
        if open_ep:
            item = {"session": sid, "project": project,
                    "files": ", ".join(sorted(set(ep_files))[:3]) or "files"}
            if sid in sess_src:
                item["source"] = sess_src[sid]
            unverified_examples.append(item)
    if episodes == 0:
        return 50.0, {"n": 0, "episodes": 0, "verified": 0, "rate": None}, []
    rate = verified / episodes
    score = min(100, 100 * squash(rate, 0.60) + teardown_bonus)
    return score, {"n": episodes, "episodes": episodes, "verified": verified, "rate": rate,
                   "teardown_bonus": teardown_bonus}, unverified_examples[:4]


def score_toolcraft(corpus):
    total = corpus.total_tool_calls
    if total == 0:
        return 0.0, {"n": 0, "distinct": 0, "evenness": 0.0, "delegation_events": 0}, []
    # Collapse case-variant duplicates (e.g. "Bash" vs "bash") for an honest distinct count.
    merged = Counter()
    for name, cnt in corpus.tool_usage.items():
        merged[name.lower()] += cnt
    distinct = len(merged)
    breadth = squash(distinct / 20, 1.0)
    # Shannon evenness of the usage distribution.
    counts = list(merged.values())
    H = -sum((x / total) * math.log(x / total) for x in counts if x > 0)
    evenness = (H / math.log(distinct)) if distinct > 1 else 0.0
    active_hours = max(corpus.active_seconds / 3600, 0.5)
    delegation = squash(corpus.delegation_events / active_hours, 2.0)
    score = 100 * (0.45 * breadth + 0.30 * evenness + 0.25 * delegation)
    detail = {"n": total, "distinct": distinct, "evenness": evenness,
              "delegation_events": corpus.delegation_events}
    return score, detail, []


# --------------------------------------------------------------------------- #
# Aggregate: confidence shrinkage, overall score, band, archetype
# --------------------------------------------------------------------------- #

def shrink(score, n, target_n):
    c = min(1.0, n / target_n) if target_n else 1.0
    return 50 + (score - 50) * c, c


def band_for(score):
    for name, lo, hi, meaning in BANDS:
        if lo <= score <= hi:
            return name, meaning
    return BANDS[-1][0], BANDS[-1][3]


def _cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def classify_archetype(dim_scores, delegation_score):
    """Nearest-prototype over your DRIVING-STYLE vector, with a margin guard.

    The vector adds a Delegation axis and is AGENCY-WEIGHTED: axes you control
    (Direction, Iteration, Toolcraft, Delegation) count fully, while axes the agent
    mostly drives on its own (Verification, Context) are heavily discounted — so the
    archetype reflects how *you* drive, not Claude's built-in habits.
    """
    scores = dict(dim_scores)
    scores["Delegation"] = delegation_score
    V = [scores[ax] for ax in ARCHETYPE_AXES]
    names = list(PROTOTYPES.keys())
    mat = [PROTOTYPES[n]["vec"] for n in names]
    # z-score each axis across prototypes + the user vector, then apply agency weights
    cols = list(zip(*(mat + [V])))
    means = [statistics.mean(col) for col in cols]
    stds = [statistics.pstdev(col) or 1.0 for col in cols]
    w = [AGENCY[ax] for ax in ARCHETYPE_AXES]

    def zw(vec):
        return [w[i] * (v - means[i]) / stds[i] for i, v in enumerate(vec)]

    vz = zw(V)
    sims = sorted(((round(_cosine(vz, zw(PROTOTYPES[n]["vec"])), 3), n) for n in names), reverse=True)
    top_sim, top = sims[0]
    second_sim, second = sims[1]
    blended = (top_sim - second_sim) < ARCHETYPE_MARGIN
    second_short = second.replace("The ", "")
    article = "an" if second_short[:1] in "AEIOU" else "a"
    return {
        "primary": top, "primary_sim": top_sim, "secondary": second, "secondary_sim": second_sim,
        "blended": blended, "all": sims, "delegation_score": round(delegation_score),
        "label": f"{PROTOTYPES[top]['emoji']} {top}" + (f", with {article} {second_short} streak" if blended else ""),
        "blurb": PROTOTYPES[top]["blurb"],
    }


# --------------------------------------------------------------------------- #
# Analysis orchestration
# --------------------------------------------------------------------------- #

def _measurable_dims(capabilities):
    """Which dimensions a source can honestly observe. None -> all (the Claude Code default).
    An unobservable dimension is excluded and the weights renormalize over the rest — it is
    never scored as 0 and never guessed: honesty over coverage."""
    if not capabilities:
        return list(WEIGHTS)
    cap = capabilities
    out = []
    if cap.get("prompts", True):
        out += ["Direction", "Iteration"]
    if cap.get("verify", True) and cap.get("edits", True):
        out.append("Verification")
    if cap.get("reads", True) and cap.get("edits", True):
        out.append("Context")
    if any(cap.get(k, True) for k in ("edits", "verify", "reads", "delegation")):
        out.append("Toolcraft")   # tool breadth is observable whenever tool use is observable
    return [n for n in WEIGHTS if n in out]   # keep canonical order


def analyze(corpus, capabilities=None):
    raw, detail, evidence = {}, {}, {}
    for name, fn in (("Direction", score_direction), ("Verification", score_verification),
                     ("Context", score_context), ("Iteration", score_iteration),
                     ("Toolcraft", score_toolcraft)):
        s, d, ev = fn(corpus)
        raw[name], detail[name], evidence[name] = s, d, ev

    shrunk, conf = {}, {}
    for name in raw:
        shrunk[name], conf[name] = shrink(raw[name], detail[name].get("n", 0), TARGET_N[name])

    measurable = _measurable_dims(capabilities)
    na_dims = [n for n in WEIGHTS if n not in measurable]
    wsum = sum(WEIGHTS[n] for n in measurable) or 1.0
    overall_raw = round(sum(WEIGHTS[n] * raw[n] for n in measurable) / wsum)
    overall = round(sum(WEIGHTS[n] * shrunk[n] for n in measurable) / wsum)
    band, band_meaning = band_for(overall)
    # Delegation is a user-driven archetype axis (handoffs per active hour).
    active_hours = max(corpus.active_seconds / 3600, 0.5)
    delegation_score = 100 * squash(corpus.delegation_events / active_hours, 2.0)
    archetype = classify_archetype(shrunk, delegation_score)

    # length distribution of real prompts (context only)
    lens = [len(p["text"]) for p in corpus.real_prompts]
    words = [len(p["text"].split()) for p in corpus.real_prompts]
    dist = {}
    if lens:
        dist = {
            "median_chars": int(statistics.median(lens)),
            "mean_chars": int(statistics.mean(lens)),
            "median_words": int(statistics.median(words)),
            "under_80_pct": round(100 * sum(1 for L in lens if L < 80) / len(lens)),
        }

    return {
        "raw": raw, "shrunk": shrunk, "conf": conf, "detail": detail, "evidence": evidence,
        "overall_raw": overall_raw, "overall": overall, "band": band, "band_meaning": band_meaning,
        "archetype": archetype, "dist": dist, "fingerprint": _run_fingerprint(corpus),
        "measurable": measurable, "na_dims": na_dims,
    }


def merge_corpora(entries):
    """Merge per-source corpora into one, tagging every real prompt (and its timeline rec —
    same object, preserving the parse() identity invariant) with its source. Session ids
    live in disjoint namespaces per source; a collision is disambiguated with a source prefix."""
    m = Corpus()
    m.session_source = {}   # session_id -> source name (report/evidence provenance)
    for source, c in entries:
        m.files += c.files
        m.projects |= c.projects
        m.total_bytes += c.total_bytes
        m.user_records += c.user_records
        m.filtered += c.filtered
        m.tool_usage += c.tool_usage
        m.total_tool_calls += c.total_tool_calls
        m.delegation_events += c.delegation_events
        m.active_seconds += c.active_seconds
        m.signals += c.signals
        for ts in (c.first_ts, c.last_ts):
            if ts:
                m.first_ts = ts if m.first_ts is None or ts < m.first_ts else m.first_ts
                m.last_ts = ts if m.last_ts is None or ts > m.last_ts else m.last_ts
        for sid, sess in c.sessions.items():
            key = sid if sid not in m.sessions else f"{source}:{sid}"
            timeline = []
            for ev in sess["timeline"]:
                if ev.get("kind") == "prompt":
                    rec = dict(ev["rec"], source=source, session=key)
                    m.real_prompts.append(rec)
                    timeline.append({"kind": "prompt", "text": ev["text"], "rec": rec})
                else:
                    timeline.append(ev)
            m.sessions[key] = {"project": sess["project"], "timeline": timeline}
            m.session_source[key] = source
            if sid in c.v2_timelines:
                m.v2_timelines[key] = c.v2_timelines[sid]
            if sid in getattr(c, "session_ts", {}):
                m.session_ts[key] = c.session_ts[sid]
            if sid in getattr(c, "session_caps", {}):
                m.session_caps[key] = c.session_caps[sid]
            if sid in getattr(c, "session_models", {}):
                m.session_models[key] = c.session_models[sid]
        # prompts from sessions whose timeline never made it into c.sessions don't exist:
        # parse() only records prompts through timelines, so the rebuild above is complete.
    return m


def analyze_combined(entries):
    """ONE score and ONE profile across every source, assembled honestly: each dimension is
    scored over the merged data of only the sources that can observe it (per their
    capability masks), so e.g. Codex's read-less edits can never fake 'ungrounded' Context.
    Evidence volume then drives the same per-dimension confidence shrinkage as ever.

    `entries` is a list of dicts: {"source": str, "corpus": Corpus, "caps": dict,
    "overall": int, "band": str} (per-source overall/band ride along for the report's
    source-mix panel). Returns (merged_corpus, result) shaped exactly like analyze()'s."""
    full = merge_corpora([(e["source"], e["corpus"]) for e in entries])
    caps_by_source = {e["source"]: e["caps"] for e in entries}
    for sid, src in getattr(full, "session_source", {}).items():
        if src in caps_by_source:
            full.session_caps[sid] = caps_by_source[src]
    subs = {}   # frozenset of source names -> merged sub-corpus (cache)

    def corpus_for(dim):
        obs = [e for e in entries if dim in _measurable_dims(e["caps"])]
        if not obs:
            return None, []
        names = frozenset(e["source"] for e in obs)
        if len(obs) == len(entries):
            return full, obs
        if names not in subs:
            subs[names] = merge_corpora([(e["source"], e["corpus"]) for e in obs])
        return subs[names], obs

    raw, detail, evidence = {}, {}, {}
    contributors = {}
    for name, fn in (("Direction", score_direction), ("Verification", score_verification),
                     ("Context", score_context), ("Iteration", score_iteration),
                     ("Toolcraft", score_toolcraft)):
        sub, obs = corpus_for(name)
        contributors[name] = [e["source"] for e in obs]
        if sub is None:
            raw[name], detail[name], evidence[name] = 0.0, {"n": 0}, []
            continue
        s, d, ev = fn(sub)
        raw[name], detail[name], evidence[name] = s, d, ev

    shrunk, conf = {}, {}
    for name in raw:
        shrunk[name], conf[name] = shrink(raw[name], detail[name].get("n", 0), TARGET_N[name])

    measurable = [n for n in WEIGHTS if contributors.get(n)]
    na_dims = [n for n in WEIGHTS if n not in measurable]
    wsum = sum(WEIGHTS[n] for n in measurable) or 1.0
    overall_raw = round(sum(WEIGHTS[n] * raw[n] for n in measurable) / wsum)
    overall = round(sum(WEIGHTS[n] * shrunk[n] for n in measurable) / wsum)
    band, band_meaning = band_for(overall)
    active_hours = max(full.active_seconds / 3600, 0.5)
    delegation_score = 100 * squash(full.delegation_events / active_hours, 2.0)
    archetype = classify_archetype(shrunk, delegation_score)

    lens = [len(p["text"]) for p in full.real_prompts]
    words = [len(p["text"].split()) for p in full.real_prompts]
    dist = {}
    if lens:
        dist = {
            "median_chars": int(statistics.median(lens)),
            "mean_chars": int(statistics.mean(lens)),
            "median_words": int(statistics.median(words)),
            "under_80_pct": round(100 * sum(1 for L in lens if L < 80) / len(lens)),
        }

    sources_out = []
    for e in entries:
        srow = {"source": e["source"], "overall": e["overall"], "band": e["band"],
                "real_prompts": len(e["corpus"].real_prompts),
                "sessions": e["corpus"].files,
                "active_hours": round(e["corpus"].active_seconds / 3600, 1),
                "not_measurable": [n for n in WEIGHTS
                                   if n not in _measurable_dims(e["caps"])]}
        if isinstance(e.get("dims"), dict):
            srow["dims"] = e["dims"]
        sources_out.append(srow)

    result = {
        "raw": raw, "shrunk": shrunk, "conf": conf, "detail": detail, "evidence": evidence,
        "overall_raw": overall_raw, "overall": overall, "band": band, "band_meaning": band_meaning,
        "archetype": archetype, "dist": dist, "fingerprint": _run_fingerprint(full),
        "measurable": measurable, "na_dims": na_dims,
        # Combined-mode extras (absent from single-source results):
        "combined": True,
        "dim_sources": contributors,
        "sources": sources_out,
    }
    return full, result


def build_action_plan(corpus, result):
    """Growth cards ranked by impact = (target - score) * weight. The teaching copy
    comes from SKILL_TEACH; user-specific evidence comes from result['evidence']."""
    TARGET = 85
    dims = result.get("measurable") or list(WEIGHTS)   # never coach an unmeasured dimension
    cards = []
    for name in dims:
        score = result["shrunk"][name]
        impact = (TARGET - score) * WEIGHTS[name]
        cards.append({"dim": name, "score": round(score), "impact": impact,
                      "weak": result["evidence"].get(name, []),
                      "detail": result["detail"][name]})
    cards.sort(key=lambda c: c["impact"], reverse=True)
    # strength callout = highest shrunk score
    strength = max(dims, key=lambda n: result["shrunk"][n])
    return cards, strength


def _shortest_action_prompt(corpus):
    cands = [p["text"] for p in corpus.real_prompts if _is_action_prompt(p["text"]) and len(p["text"]) < 40]
    return min(cands, key=len) if cands else None


def _best_prompts(corpus, limit=3):
    """Pick up to `limit` real prompts that already demonstrate strong AI-fluency habits
    (at least 2 concrete anchors: named file/symbol, explicit rule, stated why, or built-in
    verification check). Deterministic, prefers prompts that landed cleanly without an
    immediate follow-up correction and spans distinct projects/tools."""
    followed_by_corr = set()
    for sid, _, timeline in _iter_sessions(corpus):
        last_prompt_key = None
        saw_tool = False
        for ev in timeline:
            if ev["kind"] == "tool":
                saw_tool = True
                continue
            t = ev["text"]
            head = t[:160]
            if saw_tool and CORRECTION_CUE.search(head) and not PRAISE_CUE.search(head) and last_prompt_key:
                followed_by_corr.add(last_prompt_key)
            rec = ev.get("rec") or {}
            last_prompt_key = (rec.get("session", sid), rec.get("idx"))
            saw_tool = False

    scored = []
    for p in corpus.real_prompts:
        t = p["text"].strip()
        if len(t) < 40 or len(t) > 700:
            continue
        head = t[:80]
        if CORRECTION_CUE.search(head) and not PRAISE_CUE.search(head):
            continue
        habits = []
        if ARTIFACT_RE.search(t):
            habits.append("Named target")
        if CONSTRAINT_CUE.search(t) and ACTION_VERB.search(t):
            habits.append("Clear rule")
        if INTENT_CUE.search(t):
            habits.append("Stated why")
        if _VERIFY_PROMPT_RE.search(t) or VERIFY_RE.search(t):
            habits.append("Built-in check")
        if len(habits) < 2:
            continue
        clean_turn = (p["session"], p["idx"]) not in followed_by_corr
        sweet_len = 70 <= len(t) <= 320
        rank = (len(habits), int(clean_turn), int(sweet_len), min(len(t), 350))
        scored.append((rank, p, habits))

    scored.sort(key=lambda x: (x[0], x[1]["session"], x[1]["idx"]), reverse=True)
    picked, seen_text, seen_proj = [], set(), set()

    def _emit(p, habits):
        item = {
            "text": _scrub_paths(p["text"].strip()[:420]),
            "project": _project_label(p["project"]),
            "habits": habits,
        }
        if p.get("source"):
            item["source"] = p["source"]
        return item

    # First pass: maximize diversity across projects/tools.
    for _, p, habits in scored:
        if len(picked) >= limit:
            break
        key_text = p["text"].strip().lower()
        proj_key = (p.get("source") or "", p["project"])
        if key_text in seen_text or proj_key in seen_proj:
            continue
        seen_text.add(key_text)
        seen_proj.add(proj_key)
        picked.append(_emit(p, habits))

    # Second pass: fill remaining slots if all best prompts came from one project.
    for _, p, habits in scored:
        if len(picked) >= limit:
            break
        key_text = p["text"].strip().lower()
        if key_text in seen_text:
            continue
        seen_text.add(key_text)
        picked.append(_emit(p, habits))

    return picked


def build_evidence(corpus, result, cards, archive_info=None, source=None, capabilities=None):
    """Serialize a de-contaminated EVIDENCE bundle for the two-model analysis pipeline
    (Sonnet 4.6 explores it; Opus 4.8 analyzes it against the bundled AI-fluency
    framework). It contains your real prompts/behavior with home paths scrubbed, and is
    git-ignored. Deterministic (no randomness) so runs are reproducible."""
    prompts = corpus.real_prompts
    sample, seen = [], set()

    def add(p):
        k = (p["session"], p["idx"])
        if k in seen:
            return
        seen.add(k)
        item = {"text": _scrub_paths(p["text"][:600]), "project": _project_label(p["project"]),
                "chars": len(p["text"])}
        if p.get("source"):
            item["source"] = p["source"]   # combined runs tag each prompt with its tool
        sample.append(item)

    by_len = sorted(prompts, key=lambda p: len(p["text"]))
    for p in by_len[:6]:                 # the terse nudges
        add(p)
    for p in by_len[-14:]:               # the rich, intent-carrying prompts
        add(p)
    stride = max(1, len(prompts) // 20)  # an even spread through the timeline
    for p in prompts[::stride]:
        if len(sample) >= 50:
            break
        add(p)

    def clean_ex(items):
        out = []
        for e in items or []:
            if not isinstance(e, dict):
                continue
            c = {}
            if e.get("text"):
                c["text"] = _scrub_paths(str(e["text"])[:300])
            if e.get("file"):
                c["file"] = os.path.basename(str(e["file"]))
            if e.get("files"):
                c["files"] = str(e["files"])
            if e.get("project"):
                c["project"] = _project_label(e["project"])
            if e.get("source"):
                c["source"] = str(e["source"])
            if c:
                out.append(c)
        return out

    span_days = (corpus.last_ts - corpus.first_ts).days if corpus.first_ts and corpus.last_ts else 0
    a = result["archetype"]
    bundle_sources = result.get("sources") if result.get("combined") else None
    return {
        "schema": "claude-insight-evidence/1",
        # Additive multi-source fields (schema stays /1 for backward compatibility):
        "source": source or "claude-code",
        "capabilities": capabilities or {"prompts": True, "edits": True, "verify": True,
                                         "reads": True, "delegation": True},
        "not_measurable": result.get("na_dims", []),
        # Combined runs: per-source sub-scores + which sources fed each dimension.
        **({"sources": bundle_sources, "dim_sources": result.get("dim_sources")}
           if bundle_sources else {}),
        "meta": {
            "sessions": corpus.files, "projects": len(corpus.projects),
            "real_prompts": len(prompts), "user_records": corpus.user_records,
            "filtered_noise": dict(corpus.filtered),
            "span_days": span_days,
            "active_hours": round(corpus.active_seconds / 3600, 1),
            "archive": archive_info,
            "prompt_distribution": result["dist"],
            # Binds any analysis produced from this bundle back to this exact run; the
            # analysis stage must echo it so a stale/foreign analysis can be refused.
            "run_fingerprint": result.get("fingerprint"),
        },
        "scores": {
            "overall": result["overall"], "overall_raw": result["overall_raw"],
            "band": result["band"], "weights": WEIGHTS,
            "dimensions_raw": {k: round(v) for k, v in result["raw"].items()},
            "dimensions_adjusted": {k: round(v) for k, v in result["shrunk"].items()},
            "confidence": {k: round(v, 2) for k, v in result["conf"].items()},
            "dimension_names": DISPLAY_NAMES,
        },
        "dimension_detail": result["detail"],
        "archetype": {"primary": a["primary"], "secondary": a["secondary"],
                      "blended": a.get("blended")},
        "behavior": {
            "sample_prompts": sample,
            "strong_examples": _best_prompts(corpus),
            "weak_examples": {c["dim"]: clean_ex(c["weak"]) for c in cards},
            "tool_usage": dict(corpus.tool_usage),
            "delegation_events": corpus.delegation_events,
            "signals": dict(corpus.signals),
        },
    }


def _dots_html(level):
    """Render a 1-5 visual segmented level meter."""
    try:
        lvl = max(0, min(5, int(level)))
    except (TypeError, ValueError):
        lvl = 0
    return '<span class="segs" aria-label="Level ' + str(lvl) + ' of 5">' + "".join(
        f'<i class="{"on" if i < lvl else ""}"></i>' for i in range(5)
    ) + '</span>'


def _svg_gauge(score, band, raw, hero_srcline=""):
    """Precision 240-degree open arc gauge with band boundary ticks (40/55/70/85)."""
    cx, cy, r = 100.0, 96.0, 72.0
    a_start, sweep = 150.0, 240.0

    def pt(deg, rad=r):
        t = math.radians(deg)
        return cx + rad * math.cos(t), cy + rad * math.sin(t)

    def arc(pct):
        pct = max(0.0, min(100.0, float(pct)))
        span = sweep * (pct / 100.0)
        x0, y0 = pt(a_start)
        x1, y1 = pt(a_start + span)
        large = 1 if span > 180.0 else 0
        return f"M {x0:.1f} {y0:.1f} A {r:.1f} {r:.1f} 0 {large} 1 {x1:.1f} {y1:.1f}"

    ticks = []
    for bound in (40, 55, 70, 85):
        deg = a_start + sweep * (bound / 100.0)
        x0, y0 = pt(deg, r - 6)
        x1, y1 = pt(deg, r + 6)
        ticks.append(f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="var(--bg)" stroke-width="2"/>')

    next_note = "Top tier"
    for name, lo, _, _ in BANDS:
        if score < lo:
            pts = lo - score
            next_note = f"{pts} pt{'s' if pts != 1 else ''} to {name}"
            break

    fill_path = (f'<path d="{arc(max(score, 1))}" fill="none" stroke="var(--accent)" '
                 f'stroke-width="11" stroke-linecap="round"/>') if score > 0 else ""
    return (
        f'<div class="gauge-wrap">'
        f'<svg viewBox="0 0 200 156" class="gauge-svg" role="img" aria-label="Fluency score {score} out of 100">'
        f'<path d="{arc(100)}" fill="none" stroke="var(--track)" stroke-width="11" stroke-linecap="round"/>'
        f'{fill_path}{"".join(ticks)}'
        f'<text x="100" y="96" text-anchor="middle" class="g-num">{score}</text>'
        f'<text x="100" y="114" text-anchor="middle" class="g-sub">/ 100</text>'
        f'<text x="100" y="138" text-anchor="middle" class="g-band">{_esc(band)}</text>'
        f'</svg>'
        f'<div class="g-meta"><span>{_esc(next_note)}</span><span>raw {raw} · adj {score}</span></div>'
        f'{hero_srcline}'
        f'</div>'
    )


def _svg_radar(result):
    """5-axis fluency pentagon radar (inline SVG) vs. the 85-pt target ring.
    Masked (not measurable) axes are omitted from the polygon and marked '—' — never faked as 0."""
    axes = [("Direction", "Briefing"), ("Verification", "Verify"), ("Context", "Context"),
            ("Iteration", "Iteration"), ("Toolcraft", "Toolcraft")]
    na_set = set(result.get("na_dims") or [])
    cx, cy, R = 160.0, 118.0, 80.0
    angles = [-90 + i * 72 for i in range(5)]

    def pt(deg, frac):
        t = math.radians(deg)
        return cx + R * frac * math.cos(t), cy + R * frac * math.sin(t)

    rings = []
    for frac in (0.25, 0.50, 0.75, 1.0):
        pts = " ".join(f"{pt(a, frac)[0]:.1f},{pt(a, frac)[1]:.1f}" for a in angles)
        rings.append(f'<polygon points="{pts}" fill="none" stroke="var(--line)" stroke-width="1"/>')
    tgt_pts = " ".join(f"{pt(a, 0.85)[0]:.1f},{pt(a, 0.85)[1]:.1f}" for a in angles)
    rings.append(f'<polygon points="{tgt_pts}" fill="none" stroke="var(--ok)" stroke-width="1" stroke-dasharray="3 3" opacity="0.55"/>')

    spokes = []
    for a in angles:
        x1, y1 = pt(a, 1.0)
        spokes.append(f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="var(--line)" stroke-width="1"/>')

    poly_pts = []
    dots = []
    labels = []
    for i, (key, short_lbl) in enumerate(axes):
        a = angles[i]
        lx, ly = pt(a, 1.22)
        if i == 0:
            anc, dy = "middle", -3
        elif i in (1, 2):
            anc, dy = "start", 4
        else:
            anc, dy = "end", 4

        if key in na_set:
            labels.append(
                f'<text x="{lx:.1f}" y="{ly + dy:.1f}" text-anchor="{anc}" class="r-lbl na">'
                f'{short_lbl} —</text>'
            )
            continue

        sc = round(result["shrunk"][key])
        vx, vy = pt(a, max(0.06, sc / 100.0))
        poly_pts.append(f"{vx:.1f},{vy:.1f}")
        dot_col = "var(--ok)" if sc >= 75 else ("var(--warn)" if sc < 55 else "var(--accent)")
        dots.append(f'<circle cx="{vx:.1f}" cy="{vy:.1f}" r="4.5" fill="{dot_col}" stroke="var(--surface)" stroke-width="1.5"/>')
        labels.append(
            f'<text x="{lx:.1f}" y="{ly + dy:.1f}" text-anchor="{anc}" class="r-lbl">'
            f'{short_lbl} <tspan class="r-val">{sc}</tspan></text>'
        )

    poly = (f'<polygon points="{" ".join(poly_pts)}" fill="var(--accent-soft)" '
            f'stroke="var(--accent)" stroke-width="2" stroke-linejoin="round"/>') if len(poly_pts) >= 3 else ""

    return (
        f'<div class="radar-wrap">'
        f'<div class="panel-k">Fluency shape <span class="legend-t">--- 85 target</span></div>'
        f'<svg viewBox="0 0 320 236" class="radar-svg" role="img" aria-label="Five-dimension fluency radar">'
        f'{"".join(rings)}{"".join(spokes)}{poly}{"".join(dots)}{"".join(labels)}'
        f'</svg></div>'
    )


def _impact_chart_html(cards):
    """Visual score-upside bars showing exact overall points available per weak dimension."""
    gains = [(c["dim"], round(c["impact"], 1), c["score"]) for c in cards if c["impact"] > 0.4]
    if not gains:
        return ('<div class="impact-box"><div class="panel-k">Score upside</div>'
                '<p class="muted-sm">Every measured dimension is at or above the 85-pt mastery target.</p></div>')
    max_g = max(g for _, g, _ in gains) or 1.0
    rows = []
    for dim, pts, sc in gains[:4]:
        w = max(6, round(100 * pts / max_g))
        tone = "bad" if sc < 55 else "warn"
        rows.append(
            f'<div class="imp-row">'
            f'<span class="imp-n">{_esc(disp(dim))}</span>'
            f'<span class="imp-tr"><i class="{tone}" style="width:{w}%"></i></span>'
            f'<span class="imp-v">+{pts:.1f} pts</span>'
            f'</div>'
        )
    return (
        '<div class="impact-box">'
        '<div class="panel-k">Score upside <span class="muted-sm">(pts to 85 target)</span></div>'
        + "".join(rows) + '</div>'
    )


def _prompt_anatomy_html(result):
    """4-column visual target-bullet strip for the observable prompt & verification rates."""
    dd = result["detail"].get("Direction") or {}
    vd = result["detail"].get("Verification") or {}
    na_set = set(result.get("na_dims") or [])
    metrics = [
        ("Named target", "File, symbol, or path", dd.get("artifact_rate"), 0.45),
        ("Clear rule", "Constraint or boundary", dd.get("constraint_rate"), 0.45),
        ("Stated why", "Goal or context", dd.get("intent_rate"), 0.30),
    ]
    if "Verification" not in na_set and vd.get("rate") is not None:
        metrics.append(("Verified edits", "Test, build, or check", vd.get("rate"), 0.60))
    else:
        cd = result["detail"].get("Iteration") or {}
        metrics.append(("Specific fixes", "Symptom + rule", cd.get("specificity"), 0.75))

    tiles = []
    for label, sub, rate, target in metrics:
        if rate is None:
            pct, bar_w, hit = "—", 0, False
        else:
            p = round(rate * 100)
            pct = f"{p}%"
            bar_w = min(100, p)
            hit = rate >= target
        tgt_x = round(target * 100)
        tone = "ok" if hit else ("warn" if (rate or 0) >= target * 0.5 else "bad")
        tiles.append(
            f'<div class="anat">'
            f'<div class="anat-top"><span class="anat-l">{_esc(label)}</span>'
            f'<span class="anat-v {tone}">{pct}</span></div>'
            f'<div class="bullet"><i class="{tone}" style="width:{bar_w}%"></i>'
            f'<b class="tick" style="left:{tgt_x}%" title="Target {tgt_x}%"></b></div>'
            f'<div class="anat-s">{_esc(sub)} · target {tgt_x}%</div>'
            f'</div>'
        )
    return '<div class="anat-grid">' + "".join(tiles) + '</div>'


def _data_visuals_html(corpus):
    """Three compact side-by-side data charts: Signal-vs-Noise bar, Prompt Length mix, Top Tools."""
    # 1. Signal vs Noise stacked bar
    real_n = len(corpus.real_prompts)
    total_u = max(1, corpus.user_records)
    real_pct = round(100 * real_n / total_u)
    noise_items = corpus.filtered.most_common(4)
    segs = [f'<i class="seg-real" style="width:{max(real_pct, 2 if real_n else 0)}%" title="Real prompts: {real_n:,}"></i>']
    legend = [f'<span><b class="sw real"></b><b>{real_n:,}</b> real prompts ({real_pct}%)</span>']
    palette = ("n1", "n2", "n3", "n4")
    for idx, (k, v) in enumerate(noise_items):
        p = round(100 * v / total_u)
        segs.append(f'<i class="seg-{palette[idx]}" style="width:{max(p, 1)}%" title="{_esc(k)}: {v:,}"></i>')
        legend.append(f'<span><b class="sw {palette[idx]}"></b><b>{v:,}</b> {_esc(k)}</span>')
    noise_card = (
        '<div class="viz-card">'
        '<div class="panel-k">Signal vs. filtered noise</div>'
        f'<div class="stack-bar">{"".join(segs)}</div>'
        f'<div class="stack-leg">{"".join(legend)}</div>'
        '</div>'
    )

    # 2. Prompt length distribution (<80 / 80-200 / >200 chars)
    lens = [len(p["text"]) for p in corpus.real_prompts]
    tot_p = max(1, len(lens))
    short_n = sum(1 for L in lens if L < 80)
    mid_n = sum(1 for L in lens if 80 <= L <= 200)
    long_n = sum(1 for L in lens if L > 200)
    sp, mp, lp = round(100 * short_n / tot_p), round(100 * mid_n / tot_p), round(100 * long_n / tot_p)
    med = int(statistics.median(lens)) if lens else 0
    len_card = (
        '<div class="viz-card">'
        f'<div class="panel-k">Prompt length mix <span class="muted-sm">median {med} chars</span></div>'
        f'<div class="stack-bar">'
        f'<i class="seg-n2" style="width:{sp}%" title="Short (<80): {short_n}"></i>'
        f'<i class="seg-acc" style="width:{mp}%" title="Focused (80-200): {mid_n}"></i>'
        f'<i class="seg-real" style="width:{lp}%" title="Detailed (>200): {long_n}"></i>'
        f'</div>'
        f'<div class="stack-leg">'
        f'<span><b class="sw n2"></b><b>{sp}%</b> short (&lt;80)</span>'
        f'<span><b class="sw acc"></b><b>{mp}%</b> focused (80–200)</span>'
        f'<span><b class="sw real"></b><b>{lp}%</b> detailed (&gt;200)</span>'
        f'</div></div>'
    )

    # 3. Top 6 tools bar chart (case-folded across sources so Bash/bash and Edit/edit merge)
    merged_tools = Counter()
    nice_name = {}
    for tname, cnt in corpus.tool_usage.items():
        key = tname.lower()
        merged_tools[key] += cnt
        if key not in nice_name or (tname[:1].isupper() and not nice_name[key][:1].isupper()):
            nice_name[key] = tname
    top_tools = merged_tools.most_common(6)
    if top_tools:
        mx = top_tools[0][1] or 1
        trows = []
        for key, cnt in top_tools:
            lbl = nice_name.get(key, key)
            w = max(4, round(100 * cnt / mx))
            trows.append(
                f'<div class="tbar"><span>{_esc(lbl[:16])}</span>'
                f'<b><i style="width:{w}%"></i></b><em>{cnt:,}</em></div>'
            )
        tools_body = "".join(trows)
    else:
        tools_body = '<p class="muted-sm">No tool calls recorded in these logs.</p>'
    tools_card = (
        '<div class="viz-card">'
        f'<div class="panel-k">Top tools <span class="muted-sm">{corpus.total_tool_calls:,} calls · {corpus.delegation_events} delegations</span></div>'
        f'{tools_body}</div>'
    )

    return f'<div class="viz-grid">{noise_card}{len_card}{tools_card}</div>'


def _analysis_section_html(analysis, dim_html=""):
    """Render the unified AI-authored 4D skill map in a clean 2x2 editorial grid,
    with compact Tufte bullet-chart dimension rows nested underneath."""
    if not analysis or not isinstance(analysis, dict):
        return ""
    cards = []
    for s in analysis.get("skill_map") or []:
        if not isinstance(s, dict):
            continue
        comp = _esc(s.get("competency", "?"))
        lvl = s.get("level", "?")
        label = _esc(s.get("level_label", ""))
        summ = _esc(s.get("summary", ""))
        nxt = _esc(s.get("next_move", ""))
        ev = "".join(f'<li>“{_esc(str(x)[:160])}”</li>' for x in (s.get("evidence") or [])[:2])
        cards.append(
            f'<div class="comp-card">'
            f'<div class="comp-h"><b>{comp}</b>'
            f'<span class="comp-lvl">{_dots_html(lvl)}<span class="pill">L{_esc(lvl)} · {label}</span></span></div>'
            f'<p class="comp-s">{summ}</p>'
            + (f'<ul class="mini-ev">{ev}</ul>' if ev else "")
            + (f'<div class="comp-next"><span>Next →</span> {nxt}</div>' if nxt else "")
            + '</div>'
        )
    parts = [
        '<section><h3>Skill map — analyzed against the AI Fluency framework</h3>',
        f'<div class="comp-grid">{"".join(cards)}</div>',
    ]
    strengths = analysis.get("strengths") or []
    if strengths:
        pills = "".join(f'<span class="str-chip">✓ {_esc(s)}</span>' for s in strengths[:4])
        parts.append(f'<div class="str-strip"><span class="str-k">Strengths</span>{pills}</div>')
    if dim_html:
        parts.append('<div class="subh">Behind the map — 5 measured dimensions <span class="muted-sm">(target 85)</span></div>' + dim_html)
    parts.append('<p class="foot-note">4D levels by Claude Opus 4.8 (explored by Sonnet 4.6) from de-contaminated evidence; scores computed deterministically.</p>')
    parts.append('</section>')
    return "".join(parts)


# Human-friendly source labels for the report.
NICE_SOURCE = {"claude-code": "Claude Code", "claude-desktop": "Cowork (Claude desktop)",
               "codex": "Codex / ChatGPT app", "cursor": "Cursor",
               "antigravity": "Antigravity", "fx": "Vercel fx"}


def _dim_sources_note(result, name, n_sources):
    """'measured from: …' provenance on a combined report's dimension row (only when it
    is NOT fed by every source — the common all-sources case needs no callout)."""
    dim_sources = result.get("dim_sources") or {}
    feeding = dim_sources.get(name) or []
    if not feeding or n_sources <= 1 or len(feeding) == n_sources:
        return ""
    names = ", ".join(NICE_SOURCE.get(s, s) for s in feeding)
    return f'<span class="wt"> · {_esc(names)}</span>'


def _highlight_prompt_html(text):
    """Wrap Target, Rule, Why, and Check cues inside a prompt with <mark> spans while
    keeping .textContent identical so copyPrompt() still copies clean plain text."""
    if not text:
        return ""
    spans = []
    # Priority 0: Targets (backticks/files/paths) — if a backtick holds a test cmd, tag as Check!
    for m in ARTIFACT_RE.finditer(text):
        seg = m.group(0)
        if VERIFY_RE.search(seg) and not re.search(r"^[\w./\-]+\.(py|ts|tsx|js|jsx|css|html|md|json|go|rs|php)$", seg, re.I):
            spans.append((0, m.start(), m.end(), "hl-v", "Built-in check"))
        else:
            spans.append((0, m.start(), m.end(), "hl-t", "Named target"))
    # Priority 1: Verification phrases / commands
    for rx in (_VERIFY_PROMPT_RE, VERIFY_RE):
        for m in rx.finditer(text):
            spans.append((1, m.start(), m.end(), "hl-v", "Built-in check"))
    # Priority 2: Intent ("why")
    for m in INTENT_CUE.finditer(text):
        spans.append((2, m.start(), m.end(), "hl-w", "Stated why"))
    # Priority 3: Constraints ("rule")
    for m in CONSTRAINT_CUE.finditer(text):
        spans.append((3, m.start(), m.end(), "hl-r", "Clear rule"))

    spans.sort(key=lambda x: (x[0], -(x[2] - x[1]), x[1]))
    chosen = []
    for prio, st, en, cls, title in spans:
        if en <= st:
            continue
        if any(not (en <= c[0] or st >= c[1]) for c in chosen):
            continue
        chosen.append((st, en, cls, title))
    chosen.sort(key=lambda x: x[0])

    out = []
    pos = 0
    for st, en, cls, title in chosen:
        if st > pos:
            out.append(_esc(text[pos:st]))
        out.append(f'<mark class="{cls}" title="{title}">{_esc(text[st:en])}</mark>')
        pos = en
    if pos < len(text):
        out.append(_esc(text[pos:]))
    return "".join(out)


def _subcorpus_analyze(corpus, sids, fallback_caps=None, light_shrink=False):
    """Score a subset of sessions cleanly using the exact same dimension scorers and
    per-session capability masks (so Codex sessions never poison Context)."""
    sid_set = set(sids)
    sess_caps = getattr(corpus, "session_caps", None) or {}

    def make_sub(filter_dim=None):
        sub = Corpus()
        for sid in sid_set:
            sess = corpus.sessions.get(sid)
            if not sess:
                continue
            caps = sess_caps.get(sid) or fallback_caps or {}
            if filter_dim and filter_dim not in _measurable_dims(caps):
                continue
            sub.files += 1
            sub.projects.add(sess["project"])
            tl = []
            for ev in sess["timeline"]:
                if ev.get("kind") == "prompt":
                    rec = ev["rec"]
                    sub.real_prompts.append(rec)
                    tl.append(ev)
                elif ev.get("kind") == "tool":
                    nm = ev["name"]
                    sub.tool_usage[nm] += 1
                    sub.total_tool_calls += 1
                    if nm in DELEGATION_TOOLS:
                        sub.delegation_events += 1
                    tl.append(ev)
            sub.sessions[sid] = {"project": sess["project"], "timeline": tl}
        return sub

    full_sub = make_sub(None)
    if not full_sub.real_prompts:
        return None
    full_sub.active_seconds = max(1800.0, len(full_sub.real_prompts) * 60.0)

    raw, shrunk, measurable = {}, {}, []
    for name, fn in (("Direction", score_direction), ("Verification", score_verification),
                     ("Context", score_context), ("Iteration", score_iteration),
                     ("Toolcraft", score_toolcraft)):
        dsub = make_sub(name)
        if not dsub.real_prompts:
            continue
        dsub.active_seconds = max(1800.0, len(dsub.real_prompts) * 60.0)
        sc, det, _ = fn(dsub)
        n = det.get("n", 0)
        if n == 0 and name in ("Context", "Verification"):
            continue
        tgt = max(4, TARGET_N[name] // 3) if light_shrink else TARGET_N[name]
        sh, _ = shrink(sc, n, tgt)
        raw[name] = sc
        shrunk[name] = sh
        measurable.append(name)

    if not measurable:
        return None
    wsum = sum(WEIGHTS[n] for n in measurable) or 1.0
    overall = round(sum(WEIGHTS[n] * shrunk[n] for n in measurable) / wsum)
    corr = _find_corrections(full_sub)
    corr_rate = round(100 * len(corr) / max(1, len(full_sub.real_prompts)))
    return {
        "overall": overall,
        "prompts": len(full_sub.real_prompts),
        "corr_rate": corr_rate,
        "dims": {k: round(shrunk[k]) for k in measurable},
    }


def _trajectory_chart_html(corpus, result, fallback_caps=None, history=None):
    """Inline SVG score-trajectory sparkline across chronological session buckets."""
    ts_map = getattr(corpus, "session_ts", None) or {}
    dated = [(ts_map[sid], sid) for sid in corpus.sessions if sid in ts_map]
    dated.sort(key=lambda x: x[0])

    points = []
    if len(dated) >= 3 and (dated[-1][0] - dated[0][0]).days >= 1:
        # Group into up to 6 balanced chronological buckets so noisy 1-prompt days coalesce.
        k_buckets = min(6, max(3, len(dated) // 2))
        buckets = [[] for _ in range(k_buckets)]
        t0 = dated[0][0].timestamp()
        span = max(1.0, dated[-1][0].timestamp() - t0)
        for ts, sid in dated:
            idx = min(k_buckets - 1, int(((ts.timestamp() - t0) / span) * k_buckets))
            buckets[idx].append((ts, sid))
        for b in buckets:
            if not b:
                continue
            stat = _subcorpus_analyze(corpus, [sid for _, sid in b], fallback_caps, light_shrink=True)
            if stat:
                lbl = b[0][0].strftime("%b %-d") if sys.platform != "win32" else b[0][0].strftime("%b %d")
                points.append((lbl, stat["overall"], stat["prompts"]))

    # Fall back to prior saved snapshot trajectory if sessions lacked dates
    span_days = (dated[-1][0] - dated[0][0]).days if dated else 0
    mode_lbl = f"{span_days}d" if span_days >= 1 else "span"
    if len(points) < 3 and history and len(history) >= 2:
        points = [(h.get("label", "?"), int(h.get("overall", 0)), int(h.get("prompts", 0)))
                  for h in history[-8:]]
        mode_lbl = f"{len(points)} runs"

    if len(points) < 3:
        return (
            '<div class="viz-card">'
            '<div class="panel-k">Score trajectory</div>'
            '<p class="muted-sm" style="margin-top:10px">Build across 3+ days to unlock your chronological score trajectory.</p>'
            '</div>'
        )

    W, H = 340, 128
    px0, px1, py0, py1 = 26, W - 20, 18, H - 24
    lo = max(0, min(p[1] for p in points) - 12)
    hi = min(100, max(p[1] for p in points) + 10)
    if hi - lo < 25:
        mid = (hi + lo) / 2
        lo, hi = max(0, mid - 15), min(100, mid + 15)

    def xy(i, val):
        x = px0 + (px1 - px0) * (i / max(1, len(points) - 1))
        y = py1 - (py1 - py0) * ((val - lo) / max(1.0, hi - lo))
        return x, y

    coords = [xy(i, p[1]) for i, p in enumerate(points)]
    line_d = " ".join(f"{'M' if i == 0 else 'L'} {x:.1f} {y:.1f}" for i, (x, y) in enumerate(coords))
    area_d = f"{line_d} L {coords[-1][0]:.1f} {py1:.1f} L {coords[0][0]:.1f} {py1:.1f} Z"
    _, base_y = xy(0, result["overall"])

    dots = []
    for i, ((x, y), (lbl, sc, pr)) in enumerate(zip(coords, points)):
        col = "var(--ok)" if sc >= 75 else ("var(--warn)" if sc < 55 else "var(--accent)")
        dots.append(
            f'<g><circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{col}" stroke="var(--surface)" stroke-width="1.5">'
            f'<title>{_esc(lbl)}: {sc}/100 ({pr} prompts)</title></circle>'
            f'<text x="{x:.1f}" y="{max(11.0, y - 8):.1f}" text-anchor="middle" class="tr-v">{sc}</text></g>'
        )

    delta = points[-1][1] - points[0][1]
    d_cls = "ok" if delta > 2 else ("bad" if delta < -2 else "acc")
    d_str = f"{delta:+d} pts · {mode_lbl}"

    return (
        '<div class="viz-card">'
        f'<div class="panel-k">Score trajectory <span class="delta-pill {d_cls}">{d_str}</span></div>'
        f'<svg viewBox="0 0 {W} {H}" class="traj-svg" role="img" aria-label="Score trajectory over time">'
        f'<line x1="{px0}" y1="{base_y:.1f}" x2="{px1}" y2="{base_y:.1f}" stroke="var(--line)" stroke-dasharray="3 3"/>'
        f'<path d="{area_d}" fill="var(--accent-soft)"/>'
        f'<path d="{line_d}" fill="none" stroke="var(--accent)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>'
        f'{"".join(dots)}'
        f'<text x="{px0}" y="{H - 5}" text-anchor="start" class="tr-x">{_esc(points[0][0])}</text>'
        f'<text x="{(px0 + px1) / 2:.1f}" y="{H - 5}" text-anchor="middle" class="tr-x">Avg {result["overall"]}</text>'
        f'<text x="{px1}" y="{H - 5}" text-anchor="end" class="tr-x">{_esc(points[-1][0])}</text>'
        '</svg></div>'
    )


def _project_breakdown_html(corpus, fallback_caps=None):
    """Per-project score bars comparing prompt craft across repos."""
    by_proj = defaultdict(list)
    for sid, sess in corpus.sessions.items():
        by_proj[_project_label(sess["project"])].append(sid)
    rows = []
    for pname, sids in by_proj.items():
        stat = _subcorpus_analyze(corpus, sids, fallback_caps, light_shrink=True)
        if stat and stat["prompts"] >= 1:
            rows.append((stat["prompts"], stat["overall"], stat["corr_rate"], pname))
    if len(rows) < 2:
        return ""
    rows.sort(key=lambda x: (-x[0], -x[1]))
    bars = []
    for prompts, sc, cr, pname in rows[:5]:
        tone = "ok" if sc >= 75 else ("bad" if sc < 55 else "acc")
        bars.append(
            f'<div class="proj-row">'
            f'<span class="proj-n" title="{_esc(pname)}">{_esc(pname)}</span>'
            f'<span class="bullet"><i class="{tone}" style="width:{sc}%"></i><b class="tick" style="left:85%"></b></span>'
            f'<span class="proj-m"><b>{sc}</b> · {prompts}p</span>'
            f'</div>'
        )
    return (
        '<div class="viz-card">'
        '<div class="panel-k">Score by project <span class="muted-sm">(target 85)</span></div>'
        + "".join(bars) + '</div>'
    )


def _retry_spiral_html(corpus):
    """Visualize first-try clean vs. 1-correction vs. 2+ retry spirals across sessions."""
    clean = one_fix = spiral = 0
    max_streak = 0
    for _, _, timeline in _iter_sessions(corpus):
        saw_tool = False
        streak = 0
        had_episode = False
        for ev in timeline:
            if ev["kind"] == "tool":
                saw_tool = True
                had_episode = True
                continue
            head = ev["text"][:160]
            is_corr = bool(saw_tool and CORRECTION_CUE.search(head) and not PRAISE_CUE.search(head))
            if is_corr:
                streak += 1
                max_streak = max(max_streak, streak)
            elif had_episode:
                if streak == 0:
                    clean += 1
                elif streak == 1:
                    one_fix += 1
                else:
                    spiral += 1
                streak = 0
                had_episode = False
            saw_tool = False
        if had_episode:
            if streak == 0:
                clean += 1
            elif streak == 1:
                one_fix += 1
            else:
                spiral += 1

    tot = clean + one_fix + spiral
    if tot == 0:
        return (
            '<div class="viz-card">'
            '<div class="panel-k">Turn resolution</div>'
            '<p class="muted-sm" style="margin-top:10px">No tool-assisted edit turns logged yet.</p>'
            '</div>'
        )
    cp = round(100 * clean / tot)
    op = round(100 * one_fix / tot)
    sp = max(0, 100 - cp - op)
    return (
        '<div class="viz-card">'
        f'<div class="panel-k">First-try vs. retry spiral <span class="muted-sm">{tot} episodes</span></div>'
        '<div class="stack-bar">'
        f'<i class="seg-real" style="width:{cp}%" title="Landed clean: {clean}"></i>'
        f'<i class="seg-n2" style="width:{op}%" title="1 retry: {one_fix}"></i>'
        f'<i class="seg-n3" style="width:{sp}%" title="2+ retry spiral: {spiral}"></i>'
        '</div>'
        '<div class="stack-leg">'
        f'<span><b class="sw real"></b><b>{cp}%</b> first-try clean ({clean})</span>'
        f'<span><b class="sw n2"></b><b>{op}%</b> 1 retry ({one_fix})</span>'
        f'<span><b class="sw n3"></b><b>{sp}%</b> 2+ spiral ({spiral})</span>'
        '</div>'
        + (f'<p class="muted-sm" style="margin-top:8px">Longest retry chain: <b>{max_streak}</b> back-to-back corrections.</p>'
           if max_streak >= 2 else '<p class="muted-sm" style="margin-top:8px">Zero multi-turn retry spirals detected.</p>')
        + '</div>'
    )


def _patterns_section_html(corpus, result, fallback_caps=None, history=None):
    """Trajectory, project breakdown, and first-try resolution visuals."""
    traj = _trajectory_chart_html(corpus, result, fallback_caps, history)
    proj = _project_breakdown_html(corpus, fallback_caps)
    spiral = _retry_spiral_html(corpus)
    cards = [traj] + ([proj] if proj else []) + [spiral]
    cls = "viz-grid" if len(cards) == 3 else "viz-grid two"
    return f'<section><h3>Patterns across your sessions</h3><div class="{cls}">{"".join(cards)}</div></section>'


def _verdict_strip_html(corpus, result, cards, strength):
    """Crisp 3-tile takeaway strip replacing the multi-paragraph deterministic summary."""
    s_name = disp(strength)
    s_sc = round(result["shrunk"][strength])
    if cards and cards[0]["score"] < 85:
        b = cards[0]
        b_name = disp(b["dim"])
        b_sc = b["score"]
        b_up = round(b["impact"], 1)
        b_move = SKILL_TEACH[b["dim"]]["practice"]
        b_tile = (f'<div class="vcard v-warn"><div class="vk">⚡ Biggest bottleneck</div>'
                  f'<div class="vt">{_esc(b_name)} · {b_sc}/100</div>'
                  f'<div class="vs">+{b_up:.1f} pts available toward 85 target</div></div>')
        n_tile = (f'<div class="vcard v-acc"><div class="vk">🎯 #1 habit next session</div>'
                  f'<div class="vt">Fix {_esc(b_name)}</div>'
                  f'<div class="vs">{_esc(b_move)}</div></div>')
    else:
        b_tile = ('<div class="vcard v-ok"><div class="vk">⚡ Bottleneck</div>'
                  '<div class="vt">All measured skills ≥ 85</div>'
                  '<div class="vs">Consistent expert-level execution</div></div>')
        n_tile = ('<div class="vcard v-acc"><div class="vk">🎯 Next stretch</div>'
                  '<div class="vt">Stay sharp across tools</div>'
                  '<div class="vs">Keep target, rule, why, and check in one sentence.</div></div>')

    return (
        '<div class="verdict-grid">'
        f'<div class="vcard v-ok"><div class="vk">✓ Strongest habit</div>'
        f'<div class="vt">{_esc(s_name)} · {s_sc}/100</div>'
        f'<div class="vs">{len(corpus.real_prompts):,} real prompts across {len(corpus.projects)} projects</div></div>'
        f'{b_tile}{n_tile}</div>'
    )


def _dojo_html(corpus, cards, analysis=None):
    """Interactive 10-second prompt rewrite trainer with live Target/Rule/Why/Check lights."""
    samples = []
    seen = set()
    if analysis and isinstance(analysis, dict):
        for g in (analysis.get("top_growth") or []):
            if not isinstance(g, dict):
                continue
            bef = str(g.get("example_before") or "").strip()
            aft = str(g.get("example_after") or "").strip()
            if bef and bef.lower() not in seen:
                seen.add(bef.lower())
                samples.append((bef[:220], aft[:420]))
    if not samples:
        for c in (cards or []):
            for e in (c.get("weak") or []):
                txt = _scrub_paths(str(e.get("text") or "")).strip()
                if txt and txt.lower() not in seen:
                    seen.add(txt.lower())
                    samples.append((txt[:220], ""))
                if len(samples) >= 3:
                    break
            if len(samples) >= 3:
                break
    if not samples:
        sh = _shortest_action_prompt(corpus)
        if sh:
            samples.append((_scrub_paths(sh)[:220], ""))
    if not samples:
        samples.append(("update the script", ""))

    chips = []
    for idx, (bef, aft) in enumerate(samples[:3]):
        lbl = bef[:34] + ("…" if len(bef) > 34 else "")
        act = " active" if idx == 0 else ""
        chips.append(
            f'<button type="button" class="dchip{act}" data-before="{_esc(bef)}" data-after="{_esc(aft)}" '
            f'onclick="dojoPick(this)">“{_esc(lbl)}”</button>'
        )
    first_bef, first_aft = samples[0]
    peek_btn = (
        '<button type="button" class="copy-btn" onclick="dojoPeek(this)">Peek rewrite</button>'
        if first_aft else
        '<button type="button" class="copy-btn" style="display:none" onclick="dojoPeek(this)">Peek rewrite</button>'
    )
    return (
        '<div class="action-card dojo">'
        '<div class="panel-k">⚡ 10-second rewrite dojo <span class="dojo-score">0/4 anchors</span></div>'
        f'<div class="dchips">{"".join(chips)}</div>'
        f'<textarea class="dojo-in" rows="3" oninput="dojoEval(this)" placeholder="Rewrite this prompt with Target + Rule + Why + Check...">{_esc(first_bef)}</textarea>'
        '<div class="dojo-lights">'
        '<span class="dl" data-k="target">Target</span>'
        '<span class="dl" data-k="rule">Rule</span>'
        '<span class="dl" data-k="why">Why</span>'
        '<span class="dl" data-k="check">Check</span>'
        '<div class="dojo-btns">'
        f'{peek_btn}'
        '<button type="button" class="copy-btn" onclick="dojoCopy(this)">Copy rewrite</button>'
        '</div></div>'
        f'<div class="dojo-peek" style="display:none" data-after="{_esc(first_aft)}"></div>'
        '</div>'
    )


def _detect_verify_cmd(corpus):
    """Find the user's most common real verification command for the drop-in rules card."""
    cmds = Counter()
    for _, _, timeline in _iter_sessions(corpus):
        for ev in timeline:
            if ev.get("kind") == "tool" and ev.get("name") == "bash":
                cmd = (ev.get("cmd") or "").strip()
                if cmd and VERIFY_RE.search(cmd):
                    short = cmd.split("&&")[0].strip()[:48]
                    cmds[short] += 1
    if cmds:
        return cmds.most_common(1)[0][0]
    return "the project test suite"


def _rules_generator_html(corpus, cards, source=None):
    """1-click copyable CLAUDE.md / AGENTS.md / .cursorrules block tailored to top weak dims."""
    cmd = _detect_verify_cmd(corpus)
    weak_dims = [c["dim"] for c in (cards or [])[:2]]
    rules = []
    if "Context" in weak_dims or "Direction" in weak_dims:
        rules.append("- Read the target file(s) before making any edit.")
    rules.append("- Before coding non-trivial changes, confirm the exact files and untouched invariants.")
    if "Iteration" in weak_dims:
        rules.append("- If a check fails, state the root cause and fix rule before applying the next edit.")
    rules.append(f"- Run `{cmd}` after edits and paste the real output before declaring done.")
    if "Toolcraft" in weak_dims:
        rules.append("- Prefer search/read tools over guessing paths; ask before adding new dependencies.")

    default_file = "CLAUDE.md"
    if source in ("codex", "fx", "antigravity"):
        default_file = "AGENTS.md"
    elif source == "cursor":
        default_file = ".cursorrules"

    tabs = []
    for fn in ("CLAUDE.md", "AGENTS.md", "GEMINI.md", ".cursorrules"):
        act = " active" if fn == default_file else ""
        tabs.append(f'<button type="button" class="rftab{act}" onclick="setRuleFile(this,\'{fn}\')">{fn}</button>')

    body = "## AI Collaboration Rules\n" + "\n".join(rules[:4])
    return (
        '<div class="action-card rules-card">'
        f'<div class="panel-k">📋 Project guardrail <div class="rftabs">{"".join(tabs)}</div></div>'
        '<p class="muted-sm" style="margin-bottom:8px">Paste at the bottom of your <b class="rf-name">'
        f'{default_file}</b> so your agent enforces your #1 growth habits automatically:</p>'
        f'<pre class="rules-pre copy-src">{_esc(body)}</pre>'
        '<div style="display:flex;justify-content:flex-end;margin-top:8px">'
        '<button type="button" class="copy-btn" onclick="copyPre(this)">Copy rule block</button>'
        '</div></div>'
    )


def _best_prompts_html(best_prompts, anatomy_html=""):
    """Render Prompt Anatomy target bars + inline-highlighted 'Your best prompts' playbook."""
    key_legend = (
        '<div class="hl-key">'
        '<span>Inside each prompt:</span>'
        '<mark class="hl-t">Target</mark>'
        '<mark class="hl-r">Rule</mark>'
        '<mark class="hl-w">Why</mark>'
        '<mark class="hl-v">Check</mark>'
        '</div>'
    )
    if not best_prompts:
        body = (
            '<div class="empty-box">'
            'No multi-anchor prompts stood out yet — pair a goal with two or more anchors '
            '(a file/symbol, a clear rule, a why, or a test check) and your strongest real prompts will appear here.'
            '</div>'
        )
    else:
        cards = []
        for bp in best_prompts:
            chips = "".join(f'<span class="hchip">✓ {_esc(h)}</span>' for h in bp.get("habits") or [])
            src = bp.get("source")
            src_tag = f" · {_esc(NICE_SOURCE.get(src, src))}" if src else ""
            proj = _esc(bp.get("project", ""))
            cards.append(
                f'<div class="best-card">'
                f'<div class="best-top"><span class="best-loc">{proj}{src_tag}</span></div>'
                f'<p class="best-q">“{_highlight_prompt_html(bp["text"])}”</p>'
                f'<div class="best-chips">{chips}</div>'
                f'</div>'
            )
        body = f'{key_legend}<div class="best-grid">{"".join(cards)}</div>'
    return (
        '<section><h3>Your best prompts — your personal playbook</h3>'
        f'{anatomy_html}{body}</section>'
    )


def _growth_cards_html(analysis):
    """Split Opus rewrites into (featured_card_1, collapsed_more_cards) with inline highlights & Copy."""
    if not analysis or not isinstance(analysis, dict):
        return "", ""
    items = [g for g in (analysis.get("top_growth") or []) if isinstance(g, dict)]
    if not items:
        return "", ""
    featured = ""
    more = []
    for i, g in enumerate(items[:4]):
        title = _esc(g.get("title", "Your next growth move"))
        why = _esc(g.get("why", ""))
        how = _esc(g.get("how", ""))
        before = g.get("example_before")
        after = g.get("example_after")
        src = g.get("source")
        src_pill = f'<span class="tool-tag">{_esc(NICE_SOURCE.get(src, src))}</span>' if src else ""
        src_tag = f" · {_esc(NICE_SOURCE.get(src, src))}" if src else ""
        ba = ""
        if before and after:
            works = g.get("why_it_works")
            works_html = ""
            if isinstance(works, list) and works:
                works_html = ('<div class="works-chips">' +
                              "".join(f'<span>+ {_esc(str(w)[:140])}</span>' for w in works[:3]) +
                              '</div>')
            ba = (
                f'<div class="ba">'
                f'<div class="before"><div class="ba-h"><span>Before{src_tag}</span></div>'
                f'<p>“{_esc(str(before)[:400])}”</p></div>'
                f'<div class="after"><div class="ba-h"><span>How to write it instead</span>'
                f'<button type="button" class="copy-btn" onclick="copyPrompt(this)">Copy</button></div>'
                f'<p class="copy-src">“{_highlight_prompt_html(str(after)[:600])}”</p></div>'
                f'</div>{works_html}'
            )
        if i == 0:
            featured = (
                f'<div class="gcard featured">'
                f'<div class="focus-k">🎯 Start here · 01 · #1 move next session</div>'
                f'<div class="gcard-h" style="margin-top:6px"><div class="gtitle"><h4>{title}</h4></div>'
                f'<div class="gbadges">{src_pill}<span class="pill">written for you</span></div></div>'
                + (f'<p class="ghow"><b>Move:</b> {how}</p>' if how else "")
                + ba + '</div>'
            )
        else:
            teaser = f'“{_esc(str(before)[:42])}”' if before else why
            more.append(
                f'<details class="gmore"><summary>'
                f'<span class="gnum">0{i + 1}</span><b>{title}</b>'
                f'{src_pill}<span class="gmore-t">{teaser}</span><span class="gmore-c">Expand ▾</span>'
                f'</summary><div class="gmore-body">'
                + (f'<p class="gwhy" style="margin-bottom:6px">{why}</p>' if why else "")
                + (f'<p class="ghow" style="margin-top:0"><b>Move:</b> {how}</p>' if how else "")
                + ba + '</div></details>'
            )
    return featured, "".join(more)


# --------------------------------------------------------------------------- #
# Reports
# --------------------------------------------------------------------------- #

def _project_label(name):
    """Claude encodes an absolute path with '-' for '/', so we can't perfectly
    recover hyphenated names. Drop the home/boilerplate prefix and show the rest.
    '-Users-me-Dropbox-AI-sales-assistant' -> 'AI sales assistant'."""
    s = re.sub(r"^-?(?:Users|home)-[^-]+(?:-|$)", "", name)  # strip -Users-/-home-<user>- (mac & linux)
    s = re.sub(r"^Dropbox-", "", s)                          # strip a common cloud-folder prefix
    s = s.replace("-", " ").strip()
    # Nothing left -> the session ran in $HOME itself; never echo the raw name (it holds the username).
    if not s:
        return "home" if re.match(r"^-?(?:Users|home)-", name) else name
    return s


def _safe_terminal_label(a):
    label = a["label"]
    enc = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        label.encode(enc)
        return label
    except (UnicodeEncodeError, LookupError):
        emoji = (PROTOTYPES.get(a.get("primary")) or {}).get("emoji") or ""
        if emoji and label.startswith(emoji):
            return label[len(emoji):].lstrip()
        return label.encode(enc, errors="replace").decode(enc, errors="replace")


def terminal_summary(corpus, result, source=None):
    a = result["archetype"]
    lines = [
        "",
        f"  AI Fluency Score: {result['overall']}/100  ({result['band']})",
        f"  Archetype: {_safe_terminal_label(a)}",
        f"  Based on {len(corpus.real_prompts)} real prompts across {len(corpus.projects)} projects, "
        f"{corpus.files} sessions ({corpus.total_bytes/1e6:.1f} MB).",
    ]
    na = result.get("na_dims") or []
    if na:
        names = ", ".join(disp(n) for n in na)
        lines.append(f"  Note: {names} not measurable from {source or 'this source'}; "
                     f"the score covers the remaining dimensions.")
    lines.append("")
    return "\n".join(lines)


def _esc(s):
    return html.escape(str(s))


# Each archetype's encouraging "next gain" — frames the top growth lever as a natural
# progression for that style rather than a deficit.
ARCH_PATHS = {
    "Autonomous Agent": "You already hand off whole jobs well — add one sharp sentence of intent per hand-off and far more will land right the first time, with less back-and-forth.",
    "Architect": "Your planning is a real strength — pair it with a quick check after each change so your designs ship proven, not just drawn.",
    "Debugger": "Your diagnostic discipline is excellent — capture each fix as a small reusable rule so the same bug never costs you twice.",
    "Collaborator": "Your back-and-forth keeps things aligned — front-loading a constraint or two will get you there in fewer rounds.",
    "Sprinter": "Your speed is real — a one-line brief plus a quick test keeps that speed from turning into rework.",
}

_SIG_DESC = {
    "Delegation": "how much you hand off — you give the agent whole jobs and trust it to run them end-to-end",
    "Toolcraft": "the range of tools you bring to bear — you reach past the shell for the right instrument",
    "Iteration": "how cleanly you change course — your corrections tend to name the fix, not just reject",
    "Briefing": "how concretely you frame requests when it matters",
}

# The specific, evidence-grounded line that explains each dimension as a growth edge.
_GROWTH_LINE = {
    "Direction": "{s}s win on how sharply they frame the work they hand off — and right now yours are often one-liners like “{ex}”, so the agent fills gaps you could have decided.",
    "Verification": "Right now changes often move on without a test, build or run to confirm them — the cheapest reliability you can buy back.",
    "Context": "Right now some edits land before the file has been read that session — an easy blind-edit risk to remove.",
    "Iteration": "Right now corrections lean toward brief rejections; naming the symptom and the exact rule resolves loops in fewer turns.",
    "Toolcraft": "Right now most work funnels through one tool — reaching for search, planning and delegation widens what you can take on.",
}


def build_assessment(corpus, result, cards, source=None):
    """A coherent, truthful written read — synthesizes the numbers into one story
    grounded in THIS person's actual prompt style, top signal, and source tool(s)."""
    a = result["archetype"]
    arch = a["primary"]
    short = arch.replace("The ", "")
    art = "an" if short[:1] in "AEIOU" else "a"
    deleg = a["delegation_score"]
    n_deleg = corpus.delegation_events
    median = result["dist"].get("median_chars")
    measurable = set(result.get("measurable") or list(WEIGHTS))

    if result.get("combined"):
        agent_label = "AI"
    elif source in NICE_SOURCE:
        agent_label = NICE_SOURCE[source]
    else:
        agent_label = source or "Claude"

    if isinstance(median, int):
        if median < 80:
            prompt_style = f"short, fast prompts (median {median} characters)"
        elif median <= 200:
            prompt_style = f"concise, focused prompts (median {median} characters)"
        else:
            prompt_style = f"detailed, context-rich prompts (median {median} characters)"
    else:
        prompt_style = "your prompts"

    # Signature strength = strongest measurable USER-driven signal (not agent defaults).
    user_signals = {}
    if "Direction" in measurable:
        user_signals["Briefing"] = result["shrunk"]["Direction"]
    if "Iteration" in measurable:
        user_signals["Iteration"] = result["shrunk"]["Iteration"]
    if "Toolcraft" in measurable:
        user_signals["Toolcraft"] = result["shrunk"]["Toolcraft"]
        user_signals["Delegation"] = float(deleg)
    if not user_signals:
        user_signals["Briefing"] = result["shrunk"]["Direction"]
    sig = max(user_signals, key=user_signals.get)
    sig_score = round(user_signals[sig])

    if (sig == "Delegation" or deleg >= 45) and n_deleg > 0:
        lead_signal = (f"Your delegation rate stands out at <b>{deleg}/100</b> "
                       f"(from {n_deleg} hand-offs to subagents, background jobs and planning), "
                       f"paired with {prompt_style}.")
    else:
        lead_signal = (f"Your clearest self-driven signal is <b>{_esc(sig)} ({sig_score}/100)</b>, "
                       f"paired with {prompt_style}.")

    blurb = a["blurb"]
    if result.get("combined") or source not in (None, "claude-code", "claude-desktop"):
        blurb = blurb.replace("let Claude pick", "let the agent pick")
    p1 = f"You drive {_esc(agent_label)} like <b>{_esc(a['label'])}</b>. {_esc(blurb)} {lead_signal}"

    loop_ok = ("Context" in measurable and "Verification" in measurable
               and result["shrunk"]["Context"] >= 55 and result["shrunk"]["Verification"] >= 55)
    p2_mid = ("That, plus the disciplined read→edit→verify loop your sessions show, is"
              if loop_ok else "That is")
    p2 = (f"Your strongest <i>self-driven</i> habit is {_esc(_SIG_DESC.get(sig, sig.lower()))}. "
          f"{p2_mid} why your overall score lands at <b>{result['overall']}/100 ({_esc(result['band'])})</b>.")

    parts = [f'<p>{p1}</p>', f'<p>{p2}</p>']
    if cards:
        growth = cards[0]["dim"]
        growth_disp = disp(growth)
        example = _shortest_action_prompt(corpus) or "run it"
        path_why = ARCH_PATHS.get(arch, "Keep building the habits below and your next run will show the gain.")
        gline = _GROWTH_LINE.get(growth, "").format(s=_esc(short), ex=_esc(example))
        p3 = (f"Biggest lever: <b>{_esc(growth_disp)}</b> — {gline} {_esc(path_why)}")
        parts.append(f'<p>{p3}</p>')

    return "".join(parts)


def build_html(corpus, result, cards, strength, archive_info=None, analysis=None, analysis_note=None,
               source=None, history_runs=None):
    a = result["archetype"]
    d = result["dist"]
    has_ai = bool(analysis and isinstance(analysis, dict) and analysis.get("skill_map"))
    days = (corpus.last_ts - corpus.first_ts).days if corpus.first_ts and corpus.last_ts else 0
    active_h = corpus.active_seconds / 3600
    provisional = len(corpus.real_prompts) < PROVISIONAL_MIN_PROMPTS

    def dim_rate_line(name):
        det = result["detail"][name]
        if name == "Verification" and det.get("rate") is not None:
            return f"{det['verified']}/{det['episodes']} edit-bursts verified ({det['rate']*100:.0f}%)"
        if name == "Context" and det.get("rate") is not None:
            return f"{det['grounded']}/{det['total_edits']} edits read-first ({det['rate']*100:.0f}%)"
        if name == "Direction":
            return (f"{det['constraint_rate']*100:.0f}% rules · "
                    f"{det['artifact_rate']*100:.0f}% targets · {det['intent_rate']*100:.0f}% why")
        if name == "Iteration":
            return f"{det['corrections']} corrections ({det['correction_rate']*100:.0f}%); {det['specificity']*100:.0f}% specific"
        if name == "Toolcraft":
            return f"{det.get('distinct', 0)} tools · evenness {det.get('evenness', 0.0):.2f} · {det.get('delegation_events', 0)} delegations"
        return ""

    # source-aware framing
    combined = bool(result.get("combined"))
    srcs = result.get("sources") or []
    if combined:
        tool_list = " · ".join(NICE_SOURCE.get(s["source"], s["source"]) for s in srcs)
        meta_line = f"{tool_list} · {len(corpus.real_prompts):,} prompts · {days}d span"
        hero_srcline = f'<div class="g-subline">{len(srcs)} tools blended · {len(corpus.real_prompts):,} prompts</div>'
        agent_noun = "your AI tools"
    else:
        nice_src = NICE_SOURCE.get(source, source or "Claude Code")
        meta_line = f"{nice_src} · {len(corpus.real_prompts):,} prompts · {days}d span"
        hero_srcline = ""
        agent_noun = nice_src

    # Hero Visuals: Gauge + 5-Axis Radar + Compact Driving Style (with inline archetype bars!)
    gauge_html = _svg_gauge(result["overall"], result["band"], result["overall_raw"], hero_srcline)
    radar_html = _svg_radar(result)
    arch_blurb = a["blurb"]
    if combined or source not in (None, "claude-code", "claude-desktop"):
        arch_blurb = arch_blurb.replace("let Claude pick", "let the agent pick")
    aff_rows = []
    for sim, nm in a["all"]:
        pct = max(4, round((sim + 1) / 2 * 100))
        is_top = " top" if nm == a["primary"] else ""
        aff_rows.append(
            f'<div class="mini-bar{is_top}"><span>{PROTOTYPES[nm]["emoji"]} {_esc(nm)}</span>'
            f'<b><i style="width:{pct}%"></i></b><em>{sim:+.2f}</em></div>'
        )
    arch_hedge = (
        f'<div class="mini-warn">Provisional ({len(corpus.real_prompts)} prompts) — style may shift.</div>'
        if provisional else ""
    )

    # Multi-source section: source cards + color-coded Tool x Dimension Heatmap
    source_mix_html = ""
    if combined and srcs:
        tiles = []
        for s in srcs:
            na_note = (f'<span class="sm-na">{", ".join(disp(n) for n in s["not_measurable"])} n/a</span>'
                       if s["not_measurable"] else "")
            tone = "ok" if s["overall"] >= 75 else ("warn" if s["overall"] < 55 else "acc")
            tiles.append(
                f'<div class="src">'
                f'<div class="src-top"><span class="sn">{_esc(NICE_SOURCE.get(s["source"], s["source"]))}</span>'
                f'<span class="sb">{_esc(s["band"])}</span></div>'
                f'<div class="sv">{s["overall"]}<span>/100</span></div>'
                f'<div class="sbar"><i class="{tone}" style="width:{s["overall"]}%"></i></div>'
                f'<div class="sd">{s["real_prompts"]:,} prompts · {s["sessions"]} sess · {s["active_hours"]:.0f} h {na_note}</div>'
                f'</div>'
            )
        cmp_html = ""
        if len(srcs) >= 2 and all(isinstance(s.get("dims"), dict) for s in srcs):
            th = "<th>Dimension</th>" + "".join(
                f'<th>{_esc(NICE_SOURCE.get(s["source"], s["source"]))}</th>' for s in srcs
            )
            rows = []
            for dname in WEIGHTS:
                cells = []
                for s in srcs:
                    v = s["dims"].get(dname)
                    if v is None:
                        cells.append('<td class="hm na">—</td>')
                    else:
                        iv = int(round(v))
                        tier = "hm-hi" if iv >= 75 else ("hm-lo" if iv < 55 else "hm-mid")
                        cells.append(f'<td class="hm {tier}">{iv}</td>')
                rows.append(f'<tr><td>{_esc(disp(dname))}</td>{"".join(cells)}</tr>')
            cmp_html = (
                '<div class="cmp-wrap">'
                '<div class="subh">How your habits compare across tools <span class="muted-sm">(heatmap · “—” = not logged)</span></div>'
                f'<table class="cmp"><thead><tr>{th}</tr></thead>'
                f'<tbody>{"".join(rows)}</tbody></table></div>'
            )
        source_mix_html = (
            '<section><h3>Where this comes from</h3>'
            f'<div class="src-grid">{"".join(tiles)}</div>{cmp_html}</section>'
        )

    # Unified Skill Map — Tufte bullet-chart rows (used both nested under 4Ds and standalone!)
    skill_by_dim = {sk["dim"]: sk for sk in _skill_levels(result)}
    na_set = set(result.get("na_dims") or [])
    src_label = source or "this source"
    honesty_na_html = ""
    if na_set:
        names = ", ".join(disp(n) for n in WEIGHTS if n in na_set)
        verb = "is" if len(na_set) == 1 else "are"
        honesty_na_html = (
            f'<div class="notice"><b>{_esc(names)}</b> {verb} not observable in {_esc(src_label)} logs — '
            f'excluded rather than guessed (weights renormalized).</div>'
        )

    dim_rows = []
    det_rows = []
    order = sorted((n for n in WEIGHTS if n not in na_set),
                   key=lambda n: result["shrunk"][n], reverse=True)
    for name in list(order) + [n for n in WEIGHTS if n in na_set]:
        if name in na_set:
            na_row = (
                f'<div class="trow na-row">'
                f'<div class="trow-l"><b>{_esc(disp(name))}</b> <span class="tag ld">not measurable</span>'
                f'<div class="trow-r">Not observable in {_esc(src_label)} logs</div></div>'
                f'<div class="trow-m"><div class="bullet"></div></div>'
                f'<div class="trow-s">—</div></div>'
            )
            dim_rows.append(na_row)
            det_rows.append(na_row)
            continue

        sc = round(result["shrunk"][name])
        lowdata = result["conf"][name] < 0.75
        tag = ""
        if name == strength:
            tag = '<span class="tag s">Strength</span>'
        elif cards and name == cards[0]["dim"]:
            tag = '<span class="tag w">Top lever</span>'
        ld = '<span class="tag ld">low data</span>' if lowdata else ""
        tone = "ok" if sc >= 75 else ("bad" if sc < 55 else "acc")
        rate_str = _esc(dim_rate_line(name))
        src_note = _dim_sources_note(result, name, len(srcs))
        wt = int(WEIGHTS[name] * 100)

        dim_rows.append(
            f'<div class="trow">'
            f'<div class="trow-l"><b>{_esc(disp(name))}</b> {tag}{ld}'
            f'<div class="trow-r">{rate_str}<span class="wt"> · {wt}% wt</span>{src_note}</div></div>'
            f'<div class="trow-m"><div class="bullet"><i class="{tone}" style="width:{sc}%"></i>'
            f'<b class="tick" style="left:85%" title="Target 85"></b></div></div>'
            f'<div class="trow-s">{sc}<span>/100</span></div></div>'
        )
        sk = skill_by_dim[name]
        det_rows.append(
            f'<div class="trow det-row">'
            f'<div class="trow-l"><b>{_esc(disp(name))}</b> {tag}{ld}'
            f'<div class="trow-r">{rate_str}<span class="wt"> · {wt}% wt</span>{src_note}</div>'
            f'<div class="trow-coach"><span>Now:</span> {_esc(sk["now"])} &nbsp;<b>Next →</b> {_esc(sk["next"])}</div></div>'
            f'<div class="trow-m"><div class="trow-lvl">{_dots_html(sk["level"])} <span>Level {sk["level"]}/5</span></div>'
            f'<div class="bullet"><i class="{tone}" style="width:{sc}%"></i>'
            f'<b class="tick" style="left:85%" title="Target 85"></b></div></div>'
            f'<div class="trow-s">{sc}<span>/100</span></div></div>'
        )

    dim_table_html = honesty_na_html + '<div class="tufte">' + "".join(dim_rows) + '</div>'
    det_table_html = honesty_na_html + '<div class="tufte">' + "".join(det_rows) + '</div>'

    if has_ai:
        skill_map_section = _analysis_section_html(analysis, dim_html=dim_table_html)
    else:
        skill_map_section = f'<section><h3>Your skill map</h3>{det_table_html}</section>'

    analysis_status_html = ""
    if not has_ai and analysis_note:
        analysis_status_html = (
            '<div class="prov">ℹ️ <b>Deterministic report only.</b> '
            f'{_esc(analysis_note)} — the Sonnet&nbsp;+&nbsp;Opus skill map was not added. '
            'Re-run <code>/ai-fluency</code> inside Claude Code to include it.</div>'
        )

    ai_read = (analysis.get("overall_read") or analysis.get("summary")) if has_ai else None
    coach_read_html = (
        f'<div class="takeaway"><div class="tk-k">Coach takeaway</div><p>{_esc(ai_read)}</p></div>'
        if ai_read else
        _verdict_strip_html(corpus, result, cards, strength)
    )

    # Deterministic evidence quotes & growth cards (featured #1 + collapsed #2 accordion)
    def evidence_html(card):
        name = card["dim"]
        ev = card["weak"]
        if not ev:
            return '<span class="ev-none">No weak moments spotted — already a habit. ✓</span>'
        proj_counts = Counter(p["project"] for p in corpus.real_prompts)
        items = []
        for e in ev[:3]:
            src_tag = f" · {_esc(NICE_SOURCE.get(e['source'], e['source']))}" if e.get("source") else ""
            if name in ("Direction", "Iteration"):
                proj = e["project"]; txt = _scrub_paths(e["text"])
                small = " (small sample)" if proj_counts.get(proj, 0) < 10 else ""
                items.append(f'<li>“{_esc(txt[:120])}” <span class="loc">— {_esc(_project_label(proj))}{src_tag}{small}</span></li>')
            elif name == "Context":
                items.append(f'<li>Edited <code>{_esc(os.path.basename(e["file"]))}</code> without reading first <span class="loc">— {_esc(_project_label(e["project"]))}{src_tag}</span></li>')
            elif name == "Verification":
                items.append(f'<li>Edits to <code>{_esc(e["files"])}</code> with no check after <span class="loc">— {_esc(_project_label(e["project"]))}{src_tag}</span></li>')
        return f'<ul class="mini-ev">{"".join(items)}</ul>'

    det_featured = ""
    det_more = []
    for i, card in enumerate(cards[:2]):
        name = card["dim"]
        t = SKILL_TEACH[name]
        ex = t["examples"][0]
        ba_det = (
            f'<div class="gwhere"><span class="subk">From your sessions</span>{evidence_html(card)}</div>'
            f'<p class="ghow"><b>Move:</b> {_esc(t["practice"])}</p>'
            f'<p class="exgen">Generic illustration — <b>not</b> from your sessions:</p>'
            f'<div class="ba">'
            f'<div class="before"><div class="ba-h"><span>Instead of</span></div><p>“{_esc(ex["before"])}”</p></div>'
            f'<div class="after"><div class="ba-h"><span>Stronger</span>'
            f'<button type="button" class="copy-btn" onclick="copyPrompt(this)">Copy</button></div>'
            f'<p class="copy-src">“{_highlight_prompt_html(ex["after"])}”</p></div></div>'
        )
        if i == 0:
            det_featured = (
                f'<div class="gcard featured">'
                f'<div class="focus-k">🎯 Start here · 01 · #1 move ({_esc(disp(name))})</div>'
                f'<div class="gcard-h" style="margin-top:6px"><div class="gtitle"><h4>{_esc(disp(name))}</h4>'
                f'<p class="gwhy">{_esc(t["why_it_matters"])}</p></div>'
                f'<div class="gbadges"><span class="pill">{card["score"]}/100</span></div></div>'
                f'{ba_det}</div>'
            )
        else:
            det_more.append(
                f'<details class="gmore"><summary>'
                f'<span class="gnum">0{i + 1}</span><b>{_esc(disp(name))}</b>'
                f'<span class="pill">{card["score"]}/100</span>'
                f'<span class="gmore-t">{_esc(t["practice"][:64])}…</span><span class="gmore-c">Expand ▾</span>'
                f'</summary><div class="gmore-body">{ba_det}</div></details>'
            )

    # Top merged Start-here focus card + right-hand Score Upside & Keep-doing-this column
    ai_featured, ai_more = _growth_cards_html(analysis)
    if ai_featured:
        featured_card = ai_featured
        more_cards = ai_more
    else:
        featured_card = det_featured
        more_cards = "".join(det_more)

    impact_html = _impact_chart_html(cards)
    s_det = dim_rate_line(strength)
    strong_score = round(result["shrunk"][strength])
    s_head = "Keep doing this" if strong_score >= 55 else "Strongest base"
    strength_card = (
        f'<div class="keep-card"><div class="keep-k">✓ {s_head} · {_esc(disp(strength))} ({strong_score}/100)</div>'
        f'<div class="keep-v">{_esc(s_det)}</div></div>'
    )
    side_col_html = f'<div class="side-col">{impact_html}{strength_card}</div>'

    # Interactive Rewrite Dojo + 1-click Drop-In Guardrail Rules
    dojo_html = _dojo_html(corpus, cards, analysis=analysis if has_ai else None)
    rules_src = (srcs[0]["source"] if (combined and len(srcs) == 1) else (None if combined else source))
    rules_html = _rules_generator_html(corpus, cards, source=rules_src)
    action_row_html = f'<div class="action-row">{dojo_html}{rules_html}</div>'

    # Prompt Anatomy + Your Best Prompts
    best_prompts_html = _best_prompts_html(_best_prompts(corpus), anatomy_html=_prompt_anatomy_html(result))

    # Session Trajectory + Project Breakdown + First-Try vs Retry Spiral
    fallback_caps = {
        "prompts": True, "edits": True,
        "verify": "Verification" not in na_set,
        "reads": "Context" not in na_set,
        "delegation": "Toolcraft" not in na_set,
    }
    patterns_html = _patterns_section_html(
        corpus, result, fallback_caps=fallback_caps,
        history=history_runs if "history_runs" in locals() else None,
    )

    # Archive tile + conditional Claude Code 30-day retention note
    archive_tile = retention_note = ""
    arch_dir_disp = _esc(archive_info["dir"]) if archive_info else _esc(DEFAULT_ARCHIVE_DIR)
    if archive_info:
        archive_tile = (f'<div class="kpi"><div class="n">{archive_info["archived_sessions"]:,}</div>'
                        f'<div class="l">sessions in your archive</div></div>')
    has_claude_code = (
        (not combined and source in (None, "claude-code"))
        or (combined and any(s["source"] == "claude-code" for s in srcs))
    )
    if days <= 32 and has_claude_code:
        grew = (f' Preserved <b>{archive_info["new"]:,}</b> new session(s) to <code>{arch_dir_disp}</code>.'
                if (archive_info and archive_info.get("enabled")) else "")
        retention_note = (
            f'<div class="notice" style="margin-top:12px"><b>Why ~{days} days?</b> Claude Code deletes transcripts '
            f'older than <code>cleanupPeriodDays</code> (default 30). Raise it in <code>~/.claude/settings.json</code> '
            f'(e.g. <code>"cleanupPeriodDays": 365</code>) to keep a full year.{grew}</div>'
        )

    prov_banner = (
        f'<div class="prov">⚠️ Provisional: {len(corpus.real_prompts)} real prompts — treat score as ±10; '
        f'sharpens as you build with {_esc(agent_noun)} more.</div>'
        if provisional else ""
    )

    low_dims = [disp(n) for n in (result.get("measurable") or list(WEIGHTS)) if result["conf"].get(n, 1.0) < 0.75]
    if low_dims:
        low_data_note = f'On this run, {", ".join(low_dims)} had limited data and {"is" if len(low_dims) == 1 else "are"} flagged “low data”.'
    else:
        low_data_note = "All measured dimensions reached strong data confidence on this run."

    data_viz_html = _data_visuals_html(corpus)

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Your AI Fluency Report</title>
<style>
:root{{
  --bg:#f6f5f0;--surface:#ffffff;--inset:#f0efe9;--line:#e4e2da;--track:#e8e6de;
  --ink:#161615;--ink2:#3f3e3a;--mut:#6d6c66;
  --accent:#2563eb;--accent-soft:rgba(37,99,235,.12);
  --ok:#15803d;--ok-bg:#eaf7ee;--ok-bd:#bbf0cb;
  --warn:#b45309;--warn-bg:#fef6e6;--warn-bd:#f7d89c;
  --bad:#be123c;--bad-bg:#fef0f2;--bad-bd:#f8c4ce;
  --hl-t:rgba(37,99,235,.14);--hl-r:rgba(180,83,9,.16);--hl-w:rgba(14,116,144,.14);--hl-v:rgba(21,128,61,.16);
}}
[data-theme="dark"]{{
  --bg:#101214;--surface:#171a1e;--inset:#1f2329;--line:#292e36;--track:#262b33;
  --ink:#f3f4f6;--ink2:#d1d5db;--mut:#8f96a3;
  --accent:#60a5fa;--accent-soft:rgba(96,165,250,.15);
  --ok:#34d399;--ok-bg:rgba(52,211,153,.11);--ok-bd:rgba(52,211,153,.28);
  --warn:#fbbf24;--warn-bg:rgba(251,191,36,.11);--warn-bd:rgba(251,191,36,.28);
  --bad:#fb7185;--bad-bg:rgba(251,113,133,.11);--bad-bd:rgba(251,113,133,.28);
  --hl-t:rgba(96,165,250,.22);--hl-r:rgba(251,191,36,.22);--hl-w:rgba(34,211,238,.18);--hl-v:rgba(52,211,153,.22);
}}
*{{box-sizing:border-box;margin:0;padding:0}}
body{{background:var(--bg);color:var(--ink);font:15px/1.55 -apple-system,BlinkMacSystemFont,'Inter','Segoe UI',Roboto,sans-serif;
  -webkit-font-smoothing:antialiased;padding-bottom:72px;font-variant-numeric:tabular-nums}}
.wrap{{max-width:1040px;margin:0 auto;padding:0 24px}}
.topbar{{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:24px 0 18px;border-bottom:1px solid var(--line);flex-wrap:wrap}}
.brand{{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}}
.brand h1{{font-size:20px;font-weight:700;letter-spacing:-.02em}}
.brand .meta{{font-size:13px;color:var(--mut)}}
.theme-btn{{background:var(--surface);color:var(--ink2);border:1px solid var(--line);border-radius:8px;padding:6px 12px;
  font-size:12.5px;font-weight:600;cursor:pointer}}
.theme-btn:hover{{border-color:var(--accent);color:var(--accent)}}
.prov{{background:var(--warn-bg);border:1px solid var(--warn-bd);color:var(--ink);border-radius:10px;padding:10px 14px;margin-top:16px;font-size:13.5px}}
.hero{{display:grid;grid-template-columns:230px 1fr 290px;gap:14px;margin-top:20px;align-items:stretch}}
.panel{{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:18px 20px}}
.panel-k{{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.09em;color:var(--mut);display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;gap:8px}}
.legend-t{{font-weight:500;letter-spacing:0;text-transform:none;color:var(--ok);font-size:11px}}
.gauge-wrap{{display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%}}
.gauge-svg{{width:190px;max-width:100%;height:auto;overflow:visible}}
.g-num{{font-size:44px;font-weight:800;fill:var(--ink);letter-spacing:-.03em}}
.g-sub{{font-size:12px;fill:var(--mut)}}
.g-band{{font-size:14px;font-weight:700;fill:var(--accent)}}
.g-meta{{display:flex;gap:10px;font-size:11.5px;color:var(--mut);margin-top:4px;flex-wrap:wrap;justify-content:center}}
.g-subline{{font-size:11.5px;color:var(--mut);margin-top:4px;text-align:center}}
.radar-wrap{{display:flex;flex-direction:column;height:100%}}
.radar-svg{{width:100%;max-height:230px;margin:auto 0}}
.r-lbl{{font-size:11px;fill:var(--ink2);font-weight:600}}
.r-lbl.na{{fill:var(--mut);font-weight:500}}
.r-val{{fill:var(--ink);font-weight:800}}
.arch-h{{display:flex;align-items:center;gap:8px;margin-bottom:4px}}
.arch-h h2{{font-size:17px;font-weight:700;letter-spacing:-.015em}}
.arch-b{{font-size:13px;color:var(--mut);margin-bottom:12px;line-height:1.45}}
.mini-bar{{display:grid;grid-template-columns:126px 1fr 38px;align-items:center;gap:8px;font-size:12px;color:var(--mut);margin:5px 0}}
.mini-bar.top{{color:var(--ink);font-weight:600}}
.mini-bar b{{display:block;height:6px;background:var(--track);border-radius:99px;overflow:hidden}}
.mini-bar b>i{{display:block;height:100%;background:var(--mut);border-radius:99px;opacity:.45}}
.mini-bar.top b>i{{background:var(--accent);opacity:1}}
.mini-bar em{{font-style:normal;text-align:right;font-size:11.5px}}
.mini-warn{{font-size:11.5px;color:var(--warn);margin-top:8px}}
.takeaway{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:13px 18px;margin-top:14px;font-size:14px;color:var(--ink2);line-height:1.55}}
.takeaway b{{color:var(--ink)}}
.tk-k{{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.09em;color:var(--accent);margin-bottom:4px}}
.verdict-grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:14px}}
.vcard{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:12px 15px}}
.vk{{font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.08em;color:var(--mut)}}
.v-ok .vk{{color:var(--ok)}} .v-warn .vk{{color:var(--warn)}} .v-acc .vk{{color:var(--accent)}}
.vt{{font-size:15.5px;font-weight:700;color:var(--ink);margin:3px 0 2px}}
.vs{{font-size:12.5px;color:var(--mut);line-height:1.4}}
section{{margin:30px 0}}
h3{{font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--mut);padding-bottom:8px;border-bottom:1px solid var(--line);margin-bottom:14px}}
.subh{{font-size:12px;font-weight:700;color:var(--ink2);margin:18px 0 8px;display:flex;align-items:center;gap:8px}}
.muted-sm{{font-size:12px;color:var(--mut);font-weight:400}}
.focus-row{{display:grid;grid-template-columns:1.5fr 1fr;gap:14px;margin-bottom:12px;align-items:stretch}}
.side-col{{display:flex;flex-direction:column;gap:12px}}
.focus-k{{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.09em;color:var(--accent)}}
.impact-box{{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:16px 18px;flex:1;display:flex;flex-direction:column;justify-content:center}}
.imp-row{{display:grid;grid-template-columns:104px 1fr 56px;align-items:center;gap:10px;margin:5px 0;font-size:12.5px}}
.imp-n{{color:var(--ink2);font-weight:600}}
.imp-tr{{height:8px;background:var(--track);border-radius:99px;overflow:hidden}}
.imp-tr i{{display:block;height:100%;border-radius:99px}}
.imp-tr i.bad{{background:var(--bad)}} .imp-tr i.warn{{background:var(--warn)}}
.imp-v{{text-align:right;font-weight:700;color:var(--ink);font-size:12px}}
.keep-card{{background:var(--ok-bg);border:1px solid var(--ok-bd);border-radius:12px;padding:13px 16px}}
.keep-k{{font-weight:700;color:var(--ok);font-size:13px}}
.keep-v{{color:var(--ink2);font-size:12.5px;margin-top:2px}}
.gcard{{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:16px 20px}}
.gcard.featured{{margin-bottom:0}}
.gcard-h{{display:flex;align-items:flex-start;gap:12px;justify-content:space-between;flex-wrap:wrap}}
.gnum{{font-family:ui-monospace,'SF Mono',Menlo,monospace;font-size:11.5px;font-weight:700;color:var(--mut);
  background:var(--inset);border:1px solid var(--line);border-radius:6px;padding:2px 7px}}
.gtitle{{flex:1;min-width:200px}}
.gtitle h4{{font-size:16px;font-weight:700;letter-spacing:-.01em;color:var(--ink)}}
.gwhy{{font-size:13px;color:var(--mut);margin-top:2px}}
.gbadges{{display:flex;gap:6px;align-items:center;flex-wrap:wrap}}
.pill{{font-size:11px;font-weight:600;color:var(--ink2);background:var(--inset);border:1px solid var(--line);border-radius:99px;padding:2px 9px;white-space:nowrap}}
.tool-tag{{font-size:11px;font-weight:700;color:var(--accent);background:var(--accent-soft);border-radius:99px;padding:2px 9px;white-space:nowrap}}
.ghow{{font-size:13.5px;color:var(--ink2);margin:8px 0}}
.gwhere{{margin:8px 0 6px}}
.subk{{display:block;font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin-bottom:4px}}
.exgen{{font-size:12px;color:var(--mut);font-style:italic;margin:6px 0}}
.ba{{display:grid;grid-template-columns:1fr 1.35fr;gap:10px;margin-top:6px}}
.before,.after{{border-radius:10px;padding:11px 13px;font-size:13px;font-family:ui-monospace,'SF Mono',Menlo,monospace;line-height:1.55}}
.before{{background:var(--bad-bg);border:1px solid var(--bad-bd);color:var(--ink)}}
.after{{background:var(--ok-bg);border:1px solid var(--ok-bd);color:var(--ink)}}
.ba-h{{display:flex;justify-content:space-between;align-items:center;margin-bottom:5px;font-family:-apple-system,BlinkMacSystemFont,'Inter',sans-serif}}
.ba-h span{{font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.08em;color:var(--mut)}}
.copy-btn{{background:var(--surface);color:var(--ink2);border:1px solid var(--line);border-radius:6px;padding:2px 8px;font-size:11px;font-weight:600;cursor:pointer}}
.copy-btn:hover{{border-color:var(--ok);color:var(--ok)}}
.works-chips{{display:flex;flex-wrap:wrap;gap:6px;margin-top:9px}}
.works-chips span{{font-size:11.5px;color:var(--ink2);background:var(--inset);border:1px solid var(--line);border-radius:7px;padding:2px 8px}}
details.gmore{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:0;margin-top:10px;overflow:hidden}}
details.gmore>summary{{display:flex;align-items:center;gap:10px;padding:11px 16px;cursor:pointer;list-style:none;font-size:13.5px;color:var(--ink);flex-wrap:wrap}}
details.gmore>summary::-webkit-details-marker{{display:none}}
details.gmore>summary b{{font-weight:600}}
.gmore-t{{color:var(--mut);font-size:12.5px;flex:1;min-width:140px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.gmore-c{{font-size:11.5px;color:var(--accent);font-weight:600;margin-left:auto}}
.gmore-body{{padding:0 16px 14px;border-top:1px solid var(--line);padding-top:12px}}
.action-row{{display:grid;grid-template-columns:1.15fr 1fr;gap:14px;margin-top:14px}}
.action-card{{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:15px 18px}}
.dchips{{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}}
.dchip{{background:var(--inset);color:var(--ink2);border:1px solid var(--line);border-radius:99px;padding:3px 10px;font-size:11.5px;cursor:pointer;font-family:ui-monospace,'SF Mono',Menlo,monospace}}
.dchip.active{{background:var(--accent-soft);color:var(--accent);border-color:var(--accent);font-weight:600}}
.dojo-in{{width:100%;border:1px solid var(--line);border-radius:10px;padding:9px 11px;background:var(--inset);color:var(--ink);
  font:13px/1.5 ui-monospace,'SF Mono',Menlo,monospace;resize:vertical}}
.dojo-in:focus{{outline:2px solid var(--accent-soft);border-color:var(--accent)}}
.dojo-lights{{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:8px}}
.dl{{font-size:11px;font-weight:700;padding:2px 8px;border-radius:99px;background:var(--inset);color:var(--mut);border:1px solid var(--line)}}
.dl.on{{background:var(--ok-bg);color:var(--ok);border-color:var(--ok-bd)}}
.dojo-score{{font-size:11px;font-weight:700;color:var(--accent);text-transform:none;letter-spacing:0}}
.dojo-btns{{margin-left:auto;display:flex;gap:6px}}
.dojo-peek{{margin-top:8px;padding:8px 10px;border-radius:8px;background:var(--ok-bg);border:1px solid var(--ok-bd);font:12px/1.45 ui-monospace,'SF Mono',Menlo,monospace;color:var(--ink)}}
.rftabs{{display:inline-flex;gap:4px}}
.rftab{{background:var(--inset);color:var(--mut);border:1px solid var(--line);border-radius:6px;padding:2px 7px;font-size:10.5px;font-weight:700;cursor:pointer;text-transform:none;letter-spacing:0}}
.rftab.active{{background:var(--accent-soft);color:var(--accent);border-color:var(--accent)}}
.rules-pre{{background:var(--inset);border:1px solid var(--line);border-radius:10px;padding:10px 12px;font:12px/1.5 ui-monospace,'SF Mono',Menlo,monospace;
  color:var(--ink);white-space:pre-wrap;word-break:break-word}}
mark{{color:inherit;border-radius:4px;padding:0 3px;font-weight:500}}
mark.hl-t{{background:var(--hl-t)}} mark.hl-r{{background:var(--hl-r)}} mark.hl-w{{background:var(--hl-w)}} mark.hl-v{{background:var(--hl-v)}}
.hl-key{{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:11.5px;color:var(--mut);margin-bottom:10px}}
.anat-grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:14px}}
.anat{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:12px 14px}}
.anat-top{{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:7px}}
.anat-l{{font-size:12.5px;font-weight:600;color:var(--ink2)}}
.anat-v{{font-size:18px;font-weight:800}}
.anat-v.ok{{color:var(--ok)}} .anat-v.warn{{color:var(--warn)}} .anat-v.bad{{color:var(--bad)}}
.anat-s{{font-size:11.5px;color:var(--mut);margin-top:6px}}
.bullet{{position:relative;height:8px;background:var(--track);border-radius:99px;overflow:visible}}
.bullet>i{{display:block;height:100%;border-radius:99px}}
.bullet>i.ok{{background:var(--ok)}} .bullet>i.acc{{background:var(--accent)}} .bullet>i.warn{{background:var(--warn)}} .bullet>i.bad{{background:var(--bad)}}
.bullet .tick{{position:absolute;top:-3px;width:2px;height:14px;background:var(--ink);opacity:.45;border-radius:1px}}
.best-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}}
.best-card{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:14px 16px;display:flex;flex-direction:column;gap:8px}}
.best-top{{display:flex;justify-content:space-between;align-items:center}}
.best-loc{{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.07em;color:var(--mut)}}
.best-q{{font-size:13px;color:var(--ink);font-family:ui-monospace,'SF Mono',Menlo,monospace;line-height:1.55;flex:1}}
.best-chips{{display:flex;flex-wrap:wrap;gap:5px}}
.hchip{{font-size:11px;font-weight:600;padding:2px 8px;border-radius:99px;background:var(--ok-bg);color:var(--ok);border:1px solid var(--ok-bd)}}
.empty-box{{background:var(--surface);border:1px dashed var(--line);border-radius:12px;padding:14px 16px;font-size:13.5px;color:var(--mut)}}
.viz-grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}}
.viz-grid.two{{grid-template-columns:repeat(2,1fr)}}
.viz-card{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:14px 16px}}
.traj-svg{{width:100%;height:auto;display:block}}
.tr-v{{font-size:10px;font-weight:700;fill:var(--ink)}}
.tr-x{{font-size:10px;fill:var(--mut)}}
.delta-pill{{font-size:10.5px;font-weight:700;padding:1px 7px;border-radius:99px;text-transform:none;letter-spacing:0}}
.delta-pill.ok{{background:var(--ok-bg);color:var(--ok)}} .delta-pill.bad{{background:var(--bad-bg);color:var(--bad)}} .delta-pill.acc{{background:var(--accent-soft);color:var(--accent)}}
.proj-row{{display:grid;grid-template-columns:108px 1fr 62px;align-items:center;gap:9px;margin:7px 0;font-size:12px}}
.proj-n{{color:var(--ink2);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.proj-m{{text-align:right;color:var(--mut);font-size:11.5px}} .proj-m b{{color:var(--ink)}}
.comp-grid{{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}}
.comp-card{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:15px 17px;display:flex;flex-direction:column;gap:7px}}
.comp-h{{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}}
.comp-h b{{font-size:15.5px}}
.comp-lvl{{display:inline-flex;align-items:center;gap:8px}}
.segs{{display:inline-flex;gap:3px}}
.segs i{{display:inline-block;width:12px;height:6px;border-radius:2px;background:var(--track)}}
.segs i.on{{background:var(--accent)}}
.comp-s{{font-size:13.5px;color:var(--ink2)}}
.mini-ev{{list-style:none;display:flex;flex-direction:column;gap:4px}}
.mini-ev li{{font-size:12.5px;color:var(--mut);background:var(--inset);border-radius:7px;padding:5px 9px}}
.loc{{color:var(--mut);font-size:11.5px}}
.comp-next{{font-size:13px;color:var(--ink);padding-top:6px;border-top:1px solid var(--line);margin-top:auto}}
.comp-next span{{color:var(--accent);font-weight:700}}
.str-strip{{display:flex;flex-wrap:wrap;align-items:center;gap:7px;margin-top:12px}}
.str-k{{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin-right:4px}}
.str-chip{{font-size:12.5px;color:var(--ok);background:var(--ok-bg);border:1px solid var(--ok-bd);border-radius:8px;padding:3px 10px}}
.tufte{{background:var(--surface);border:1px solid var(--line);border-radius:12px;overflow:hidden}}
.trow{{display:grid;grid-template-columns:1.5fr 1fr 72px;align-items:center;gap:16px;padding:12px 16px;border-bottom:1px solid var(--line)}}
.trow:last-child{{border-bottom:none}}
.trow-l b{{font-size:14.5px}}
.trow-r{{font-size:12px;color:var(--mut);margin-top:2px}} .wt{{opacity:.75}}
.trow-coach{{font-size:12.5px;color:var(--ink2);margin-top:5px}} .trow-coach span{{color:var(--mut);font-weight:600}}
.trow-lvl{{display:flex;align-items:center;gap:8px;font-size:11.5px;color:var(--mut);margin-bottom:5px}}
.trow-s{{text-align:right;font-size:18px;font-weight:800}} .trow-s span{{font-size:11px;font-weight:400;color:var(--mut)}}
.tag{{font-size:10px;padding:2px 7px;border-radius:99px;font-weight:700;margin-left:5px;vertical-align:middle}}
.tag.s{{background:var(--ok-bg);color:var(--ok)}} .tag.w{{background:var(--bad-bg);color:var(--bad)}} .tag.ld{{background:var(--inset);color:var(--mut)}}
.notice{{background:var(--inset);border:1px solid var(--line);border-radius:10px;padding:10px 14px;font-size:13px;color:var(--ink2);margin-bottom:10px}}
.src-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px}}
.src{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:14px 16px}}
.src-top{{display:flex;justify-content:space-between;align-items:center}}
.src .sn{{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--ink2)}}
.src .sb{{font-size:11px;color:var(--mut)}}
.src .sv{{font-size:26px;font-weight:800;margin:4px 0 6px;letter-spacing:-.02em}} .src .sv span{{font-size:12px;font-weight:400;color:var(--mut)}}
.sbar{{height:6px;background:var(--track);border-radius:99px;overflow:hidden;margin-bottom:8px}}
.sbar i{{display:block;height:100%;border-radius:99px}}
.sbar i.ok{{background:var(--ok)}} .sbar i.acc{{background:var(--accent)}} .sbar i.warn{{background:var(--warn)}}
.src .sd{{font-size:12px;color:var(--mut)}} .sm-na{{color:var(--warn);font-weight:600}}
.cmp-wrap{{overflow-x:auto}}
.cmp{{width:100%;border-collapse:collapse;background:var(--surface);border:1px solid var(--line);border-radius:12px;overflow:hidden;font-size:13.5px}}
.cmp th,.cmp td{{padding:9px 14px;text-align:center;border-bottom:1px solid var(--line)}}
.cmp th:first-child,.cmp td:first-child{{text-align:left;font-weight:600;color:var(--ink)}}
.cmp th{{font-size:11px;text-transform:uppercase;letter-spacing:.07em;color:var(--mut);background:var(--inset)}}
.cmp tr:last-child td{{border-bottom:none}}
.hm{{font-weight:700}}
.hm-hi{{background:var(--ok-bg);color:var(--ok)}}
.hm-mid{{background:var(--inset);color:var(--ink2)}}
.hm-lo{{background:var(--bad-bg);color:var(--bad)}}
.hm.na{{color:var(--mut);font-weight:400}}
.kpi-strip{{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px;margin-bottom:12px}}
.kpi{{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:11px 13px}}
.kpi .n{{font-size:20px;font-weight:800;letter-spacing:-.02em;color:var(--ink)}}
.kpi .l{{font-size:11.5px;color:var(--mut);margin-top:1px}}
.stack-bar{{display:flex;height:12px;border-radius:6px;overflow:hidden;background:var(--track);gap:2px;margin:8px 0 10px}}
.stack-bar i{{display:block;height:100%}}
.seg-real{{background:var(--ok)}} .seg-acc{{background:var(--accent)}}
.seg-n1{{background:#94a3b8}} .seg-n2{{background:var(--warn)}} .seg-n3{{background:var(--bad)}} .seg-n4{{background:#64748b}}
.stack-leg{{display:flex;flex-wrap:wrap;gap:6px 12px;font-size:12px;color:var(--mut)}}
.sw{{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:5px;vertical-align:middle}}
.sw.real{{background:var(--ok)}} .sw.acc{{background:var(--accent)}}
.sw.n1{{background:#94a3b8}} .sw.n2{{background:var(--warn)}} .sw.n3{{background:var(--bad)}} .sw.n4{{background:#64748b}}
.tbar{{display:grid;grid-template-columns:92px 1fr 38px;align-items:center;gap:8px;font-size:12px;color:var(--ink2);margin:5px 0}}
.tbar span{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.tbar b{{display:block;height:7px;background:var(--track);border-radius:99px;overflow:hidden}}
.tbar b>i{{display:block;height:100%;background:var(--accent);border-radius:99px}}
.tbar em{{font-style:normal;text-align:right;color:var(--mut);font-size:11.5px}}
section details:not(.gmore){{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:11px 15px;margin-top:14px}}
section details:not(.gmore)>summary{{cursor:pointer;color:var(--mut);font-size:13px;font-weight:600}}
section details:not(.gmore) p{{color:var(--mut);font-size:12.5px;margin-top:8px;line-height:1.6}}
.foot-note{{font-size:12px;color:var(--mut);margin-top:10px}}
code{{background:var(--inset);padding:1px 5px;border-radius:4px;font-size:12.5px;font-family:ui-monospace,'SF Mono',Menlo,monospace}}
footer{{text-align:center;color:var(--mut);font-size:12.5px;margin-top:40px;padding-top:16px;border-top:1px solid var(--line)}}
@media(max-width:860px){{.hero,.focus-row,.action-row,.verdict-grid,.comp-grid,.viz-grid,.viz-grid.two{{grid-template-columns:1fr}}.anat-grid{{grid-template-columns:repeat(2,1fr)}}}}
@media(max-width:640px){{.ba{{grid-template-columns:1fr}}.trow{{grid-template-columns:1fr;gap:8px}}.trow-s{{text-align:left}}}}
</style></head><body><div class="wrap">

<div class="topbar">
  <div class="brand">
    <h1>AI Fluency</h1>
    <span class="meta">{_esc(meta_line)}</span>
  </div>
  <button type="button" class="theme-btn" id="themeToggle" onclick="toggleTheme()">☾ Dark</button>
</div>

{prov_banner}
{analysis_status_html}

<div class="hero">
  <div class="panel">{gauge_html}</div>
  <div class="panel">{radar_html}</div>
  <div class="panel">
    <div class="panel-k">Driving style <span>{a['delegation_score']}/100 delegation</span></div>
    <div class="arch-h"><h2>{_esc(a['label'])}</h2></div>
    <p class="arch-b">{_esc(arch_blurb)}</p>
    {"".join(aff_rows)}
    {arch_hedge}
  </div>
</div>

{coach_read_html}

<section>
  <h3>What to improve — and exactly how</h3>
  <div class="focus-row">{featured_card}{side_col_html}</div>
  {more_cards}
  {action_row_html}
</section>

{best_prompts_html}

{patterns_html}

{skill_map_section}

{source_mix_html}

<section>
  <h3>How much data this is based on</h3>
  <div class="kpi-strip">
    <div class="kpi"><div class="n">{len(corpus.real_prompts):,}</div><div class="l">real prompts</div></div>
    <div class="kpi"><div class="n">{corpus.files}</div><div class="l">sessions</div></div>
    <div class="kpi"><div class="n">{len(corpus.projects)}</div><div class="l">projects</div></div>
    <div class="kpi"><div class="n">{days}d</div><div class="l">span</div></div>
    <div class="kpi"><div class="n">{active_h:.0f}h</div><div class="l">active time</div></div>
    <div class="kpi"><div class="n">{corpus.total_bytes/1e6:.1f} MB</div><div class="l">parsed</div></div>
    {archive_tile}
  </div>
  {data_viz_html}
  {retention_note}
  <details><summary>Methodology &amp; honesty (click to expand)</summary>
    <p><b>Only real prompts are scored.</b> Tool results, subagent turns, meta/injected harness blocks, and pastes over {MAX_HUMAN_PROMPT_CHARS:,} chars are stripped before scoring.</p>
    <p><b>Rate-based &amp; saturated.</b> Every dimension is a per-prompt or per-opportunity rate passed through min(1, rate/target) so volume can never inflate the score. Weights: Briefing 24%, Verification 22%, Context-setting 22%, Iteration 18%, Toolcraft 14%.</p>
    <p><b>Confidence shrinkage.</b> Thin dimensions pull toward 50 in proportion to opportunity count. {_esc(low_data_note)}</p>
    <p><b>Agency separation.</b> Score rates the collaboration; archetype rates your driving style alone, discounting agent-driven Verification ({int(AGENCY['Verification']*100)}%) and Context ({int(AGENCY['Context']*100)}%). Active time caps idle gaps at {GAP_CAP_SECONDS//60} min.</p>
    <p><b>Limits:</b> Heuristic (English, Spanish, and Portuguese cues); terse conversational follow-ups can under-score Briefing.</p>
  </details>
</section>

<footer>Generated locally by AI Fluency v2 · your transcripts never left this machine.</footer>
</div>
<script>
function toggleTheme(){{
  var r=document.documentElement,d=r.getAttribute('data-theme')==='dark';
  r.setAttribute('data-theme',d?'light':'dark');
  var b=document.getElementById('themeToggle');
  if(b)b.textContent=d?'☾ Dark':'☀ Light';
}}
function _copyTxt(txt,btn,lbl){{
  function ok(){{btn.textContent='Copied ✓';setTimeout(function(){{btn.textContent=lbl;}},1600);}}
  function fb(){{var t=document.createElement('textarea');t.value=txt;t.style.position='fixed';t.style.opacity='0';document.body.appendChild(t);t.select();try{{document.execCommand('copy');ok();}}catch(e){{}}document.body.removeChild(t);}}
  if(navigator.clipboard&&navigator.clipboard.writeText){{navigator.clipboard.writeText(txt).then(ok,fb);}}else{{fb();}}
}}
function copyPrompt(btn){{
  var p=btn.closest('.after').querySelector('.copy-src');
  if(!p)return;
  _copyTxt(p.textContent.replace(/^[“"]|[”"]$/g,''),btn,'Copy');
}}
function copyPre(btn){{
  var p=btn.closest('.rules-card').querySelector('.copy-src');
  if(p)_copyTxt(p.textContent,btn,'Copy rule block');
}}
function setRuleFile(btn,fn){{
  var card=btn.closest('.rules-card');
  card.querySelectorAll('.rftab').forEach(function(b){{b.classList.remove('active');}});
  btn.classList.add('active');
  var nm=card.querySelector('.rf-name');
  if(nm)nm.textContent=fn;
}}
function dojoEval(ta){{
  var card=ta.closest('.dojo'),t=ta.value||'';
  var has={{
    target:/([\\w./\\-]+\\.(py|js|ts|tsx|jsx|html|css|md|json|sh|ya?ml|toml|rs|go|java|php)|`[^`]+`|\\b\\w+\\(\\)|\\/\\w+\\/\\w+)/i.test(t),
    rule:/\\b(only|must|should|shouldn't|don't|do not|never|always|keep|ensure|instead of|without|except|exactly|s[oó]lo|solamente|no\\s+(?:toques?|rompas?|cambies?)|aseg[uú]rate|sin\\s+(?:tocar|romper)|apenas|n[aã]o\\s+(?:toque|quebre)|sem\\s+(?:tocar|quebrar)|\\d+(px|ms|s|%|\\s+rows?|\\s+chunks?))\\b/i.test(t),
    why:/\\b(so that|because|in order to|for the|so it|so we|so i|to prevent|to avoid|para\\s+que|el\\s+objetivo\\s+es|porque|para\\s+evitar|o\\s+objetivo\\s+[eé])\\b/i.test(t),
    check:/\\b(pytest|unittest|jest|vitest|phpunit|php\\s+-l|composer\\s+test|npm test|npm run|ruff|mypy|tsc|curl|run (the )?(tests?|suite|build|lint|checks?)|verify|confirm|corre\\s+(?:los\\s+)?tests?|verifica|confirma|rode\\s+os\\s+testes)\\b/i.test(t)
  }};
  var n=0;
  card.querySelectorAll('.dl').forEach(function(el){{
    var ok=!!has[el.getAttribute('data-k')];
    el.classList.toggle('on',ok);
    if(ok)n++;
  }});
  var sc=card.querySelector('.dojo-score');
  if(sc)sc.textContent=n+'/4 anchors'+(n===4?' · Ready ✓':'');
}}
function dojoPick(btn){{
  var card=btn.closest('.dojo'),ta=card.querySelector('.dojo-in');
  card.querySelectorAll('.dchip').forEach(function(b){{b.classList.remove('active');}});
  btn.classList.add('active');
  ta.value=btn.getAttribute('data-before')||'';
  dojoEval(ta);
  var pk=card.querySelector('.dojo-peek'),pb=card.querySelector('[onclick*="dojoPeek"]');
  var aft=btn.getAttribute('data-after')||'';
  if(pk){{pk.style.display='none';pk.setAttribute('data-after',aft);pk.textContent='';}}
  if(pb){{pb.style.display=aft?'inline-block':'none';}}
}}
function dojoPeek(btn){{
  var card=btn.closest('.dojo'),pk=card.querySelector('.dojo-peek'),aft=pk.getAttribute('data-after')||'';
  if(!aft)return;
  if(pk.style.display==='none'){{pk.textContent=aft;pk.style.display='block';}}else{{pk.style.display='none';}}
}}
function dojoCopy(btn){{
  var ta=btn.closest('.dojo').querySelector('.dojo-in');
  if(ta)_copyTxt(ta.value,btn,'Copy rewrite');
}}
document.addEventListener('DOMContentLoaded',function(){{document.querySelectorAll('.dojo-in').forEach(dojoEval);}});
</script>
</body></html>"""


def _skill_levels(result):
    """Map dimension scores to L1-L5 skill levels with now/next text."""
    def lvl(score):
        return max(1, min(5, int(score // 20) + 1))
    s = result["shrunk"]
    defs = [
        ("Briefing & specificity", "Direction",
         "name a goal + one anchor (path, constraint, or acceptance test) in most action prompts",
         {1: "Mostly short nudges with little context.", 2: "Occasional context; one constraint sometimes.",
          3: "Most prompts carry a goal + one anchor.", 4: "Goal + constraint + criterion are common.",
          5: "Consistently high-context with front-loaded rules."}),
        ("Verification discipline", "Verification",
         "end edit-bursts by running the tests / the app before moving on",
         {1: "Edits accepted blind, almost no checks.", 2: "Verifies occasionally.",
          3: "Verifies most bursts of edits.", 4: "Verifies nearly every change.",
          5: "Verification is a reflex — stated up front and layered."}),
        ("Context grounding (read→edit)", "Context",
         "have the agent read the target file before changing it",
         {1: "Often edits files it never read.", 2: "Reads before editing about half the time.",
          3: "Usually points the agent at the right place first.", 4: "Routinely reads target + deps before changing.",
          5: "Deliberate exploration before non-trivial changes."}),
        ("Iteration & recovery", "Iteration",
         "make corrections name a symptom + the exact rule, in one line",
         {1: "Low-info rejections, long loops.", 2: "Corrects but vaguely.",
          3: "Mixes precise and bare corrections.", 4: "Low correction rate, mostly specific.",
          5: "Surgical feedback; turns misses into reusable rules."}),
        ("Toolcraft & orchestration", "Toolcraft",
         "reach past the shell — search, planning, delegation for the right jobs",
         {1: "Effectively one tool.", 2: "The core trio (Bash/Read/Edit).",
          3: "Adds search/web and some planning.", 4: "Comfortable with MCP + balanced spread.",
          5: "20+ tools used appropriately, low concentration."}),
    ]
    out = []
    for name, dim, nxt, rub in defs:
        L = lvl(s[dim])
        out.append({"name": name, "dim": dim, "level": L, "now": rub[L],
                    "what": SKILL_TEACH[dim]["what_it_is"],
                    "next": nxt if L < 5 else "maintain this — it's a real strength."})
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _merge_archive(files, adapter, args):
    """Default-mode archive maintenance: mirror this run's transcripts into the persistent
    archive, then merge live + archived (deduped by session identity). Only files belonging
    to `adapter` are read back, so one source's archived sessions never leak into another's
    report. Returns (files, archive_info)."""
    archive_dir = os.path.expanduser(args.archive)
    new = updated = 0
    if not args.no_archive:
        new, updated = archive_transcripts(files, archive_dir)
    arch_files = _filter_transcripts(glob.glob(os.path.join(archive_dir, "**", "*.jsonl"), recursive=True))
    arch_files = [p for p in arch_files if adapter.owns_file(p)]
    merged = _dedupe_sessions(files + arch_files)
    archive_info = {
        "dir": args.archive, "enabled": not args.no_archive,
        "live_sessions": len(files), "archived_sessions": len(arch_files),
        "merged_sessions": len(merged), "new": new, "updated": updated,
    }
    # If most of what we're analyzing comes only from the archive (not this machine's
    # live transcripts), a shared/synced archive could be feeding in someone else's data.
    archive_only = archive_info["merged_sessions"] - archive_info["live_sessions"]
    if archive_only > max(25, 2 * archive_info["live_sessions"]):
        print(f"  Note: {archive_only} of {archive_info['merged_sessions']} analyzed sessions exist "
              f"only in the archive ({args.archive}), not in your live transcripts. If that archive "
              f"is shared or synced across people/machines, this report may mix in data that isn't "
              f"yours — point --archive at a private, per-person path.", file=sys.stderr)
    return merged, archive_info


def _evidence_matches_additive(ev_data, corpus, source=None):
    """Accept bounded append-only growth from the active session between Step 1 and Step 3
    while rejecting foreign, shrunk, cross-source, or stale evidence bundles."""
    if not isinstance(ev_data, dict) or corpus is None:
        return False
    meta = ev_data.get("meta") or {}
    if not meta.get("run_fingerprint"):
        return False
    ev_source = ev_data.get("source")
    if ev_source and source and ev_source != source:
        return False
    ev_n = meta.get("real_prompts")
    cur_n = len(corpus.real_prompts)
    if not isinstance(ev_n, int) or ev_n <= 0:
        return False
    delta = cur_n - ev_n
    if delta <= 0 or delta > max(25, int(ev_n * 0.05)):
        return False
    samples = (ev_data.get("behavior") or {}).get("sample_prompts")
    if not isinstance(samples, list) or not samples:
        return False
    cur_texts = {_scrub_paths(p["text"][:600]) for p in corpus.real_prompts}
    cur_tagged = {(p.get("source"), _scrub_paths(p["text"][:600])) for p in corpus.real_prompts}
    for s in samples:
        if not isinstance(s, dict) or not s.get("text"):
            return False
        if s.get("source"):
            if (s["source"], s["text"]) not in cur_tagged:
                return False
        elif s["text"] not in cur_texts:
            return False
    return True


def _load_analysis(args, current_fp, corpus=None, source=None):
    """Load + provenance-gate an --analysis file. Returns (analysis, note, error_rc);
    error_rc is non-zero only when the file itself is unreadable. Shared by the
    single-source and combined paths - the fingerprint math is identical."""
    if not args.analysis:
        return None, None, 0
    try:
        with open(os.path.expanduser(args.analysis), encoding="utf-8") as f:
            analysis = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"Could not read --analysis {args.analysis}: {e}", file=sys.stderr)
        return None, None, 1
    # Don't blindly trust the analysis file: it lives at a fixed, reused path, so it
    # may be empty (the AI stage no-op'd) or left over from a different run/person.
    # Validate shape + provenance; on any failure render the deterministic report
    # only, and say so, rather than pasting someone else's verdict into this report.
    if not isinstance(analysis, dict) or not analysis.get("skill_map"):
        print("  Note: --analysis had no usable skill map (the AI stage may not have run); "
              "rendering the deterministic report only.", file=sys.stderr)
        return None, "the AI skill-map stage returned no usable output", 0
    if args.analysis_evidence:
        # Deterministic provenance gate: the analysis is valid for this run if its evidence
        # fingerprints to THIS run's data, or reflects bounded append-only growth from the
        # active session between Step 1 and Step 3.
        ev_data = None
        try:
            with open(os.path.expanduser(args.analysis_evidence), encoding="utf-8") as f:
                ev_data = json.load(f)
        except (OSError, json.JSONDecodeError):
            ev_data = None
        evidence_fp = ((ev_data.get("meta") or {}).get("run_fingerprint")
                       if isinstance(ev_data, dict) else None)
        if evidence_fp != current_fp and not _evidence_matches_additive(ev_data, corpus, source):
            print(f"  Note: the --analysis does not match this run (its evidence fingerprint "
                  f"{evidence_fp} != {current_fp}). Ignoring it so it can't leak into this "
                  f"report; rendering the deterministic report only.", file=sys.stderr)
            return None, ("the saved AI analysis was produced from a different run / "
                          "dataset, so it was not used"), 0
        return analysis, None, 0
    # Manual --analysis with no evidence binding: if the file itself happens to carry a
    # run_fingerprint, honor it; otherwise merge (back-compat with hand-written analyses).
    supplied_fp = analysis.get("run_fingerprint")
    if supplied_fp and current_fp and supplied_fp != current_fp:
        print(f"  Note: the supplied --analysis was produced from a DIFFERENT run "
              f"(fingerprint {supplied_fp} != {current_fp}). Ignoring it so it can't "
              f"leak into this report; rendering the deterministic report only.",
              file=sys.stderr)
        return None, ("the saved AI analysis was produced from a different run / "
                      "dataset, so it was not used"), 0
    return analysis, None, 0


def _record_and_read_history(archive_dir, source_key, result, corpus, record=True):
    """Read and optionally append a tiny score snapshot in <archive>/insight_history.json.
    Stored as .json (never .jsonl) and skipped when --no-archive or explicit paths are used."""
    if not archive_dir:
        return []
    path = os.path.join(os.path.expanduser(archive_dir), "insight_history.json")
    hist = []
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                loaded = json.load(fh)
                if isinstance(loaded, list):
                    hist = loaded
    except (OSError, json.JSONDecodeError):
        hist = []

    scoped = [h for h in hist if isinstance(h, dict) and h.get("source") == source_key]
    fp = result.get("fingerprint")
    if record and (not scoped or scoped[-1].get("fp") != fp):
        now = datetime.now()
        lbl = now.strftime("%b %-d") if sys.platform != "win32" else now.strftime("%b %d")
        entry = {
            "ts": now.isoformat(timespec="seconds"),
            "label": lbl,
            "source": source_key,
            "fp": fp,
            "overall": int(result["overall"]),
            "prompts": len(corpus.real_prompts),
        }
        hist.append(entry)
        hist = hist[-60:]
        scoped = [h for h in hist if isinstance(h, dict) and h.get("source") == source_key]
        tmp = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(hist, fh, indent=2)
            os.replace(tmp, path)
        except OSError:
            pass
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    return scoped


# Keep labels, whole phrases, and agreeing tool/file signals together. The first
# matching case in this list wins a tie, so specific work goes before broad work.
_V2_USE_FAMILIES = {
    "research": "Research & analysis",
    "software": "Software work",
    "ideas_design": "Ideas & design",
    "customers": "Customer work",
    "operations": "Operations & checks",
    "learning": "Learning & notes",
}
# Each phrase is a short regular expression for a whole phrase (English and Spanish). Spaces
# match any run of spaces. A tool or file signal can only add 1 point, so wording decides.
_V2_USE_CASES = (
    ("software", "code_review", "Code review", "Review", (
        r"code review", r"(?:review|audit|critique|check) (?:(?:the|this|my|our|his|her|that) )?(?:code|codebase|pr|"
        r"pull request|diff|branch(?:es)?|commits?|repo|implementation|changes|patch|tests)",
        r"review (?:this|the|my) (?:work|plan|fix|fixes)", r"security review", r"review (?:his|her|their|the) review",
        r"(?:is|are) (?:the|these|my) tests? (?:actually )?testing",
        r"revisi[oó]n de c[oó]digo", r"(?:revisa|audita|critica) (?:el|este|mi|los|las|la) (?:c[oó]digo|pr|diff|rama|"
        r"repo|cambios|implementaci[oó]n|pruebas)")),
    ("software", "bug_fixing", "Bug fixing", "Bugs", (
        r"bugs?", r"buggy", r"debug(?:ging)?", r"stack trace", r"traceback", r"crash(?:es|ing|ed)?",
        r"failing tests?", r"tests? (?:are )?failing", r"(?:fix|patch) (?:the |this |these |a )?(?:error|issue|"
        r"issues|problem|crash|regression|leak)s?", r"(?:it'?s|is|its) not working", r"(?:doesn'?t|does not) work",
        r"is broken", r"(?:keeps?|still) (?:failing|crashing|broken)", r"error (?:message|when|in|on)",
        r"(?:is|it'?s|its) not (?:opening|loading|starting|launching)", r"(?:won'?t|doesn'?t) (?:open|load|start)",
        r"troubleshoot(?:ing)?",
        r"arregla (?:el|este|los|un) (?:bug|error|fallo|problema)",
        r"corrige (?:el|este|los|un) (?:bug|fallo|problema|error(?! de ortograf))",
        r"depura(?:r)?", r"no funciona", r"se (?:cae|rompe|rompi[oó])", r"est[aá] fallando", r"prueba que falla")),
    ("research", "trend_forecasting", "Trend forecasting", "Trends", (
        r"forecast(?:ing|s)?", r"predict (?:demand|growth|sales|the market)", r"projections?", r"monte ?carlo",
        r"(?:\d+k?|bull|base|bear|best|worst)[- ](?:case )?scenarios?", r"future (?:trends|of)",
        r"where (?:is|are) .{1,30} heading", r"(?:market|industry|future|tech|ai|current) trends",
        r"probability of success",
        r"pron[oó]stic(?:o|a|ar)", r"proyecci[oó]n(?:es)?", r"tendencias?", r"escenarios", r"predecir")),
    ("research", "data_analysis", "Data analysis", "Data", (
        r"data analysis", r"analy[sz]e (?:the |this |these |my |our )?(?:data|dataset|numbers|metrics|csv|"
        r"spreadsheet|logs|results|usage|stats|statistics)", r"datasets?", r"csv", r"spreadsheets?", r"excel",
        r"sql", r"metrics", r"kpis?", r"ctr", r"cvr", r"conversion rates?", r"funnel", r"(?:this|the|a) graph",
        r"(?:this|the|a) chart", r"plot (?:the|this)", r"pivot table", r"(?:act|think) like a data analy[sz]t",
        r"an[aá]lisis de datos", r"analiza (?:los|estos|mis) datos", r"m[eé]tricas", r"hoja de c[aá]lculo",
        r"gr[aá]fic[oa]", r"embudo", r"tasa de conversi[oó]n")),
    ("research", "market_research", "Market research", "Research", (
        r"market research", r"research", r"researching", r"competitors?", r"competitive analysis", r"the market",
        r"market (?:size|map|landscape|opportunit(?:y|ies))", r"reverse[- ]engineer(?:ing)?", r"benchmarks?",
        r"look (?:it )?up", r"search (?:the web|online|the internet|on the internet)", r"find (?:out|the best)",
        r"best (?:options|tools?|jobs|places?|way to)", r"compare (?:tools|options|products|prices|plans|models|"
        r"providers|vendors)", r"what (?:else )?(?:is|exists) out there", r"state of the art", r"landscape",
        r"investiga(?:r|ci[oó]n)?", r"investigaci[oó]n de mercado", r"estudio de mercado", r"competencia",
        r"competidores", r"el mercado", r"busca (?:en internet|informaci[oó]n|opciones)",
        r"compara (?:herramientas|opciones|precios|planes)")),
    ("ideas_design", "interface_design", "Interface design", "Design", (
        r"interface design", r"ui", r"ux", r"user interface", r"layout", r"mockups?", r"wireframes?", r"figma",
        r"typography", r"look and feel", r"visual design", r"color palette", r"landing page design",
        r"(?:re)?design (?:(?:a|an|the|this|my|our|new) )?(?:screen|page|ui|interface|layout|app|site|website|"
        r"landing|component|card|dashboard|home|homepage|report)", r"redesign", r"improve (?:the )?design",
        r"better design", r"more (?:modern|sleek|clean|minimal|beautiful)", r"make it (?:look )?(?:beautiful|"
        r"modern|sleek|cleaner|prettier|cute)",
        r"dise[nñ]o de interfaz", r"interfaz", r"dise[nñ]a (?:una|la|el) (?:pantalla|p[aá]gina|interfaz|app|landing)",
        r"redise[nñ]a", r"tipograf[ií]a", r"m[aá]s (?:moderno|bonito|limpio|elegante)", r"maqueta(?:ci[oó]n)?")),
    ("ideas_design", "ideation", "Ideation & brainstorming", "Ideas", (
        r"brainstorm(?:ing)?", r"ideas?", r"come up with", r"think of (?:new |other |more )?ways", r"what (?:could|"
        r"can|should) (?:i|we) (?:do|build|make|sell)", r"options for", r"most ambitious", r"cofounder",
        r"how (?:can|could) (?:i|we) (?:make money|monetize|grow|win|scale|get)", r"business (?:ideas?|model)",
        r"pitch (?:deck|ideas)",
        r"lluvia de ideas", r"qu[eé] (?:podemos|puedo) hacer", r"opciones para", r"formas de",
        r"modelo de negocio")),
    ("customers", "customer_support", "Customer support replies", "Support", (
        r"customer support", r"support (?:ticket|reply|email)", r"(?:reply|respond|answer) to (?:this |the |a )?"
        r"(?:customer|client|user|ticket|complaint|review)", r"draft (?:a |an )?(?:support )?(?:reply|response) to "
        r"(?:a |the |this )?(?:customer|client|user)",
        r"atenci[oó]n al cliente", r"responde (?:a este|al) (?:cliente|usuario)", r"ticket de soporte",
        r"respuesta de soporte")),
    ("customers", "marketing_copy", "Marketing copy", "Marketing", (
        r"marketing", r"copywriting", r"ad copy", r"ads?", r"campaign", r"tagline", r"slogan",
        r"(?:social|linkedin|twitter|x|instagram|tiktok) (?:media )?posts?", r"tweets?", r"newsletter",
        r"product description", r"landing page copy", r"flyer", r"promo(?:tional)?", r"reel", r"captions?",
        r"seo", r"brand(?:ing)?", r"launch (?:post|video|announcement)",
        r"publicidad", r"anuncios?", r"campa[nñ]a", r"publicaci[oó]n", r"redes sociales", r"eslogan",
        r"descripci[oó]n del producto", r"texto (?:publicitario|de ventas)")),
    ("customers", "customer_feedback", "Customer feedback review", "Feedback", (
        r"(?:customer|user|client|student|learner)s?'? (?:feedback|reviews|complaints|comments|interviews)",
        r"survey(?: responses)?", r"nps", r"feedback (?:from|of) (?:users|people|customers|students)",
        r"what (?:users|people|customers|students) (?:are saying|think|want)", r"(?:the |all )?(?:feedbacks?|"
        r"comments) (?:on|about) the (?:product|class|course|app)", r"read all the comments",
        r"comentarios de (?:usuarios|clientes|estudiantes)", r"encuestas?", r"retroalimentaci[oó]n",
        r"rese[nñ]as", r"quejas", r"opiniones de (?:usuarios|clientes)")),
    ("operations", "process_automation", "Process automation", "Automation", (
        r"automat(?:e|ed|ion|ically)", r"cron(?:tab| jobs?)?", r"on a schedule",
        r"schedul(?:e|ed|ing) (?:a |the |this |it |that )?(?:task|job|run|agent|report|check|reminder)s?",
        r"every (?:day|morning|week|hour|night|monday)", r"workflows?", r"pipelines?",
        r"(?:git|pre-commit|claude|stop|session) hooks?", r"a hook (?:that|to)", r"recurring",
        r"background (?:job|agent|task)", r"daily (?:report|digest|summary|brief)", r"zapier", r"n8n",
        r"set up (?:a |an |the )?(?:bot|agent|integration)", r"integrat(?:e|ion)",
        r"automatiza(?:r|ci[oó]n)?", r"tarea programada", r"programa(?:r)? (?:una )?tarea", r"cada (?:d[ií]a|"
        r"ma[nñ]ana|semana|hora)", r"flujo de trabajo", r"recurrente")),
    ("operations", "policy_checks", "Policy checks", "Policy", (
        r"polic(?:y|ies)", r"compliance", r"guidelines?", r"terms of (?:service|use)", r"legal(?:ly)?", r"contract",
        r"gdpr", r"privacy", r"security (?:review|audit|check)", r"(?:is|are) (?:it|this|they) (?:safe|secure|"
        r"allowed|legal)", r"(?:make sure|check) (?:it'?s |its |it is )?(?:safe|secure)", r"vulnerab\w*",
        r"flagged", r"licen[cs]e", r"identifiable info\w*", r"pii", r"(?:review|sign) this (?:document|form|"
        r"agreement)", r"(?:told|asked) me to sign",
        r"pol[ií]tica", r"cumplimiento", r"contrato", r"privacidad", r"seguridad", r"es seguro", r"licencia",
        r"datos personales")),
    ("learning", "meeting_summaries", "Meeting summaries", "Meetings", (
        r"meetings?", r"meeting transcripts?", r"call notes", r"standup", r"recap", r"rundown",
        r"catch me up", r"what (?:is|'s) happening (?:in|on|at) (?:slack|the (?:team|company|channels?))",
        r"what did i miss", r"slack (?:channels?|threads?|messages|dms?)", r"(?:channels?|threads?) (?:in|on) slack",
        r"(?:spider|read|check|go through|summari[sz]e) (?:all )?(?:the |my )?(?:slack|gmail|emails?|inbox|"
        r"channels|threads|dms?)",
        r"summari[sz]e (?:the |this |these |my |all )?(?:meeting|call|thread|channel|conversation|emails?|"
        r"inbox|messages|discussion|notes)",
        r"reuni[oó]n(?:es)?", r"acta", r"transcripci[oó]n", r"notas de la reuni[oó]n", r"resumen de la",
        r"resume (?:la|el|los|las) (?:reuni[oó]n|hilo|canal|conversaci[oó]n|mensajes)", r"canales",
        r"ponme al d[ií]a", r"qu[eé] est[aá] pasando")),
    ("learning", "learning", "Learning & explanation", "Learning", (
        r"explain(?:s|ed)?", r"exlain", r"teach me", r"help me understand", r"how does .{1,40} work",
        r"walk me through", r"i want to learn", r"what (?:does|do) .{1,30} mean", r"what is (?:a|an|the)? ?\w+\?",
        r"difference between", r"how (?:do|can) i (?:connect|install|set up|setup|use|get|find|make|do|go)",
        r"eli5",
        r"ay[uú]dame a entender", r"expl[ií]ca(?:me)?", r"ens[eé][nñ]ame", r"c[oó]mo funciona",
        r"quiero aprender", r"qu[eé] significa", r"diferencia entre", r"c[oó]mo (?:hago|puedo|se)")),
    ("software", "feature_building", "Feature building", "Building", (
        r"(?:add|build|create|make|implement|develop|code|scaffold|ship|write) (?:(?:a|an|the|this|my|our|new|"
        r"simple|small|full|basic|local|web|mobile|\w+) ){0,3}(?:app|apps|application|feature|tool|website|site|"
        r"web ?app|landing(?: page)?|game|script|bot|extension|plugin|cli|api|endpoint|component|dashboard|"
        r"mvp|prototype|server|integration|button|page|module|function|mode|screen)s?",
        r"new feature", r"implement(?:ation)?", r"bring it back to life", r"recreate it",
        r"(?:i )?(?:want|need) (?:a|an) (?:\w+ )?(?:page|app|site|website|landing|tool|game)",
        r"(?:quiero|necesito) (?:una|un) (?:\w+ )?(?:p[aá]gina|app|aplicaci[oó]n|sitio|web|landing|herramienta|juego)",
        r"(?:a|the) (?:\w+ )?clone", r"port (?:it|this)", r"deploy", r"ship it",
        r"(?:crea|construye|haz|implementa|desarrolla|programa|agrega|a[nñ]ade) (?:(?:una|un|el|la|nueva|nuevo|"
        r"mi) )?(?:app|aplicaci[oó]n|funci[oó]n|funcionalidad|herramienta|p[aá]gina|sitio|web|juego|script|bot|"
        r"extensi[oó]n|componente|tablero|dashboard|prototipo|servidor|integraci[oó]n|bot[oó]n)",
        r"nueva funci(?:[oó]n|onalidad)", r"implementa(?:r|ci[oó]n)?")),
)
_V2_USE_PATTERNS = tuple(
    (family, key, name, short,
     re.compile(r"(?<!\w)(?:" + "|".join(phrase.replace(" ", r"\s+") for phrase in phrases) + r")(?!\w)", re.I))
    for family, key, name, short, phrases in _V2_USE_CASES
)
_V2_SEARCH_TOOLS = {"web_search", "websearch", "web_fetch", "webfetch", "google_search", "search_web", "fetch"}


def _v2_classify_use(prompts, actions):
    """The use case of one conversation, None when unclear, False when no message is the person's."""
    prompts = [text for text in (_v2_human_text(text) for text in prompts)
               if text and not _V2_SMALL_TALK_RE.fullmatch(text) and not _V2_FOLLOWUP_RE.fullmatch(text)]
    if not prompts:
        return False
    # Read the person's own words: a pasted letter mentioning "meetings" is not a meeting summary.
    # A pasted brief with only a heading in front of it is the request itself.
    own = [_v2_own_words(text) for text in prompts]
    prompts = [mine if len(_v2_words(mine)) >= 3 and not mine.lstrip().startswith("#") else text[:1500]
               for mine, text in zip(own, prompts)]
    # Paths and links name folders and sites, not the work ("Strategy/plan.md" is not strategy work).
    prompts = [re.sub(r"https?://\S+|(?:~|\.{1,2})?(?:/[^\s/]+){2,}/?|\S+\.(?:md|pdf|docx?|txt|json|py|png)\b",
                      " ", text) for text in prompts]
    later = "\n".join(prompts[1:])
    files = {os.path.splitext(tool.get("file") or "")[1].lower() for tool in actions}
    names = {tool["name"] for tool in actions}
    commands = " ".join(tool.get("cmd") or "" for tool in actions if isinstance(tool.get("cmd"), str))
    edits = [tool for tool in actions if tool["name"] in EDIT_TOOLS]
    code_edit = any(_V2_CODE_FILE_RE.search(tool.get("file") or "") for tool in edits)
    data_files = {".csv", ".xlsx", ".xls", ".tsv", ".ipynb", ".parquet", ".sql"}
    signals = {
        "market_research": bool(names & _V2_SEARCH_TOOLS),
        "trend_forecasting": bool(names & _V2_SEARCH_TOOLS or files & data_files),
        "data_analysis": bool(files & data_files) or bool(re.search(r"\b(?:pandas|duckdb|sqlite3|psql)\b", commands)),
        "interface_design": bool(files & {".html", ".css", ".scss", ".fig", ".svg"})
            or any("browser" in name or "preview" in name or "screenshot" in name or "figma" in name
                   for name in names),
        "process_automation": any("cron" in name or "schedule" in name or "workflow" in name or "hook" in name
                                  for name in names)
            or bool(re.search(r"\b(?:cron|crontab|launchctl|hooks?)\b", commands)),
        "code_review": bool(re.search(r"\bgit\s+(?:diff|log|show)\b|\bgh\s+pr\s+(?:diff|view|checks)\b", commands)),
        "bug_fixing": code_edit,
        "feature_building": code_edit,
        "meeting_summaries": any("slack" in name or "transcript" in name or "gmail" in name for name in names),
    }
    best = None
    best_score = 4
    for _, key, _, _, pattern in _V2_USE_PATTERNS:
        first_matches = {" ".join(match.group().lower().split()) for match in pattern.finditer(prompts[0])}
        later_matches = {" ".join(match.group().lower().split()) for match in pattern.finditer(later)}
        score = 7 * min(2, len(first_matches)) + 5 * min(2, len(later_matches)) + int(signals.get(key, False))
        if score > best_score:
            best_score = score
            best = key
    return best


def _v2_uses(classifications):
    counts = Counter(key for key in classifications if key)
    # A conversation with no message from the person (only relayed or automatic text) is not one of theirs.
    total = sum(key is not False for key in classifications)
    classified = sum(counts.values())
    families = defaultdict(list)
    for family, key, name, short, _ in _V2_USE_CASES:
        if counts[key]:
            families[family].append({"key": key, "name": name, "short": short, "n": counts[key]})
    ordered = sorted(families, key=lambda family: -sum(use["n"] for use in families[family]))
    return {"show": total >= 20 and classified * 5 >= total * 3,
            "total": total, "classified": classified,
            "families": [{"key": family, "name": _V2_USE_FAMILIES[family],
                          "uses": sorted(families[family], key=lambda use: -use["n"])}
                         for family in ordered]}


# Model names keep a family and a version and nothing else. A name outside this list becomes
# "other": a custom deployment or fine-tune name can carry an account or company name.
_V2_VERSION = r"(\d{1,2}(?:[.-]\d{1,2})?)"
_V2_MODEL_FAMILIES = (
    (re.compile(r"claude-(opus|sonnet|haiku|fable)-(\d{1,2})(?:-(\d{1,2}))?(?:-\d{8})?(?:-v\d+(?::\d+)?)?"),
     lambda m: ("Claude", m[1].title(), m[2] + ("." + m[3] if m[3] else ""))),
    (re.compile(r"claude-(\d)(?:[.-](\d))?-(opus|sonnet|haiku)(?:-\d{8}|-latest)?(?:-v\d+(?::\d+)?)?"),
     lambda m: ("Claude", m[3].title(), m[1] + ("." + m[2] if m[2] else ""))),
    (re.compile(r"gpt-(\d{1,2}(?:\.\d{1,2})?)(?:-(mini|nano|codex|pro))?(?:-[a-z0-9.-]+)?"),
     lambda m: ("GPT-" + m[1], (m[2] or "").title(), "")),
    (re.compile(r"(o\d{1,2})(?:-(mini|pro))?(?:-[a-z0-9.-]+)?"),
     lambda m: (m[1], m[2] or "", "")),
    (re.compile(r"gemini-" + _V2_VERSION + r"-(pro|flash(?:-lite)?)(?:-[a-z0-9.-]+)?"),
     lambda m: ("Gemini " + m[1].replace("-", "."), m[2].replace("-", " ").title(), "")),
    (re.compile(r"grok-" + _V2_VERSION + r"(?:-[a-z0-9.-]+)?"), lambda m: ("Grok", "", m[1])),
    (re.compile(r"glm-" + _V2_VERSION + r"(?:-[a-z0-9.-]+)?"), lambda m: ("GLM", "", m[1])),
    (re.compile(r"composer-" + _V2_VERSION + r"(?:-[a-z0-9.-]+)?"), lambda m: ("Cursor Composer", "", m[1])),
)
# Names that pick a model for the person (or mark a message no model wrote) say nothing about which.
_V2_NO_MODEL = {"", "default", "auto", "<synthetic>", "synthetic", "unknown"}
_V2_MODEL_GROUP_MIN = 10


def _v2_model_label(raw):
    """(key, display name) for a model name from the logs, ("other", ...) when it is not on the
    allowlist, None when the name does not say which model answered."""
    if not isinstance(raw, str):
        return None
    name = re.sub(r"\[[^\]]*\]$", "", raw.strip().lower())
    name = name.rsplit("/", 1)[-1]
    name = re.sub(r"^(?:(?:us|eu|apac|global)\.)?(?:anthropic|openai|google|xai|x-ai|z-ai)[.:]", "", name)
    if name in _V2_NO_MODEL:
        return None
    for pattern, build in _V2_MODEL_FAMILIES:
        match = pattern.fullmatch(name)
        if match:
            # Every part comes from the pattern's own words and digits, never free text.
            label = re.sub(r"(\d)-(\d)", r"\1.\2", " ".join(part for part in build(match) if part))
            return (re.sub(r"[^a-z0-9.]+", "-", label.lower()).strip("-"), label)
    return ("other", "Other model")


_V2_MODEL_KINDS = {"other": ("Other model", "other"), "mixed": ("More than one model", "mixed"),
                   "unknown": ("Model not recorded", "unknown")}


def _v2_model_of(models):
    """Which model answered one conversation: (key, name, kind). One model, or mixed, or unknown."""
    if not models:
        return ("unknown",) + _V2_MODEL_KINDS["unknown"]
    if len(models) > 1:
        return ("mixed",) + _V2_MODEL_KINDS["mixed"]
    (key, name), = models.items()
    return (key, name, "other" if key == "other" else "model")


def _v2_use_groups(rows):
    """Use cases per group. rows: (group key, group name, kind, classification) per conversation.
    Conversations with no message from the person are left out, as in _v2_uses."""
    meta = {key: (family, name, short) for family, key, name, short, _ in _V2_USE_CASES}
    order = {key: index for index, (_, key, _, _, _) in enumerate(_V2_USE_CASES)}
    groups = {}
    for key, name, kind, use in rows:
        if use is False:
            continue
        group = groups.setdefault(key, {"key": key, "name": name, "kind": kind, "total": 0, "counts": Counter()})
        group["total"] += 1
        if use:
            group["counts"][use] += 1
    out = []
    for group in groups.values():
        counts = group.pop("counts")
        classified = sum(counts.values())
        out.append(dict(group, classified=classified,
                        show=group["total"] >= _V2_MODEL_GROUP_MIN and classified * 5 >= group["total"] * 3,
                        uses=[{"key": use, "family": meta[use][0], "name": meta[use][1], "short": meta[use][2],
                               "n": n}
                              for use, n in sorted(counts.items(), key=lambda item: (-item[1], order[item[0]]))]))
    last = {"model": 0, "other": 1, "mixed": 2, "unknown": 3}
    out.sort(key=lambda group: (last.get(group["kind"], 0), -group["total"], group["key"]))
    return out


def _v2_uses_breakdown(uses, use_rows):
    """The overall use cases plus the same counts split by tool and by model. Counts only:
    no prompt text, project, path or raw model id."""
    out = _v2_uses(uses)
    out["by_tool"] = [{key: value for key, value in group.items() if key != "kind"}
                      for group in _v2_use_groups(
                          (tool, _V2_SOURCE_NAMES.get(tool, tool), "tool", use)
                          for tool, _, _, _, use in use_rows)]
    for group in out["by_tool"]:
        group["models"] = _v2_use_groups((key, name, kind, use)
                                         for tool, key, name, kind, use in use_rows if tool == group["key"])
    out["by_model"] = _v2_use_groups((key, name, kind, use) for _, key, name, kind, use in use_rows)
    recorded = Counter({"model": 0, "other": 0, "mixed": 0, "unknown": 0})
    for group in out["by_model"]:
        recorded[group["kind"]] += group["total"]
    out["models_recorded"] = dict(recorded)
    return out


_V2_HABITS = {
    "say_what_you_need": ("Say what you need", "execute", "Description"),
    "plan_first": ("Plan before big changes", "execute", "Delegation"),
    "check_last_change": ("Check after the last change", "execute", "Discernment"),
    "exact_fixes": ("Say exactly what to fix", "execute", "Description"),
    "rules": ("Turn repeat fixes into rules", "carry", "Diligence"),
    "saved_steps": ("Reuse saved steps", "carry", "Delegation"),
    "check_handoffs": ("Check work you hand off", "share", "Delegation"),
    "check_before_sharing": ("Check before you share it", "share", "Diligence"),
}
_V2_SOURCE_NAMES = dict(NICE_SOURCE, **{
    "antigravity": "Google Antigravity", "claude-desktop": "Claude desktop (Cowork)", "codex": "Codex",
})
_V2_GOAL_RE = re.compile(
    r"\b(?:explain|summarize|analy[sz]e|review|design|research|compare|draft|forecast|reply|teach|"
    r"expl[ií]ca(?:me)?|resume|analiza|dise[nñ]a|investiga|compara|redacta|responde|ense[nñ]a(?:me)?)\b", re.I)
_V2_DONE_RE = re.compile(
    r"\b(?:acceptance criteria|done (?:when|if)|success (?:means|looks like)|"
    r"(?:tests?|build|checks?) (?:must |should )?pass|expect(?:ed)? (?:output|result)|"
    r"show me (?:the )?(?:output|test results)|"
    r"se considera (?:listo|terminado) cuando|listo cuando|criterios de aceptaci[oó]n|"
    r"resultado esperado|(?:pruebas?|tests?) (?:deben )?pas(?:ar|en)|"
    r"(?:muestra|mu[eé]strame) (?:la salida|el resultado))\b", re.I)
_V2_PLAN_RE = re.compile(
    r"\b(?:plan first|plan (?:it )?before|(?:make|write|outline|share|show me) (?:a |the |your )?plan|"
    r"(?:discuss|talk through|propose) .{0,50} before (?:editing|coding|changing|implementing)|"
    r"(?:don't|do not) (?:edit|code|change|implement) yet|"
    r"planifica primero|plan antes|haz un plan|prop[oó]n un plan|primero (?:un plan|planifica)|"
    r"no (?:edites|cambies|implementes) todav[ií]a)\b", re.I)
_V2_STEPS_RE = re.compile(
    r"(?:^|\n)\s*#*\s*(?:step|paso|phase|fase)\s*1\b.*(?:^|\n)\s*#*\s*(?:step|paso|phase|fase)\s*2\b|"
    r"\b(?:start|continue|go) (?:on|with) (?:step|phase) \d+\b|\b(?:next step|step \d+) (?:of|from|in) the plan\b|"
    r"\b(?:follow|implement|execute) the plan\b|\bsigue el plan\b|\bpaso \d+ del plan\b", re.I | re.S)
_V2_NUMBERED_RE = re.compile(r"(?:^|\n)[ \t]*1[.)][ \t]+\S.*\n(?:.*\n){0,12}?[ \t]*2[.)][ \t]+\S")
_V2_PLAN_FILE_RE = re.compile(r"/\.claude/plans/|(?:^|[/\\])[^/\\]*(?:plan|spec)[^/\\]*\.md$", re.I)
_V2_PLAN_TOOLS = {
    "enterplanmode", "exitplanmode", "todowrite", "update_plan", "task_plan",
    "planning", "write_plan", "implementation_plan", "update_steps",
}
_V2_CODE_FILE_RE = re.compile(
    r"\.(?:py|[cm]?js|ts|jsx|tsx|html?|css|scss|vue|svelte|sh|go|rs|java|kt|swift|"
    r"cpp|cc|hpp|h|c|cs|rb|php|sql|ex|exs|lua|r|dart|gs|m|mm|gd|glsl|hlsl|usf|ush|toml|ya?ml)(?:$|[\s,;:)\x60])", re.I)
_V2_CHANGE_RE = re.compile(
    r"\b(?:use|set|replace|restore|keep|move|change|make|rename|remove|add|drop|switch|reduce|increase|"
    r"usa|pon|reemplaza|restaura|mant[eé]n|mueve|cambia|haz|renombra|quita|agrega|reduce|aumenta)\s+\S", re.I)
_V2_RESET_RE = re.compile(r"\b(?:start over|fresh session|new session|empieza de nuevo|sesi[oó]n nueva)\b", re.I)
_V2_REVIEW_RE = re.compile(
    r"\b(?:second review|independent review|review the diff|review my changes|code review|"
    r"segunda revisi[oó]n|revisi[oó]n independiente|revisa el diff)\b", re.I)
_V2_REVIEW_DISPOSITION_RE = re.compile(
    r"\b(?:review (?:approved|accepted|addressed|resolved)|no (?:review )?findings|"
    r"(?:addressed|resolved|fixed) (?:all |the )?(?:review findings|review comments)|"
    r"revisi[oó]n aprobada|sin hallazgos|comentarios resueltos)\b", re.I)
_V2_HABIT_CAPS = {
    "say_what_you_need": ("prompts",),
    "plan_first": ("prompts", "edits"),
    "check_last_change": ("edits", "verify"),
    "exact_fixes": ("prompts",),
    "rules": ("prompts", "edits"),
    "saved_steps": ("prompts",),
    "check_handoffs": ("delegation", "verify"),
    "check_before_sharing": ("edits", "verify"),
}

# Messages another AI wrote (session hand-backs, orchestrator relays, approval reviewers, tool
# probes) are not the person's words. Wrapped requests keep only the part after "My request:".
_V2_RELAYED_RE = re.compile(
    r"^\s*(?:Another (?:Claude|AI) session sent a message|<agent-message\b|\[T3 Code: the agent\b|"
    r"Delegated task node:|The following is the Codex agent history\b|"
    r"(?:reply|respond|answer|responde|contesta)\s+(?:only\s+|solo\s+)?(?:with|con)\s+"
    r"(?:exactly|only|the word|la palabra|solo)?\s*:?\s*\S+[.!]?\s*$)", re.I)
_V2_REQUEST_MARK_RE = re.compile(r"^#{1,3}\s*My request:[ \t]*\n?", re.I | re.M)
_V2_SMALL_TALK_RE = re.compile(
    r"\s*(?:hi|hello|hey|hola|buenas|sup|ping|test|who are you|qui[eé]n eres|done|listo|next|connect|"
    r"ok(?:ay)?|yes|yeah|yep|sure|no|thanks?|gracias|continue|go|go on|do it|dale|perfect|perfecto|"
    r"nice|great|cool|vale|s[ií])[.!?\s]*", re.I)
# After a long pause the next message usually continues the same work rather than starting a task.
_V2_CONTINUE_RE = re.compile(
    r"^\s*(?:ok(?:ay)?|yes|yeah|yep|sure|no|nope|now|also|and|then|so|but|great|perfect|nice|cool|good|"
    r"thanks?|this|that|these|those|it|its|it's|same|again|still|done|next|continue|go ahead|go|"
    r"do it|let'?s do it|lets go|let'?s go|hazlo|dale|"
    r"s[ií]|vale|listo|ahora|tambi[eé]n|y|pero|entonces|perfecto|bien|genial|gracias|esto|eso|"
    r"esta|este|igual|otra vez)\b", re.I)
# An observable done-check: success criteria someone could check, in English or Spanish.
_V2_DONE_CHECK_RE = re.compile(
    r"\b(?:acceptance criteria|definition of done|done (?:when|if|means)|success (?:means|criteria|looks like)|"
    r"(?:it'?s|it is|we'?re|you'?re) (?:done|finished) when|"
    r"(?:tests?|build|checks?|ci|lint|typecheck|suite|gates?)\s+(?:must |should |need to |all |still |stay |stays )?"
    r"(?:pass(?:es)?|be green|is green|are green|succeeds?|green)|"
    r"until (?:the )?(?:tests?|build|ci|checks?|it|everything)\s+(?:pass(?:es)?|is green|are green|works?|"
    r"succeeds?|compiles?|runs?)|"
    r"make sure\b.{0,80}?\b(?:works?|pass(?:es)?|runs?|loads?|opens?|shows?|returns?|compiles?|builds?|"
    r"renders?|matches?|safe|secure|correct|valid|green)\b|"
    r"(?:it|this|that|the [\w-]+(?: [\w-]+)?) (?:should|must|needs? to) (?:show|display|return|print|output|"
    r"render|open|load|pass|match|look like|work (?:with|on|in|when|offline)|"
    r"be (?:visible|green|under|below|at least|less than|more than|readable))|"
    r"expect(?:ed)? (?:output|result|behaviou?r|value)|expect\s*[\"“:]|"
    r"(?:verify|confirm)(?:\s*:|\s+(?:that|whether|it works|it still|everything|each|all|both|"
    r"the (?:fix|change|result|output|page|app|site|build|tests?|gates?|checks?|two|relay|install)\w*\b|"
    r"[\w.-]+ (?:still )?(?:works|passes|loads|runs|answers)))|"
    r"(?:check|prove|test) (?:that (?:it|the|everything|all|each|this|we|you|nothing|no)\b|it works|"
    r"the (?:fix|change|result|output|page|app|site)\b)|"
    r"(?:verify|confirm|check) (?:[\w-]+ ){1,4}that\b|confirm (?:you|you'?re|you are)\b|"
    r"(?:verify|confirm|prove|check|ensure|test)\b[^.\n]{0,60}?\b(?:still works|works|still holds|holds|"
    r"passes|still passes|loads|answers|is green|are green|succeeds|compiles)\b|"
    r"smoke (?:check|test)|regression (?:gate|check)|"
    r"(?:with|add|write|include|create) (?:a |the |new )?(?:regression |unit |end-to-end |e2e |integration )?"
    r"tests?\b(?! (?:file|folder)s?\b)|"
    r"test it (?:on|with|against|in|by)\b|"
    r"run (?:the |all )?(?:tests?|suite|build|lint|checks?)\b|"
    r"show me (?:the )?(?:output|test results|screenshot|diff)|take a screenshot|"
    r"se considera (?:listo|terminado)|(?:est[aá] )?(?:listo|terminado) cuando|criterios? de aceptaci[oó]n|"
    r"resultado esperado|(?:las |los )?(?:pruebas?|tests?|build)\s+(?:deben |tienen que |necesitan )?pas(?:ar|en)|"
    r"hasta que (?:pasen|funcione|compile|el build|las pruebas|los tests)|"
    r"aseg[uú]rate (?:de )?que\b.{0,80}?\b(?:funcione|pase|pasen|compile|cargue|abra|muestre|se vea|"
    r"sea (?:seguro|correcto|v[aá]lido))|"
    r"(?:debe|deber[ií]a|tiene que) (?:mostrar|devolver|imprimir|funcionar|abrir|cargar|pasar|decir)|"
    r"(?:verifica|comprueba|confirma|valida) (?:que|el resultado|los cambios|todo)\b|"
    r"prueba (?:que|el resultado)\b|pru[eé]balo|"
    r"(?:con|agrega|a[nñ]ade|escribe|crea) (?:una |unas |las |los )?(?:pruebas?|tests?)\b|"
    r"(?:corre|ejecuta) (?:los |las )?(?:tests?|pruebas)|"
    r"mu[eé]strame (?:la salida|el resultado|una captura))", re.I | re.S)
# Linked context counts as context for a brief: a file, a path, a link or a pasted block.
_V2_BRIEF_CONTEXT_RE = re.compile(r"https?://|<pasted_content\b|(?:^|\s)@[\w./~\"-]+|<image\b", re.I)
# Negative feedback on what the AI just did, in English or Spanish, or a pasted error.
_V2_CORRECTION_RE = re.compile(
    r"^\s*(?:no|nope|nah|nop)\b(?!\s+(?:problem|worries|rush|hay problema|te preocupes)\b)|"
    r"\b(?:that'?s|thats|this is|it'?s|its) (?:not (?:right|correct|what i|it\b|how|the one)|wrong|incorrect|broken)|"
    r"(?:^|[.!?]\s+)(?:wrong|incorrect)\b|\b(?:is|was|are|it'?s|that'?s|still|got (?:it|that)) (?:wrong|incorrect)\b|"
    r"\bwrong (?:file|one|place|page|colou?r|name|version|button|answer|link|order|size|path|repo|branch|folder)\b|"
    r"\b(?:not what i (?:asked|wanted|meant|said)|not quite|not like that)\b|"
    r"\byou (?:broke|removed|deleted|changed|forgot|missed|ignored|didn'?t|did not)\b|"
    r"\b(?:still|keeps?)\s+(?:broken|failing|fails|wrong|not|doesn'?t|isn'?t|the same|showing|shows|"
    r"happening|on the|crash\w*|stuck)\b|"
    r"\b(?:doesn'?t|does not|didn'?t|did not|isn'?t|is not|its not|it'?s not|still not|not)\s+"
    r"(?:work(?:ing|s)?|load(?:ing)?|open(?:ing)?|showing|changing|fixed|connect(?:ing)?|render(?:ing)?|"
    r"appear(?:ing)?|playing|running|starting|compil\w*|updat(?:ed|ing))\b|"
    r"\b(?:doesn'?t|does not|didn'?t|did not)\s+(?:change|show|fix|open|load|play|run|start|render\w*)\b|"
    r"\b(?:it'?s|its|is|see it|got|still|gets?) stuck\b|\bwhy are (?:we|you) (?:talking|doing|using|still)\b|"
    r"^\s*(?:but |no,? )?i (?:don'?t|do not) want\b|"
    r"^\s*(?:but |no,? )?(?:it|this|that) should (?:be|say|show|have|stay)\b|"
    r"\bnothing (?:happens|happened|changed|is happening|is showing|shows)\b|"
    r"\b(?:i )?(?:don'?t|do not|can'?t|cannot) see (?:it|the|any|anything)\b|"
    r"\bsame (?:error|issue|problem|result|thing)\b|"
    r"\b(?:revert|undo|roll ?back|put (?:it )?back|try again|start over|redo)\b|"
    r"\bgo back to (?:(?:the|how|what|your) )*(?:previous|last|old|original|before|it was|you had|version)|"
    r"\b(?:make|do|run|try|generate|search|redo|write) (?:it|this|that|them|the [\w-]+(?: [\w-]+)?) again\b|"
    r"\bnew search\b|\b(?:put|save|add|store) (?:it |this |that )?in(?:to)? (?:the |your )?memory\b|"
    r"\btoo (?:long|short|much|many|slow|fast|big|small|complex|complicated|wordy|dark|bright|loud|"
    r"generic|busy|technical)\b|"
    r"\bi (?:said|told you|asked (?:you|for)|meant|wanted (?:it|more|less|a|an|the|you|something))\b|"
    r"\bwhy did you\b|"
    r"\b(?:can'?t|cannot|won'?t|wont|isn'?t letting|is not letting|not letting me)\s+(?:me\s+)?(?:be\s+)?"
    r"(?:\w+ed|move|click|open|see|find|load|log ?in|connect|access|save|submit|play|hear|type|scroll|select)\b|"
    r"\b(?:it|this|that) (?:sounds|looks|feels|reads) (?:very |too |so |a bit |kind of |really )?"
    r"(?:ai|robotic|generic|off|weird|wrong|bad|cold|fake|cheap|boring|messy|cluttered|broken)\b|"
    r"(?:^|\n)\s*(?:Traceback \(most recent call last\)|Uncaught |\w*Error:|\w*Exception:|"
    r"npm ERR!|FAILED\b|zsh: command not found)|"
    r"^\s*no\s+(?:es|era|est[aá]|funciona|sirve|as[ií]|eso|digas|hagas|pongas|uses|cambies)\b|"
    r"\b(?:est[aá] mal|incorrecto|equivocad[oa]|eso no es|no es (?:lo que|as[ií]|eso))\b|"
    r"\bno (?:funciona|sirve|abre|carga|cambia|cambi[oó]|aparece|se ve|pasa nada|anda|conecta|muestra)\b|"
    r"\b(?:sigue|siguen)\s+(?:igual|fallando|sin|mal|roto|apareciendo|saliendo)\b|"
    r"\b(?:rompiste|se rompi[oó]|borraste|quitaste|olvidaste|no hiciste|te dije|te ped[ií])\b|"
    r"\b(?:revierte|deshaz|vuelve (?:a|al) (?:como estaba|estado|anterior|la versi[oó]n)|"
    r"intenta (?:de nuevo|otra vez)|int[eé]ntalo de nuevo|en vez de|en lugar de)\b|"
    r"\bdemasiado (?:largo|corto|lento|r[aá]pido|grande|peque[nñ]o|complejo|complicado|t[eé]cnico)\b|"
    r"\bno (?:me )?gusta\b|\bno veo\b", re.I | re.M)
_V2_FIX_NOUNS = (
    r"button|heading|header|footer|title|subtitle|field|colou?r|font|text|copy|function|method|class|line|"
    r"section|page|screen|chart|graph|table|label|link|image|photo|logo|menu|card|tab|modal|form|column|row|"
    r"paragraph|sentence|word|file|test|endpoint|query|slide|video|clip|audio|step|icon|background|layout|"
    r"margin|padding|width|height|size|spacing|email|script|command|name|date|number|price|camera|light|"
    r"app|site|website|repo|cv|resume|document|doc|pdf|folder|browser|tab|story|scene|version|"
    r"character|face|hair|eyes?|model|lyrics|voice|intro|ending|headline|list|bullet|banner|sidebar|nav\w*|"
    r"bot[oó]n|t[ií]tulo|encabezado|campo|fuente|texto|funci[oó]n|l[ií]nea|secci[oó]n|p[aá]gina|pantalla|"
    r"gr[aá]fic[oa]|tabla|enlace|imagen|foto|men[uú]|tarjeta|pesta[nñ]a|formulario|columna|fila|p[aá]rrafo|"
    r"frase|palabra|archivo|prueba|diapositiva|parte|paso|[ií]cono|fondo|correo|nombre|fecha|n[uú]mero|"
    r"documento|carpeta|navegador|sitio|computador|computadora|versi[oó]n|historia|escena|"
    r"precio|letra|voz|cara|pelo|ojos")
_V2_FIX_TARGET_RE = re.compile(
    r"[\"“'‘][^\"”'’\n]{2,80}[\"”'’]|"
    r"\b(?:the|this|that|these|those|its|my|your|el|la|los|las|este|esta|ese|esa|del|al|en|mi|tu|su)\s+"
    r"(?:[\w-]+\s+){0,2}(?:" + _V2_FIX_NOUNS + r")s?\b|"
    r"\b(?:line|step|item|slide|row|paso|l[ií]nea|diapositiva|fila)\s+#?\d+|#\d+\b", re.I)
_V2_FIX_CHANGE_RE = re.compile(
    r"\b(?:use|set|replace|restore|keep|move|change|make|rename|remove|delete|add|drop|switch|reduce|"
    r"increase|put|show|hide|align|center|shorten|simplify|split|merge|revert|undo|write|say|swap|"
    r"lower|raise|slow|speed up|limit|leave|only|convert|search|look (?:in|for|at)|start with|focus on)\s+\S|"
    r"\b(?:should|must|needs? to) (?:be|say|show|read|use|look|stay|have|go|open|match|start|end)\b|"
    r"\b(?:i want|i need|i'?d like) (?:it|them|the|this|that|to)\b|\binstead\b|\bgo back to\b|"
    r"\b(?:usa|pon|reemplaza|restaura|mant[eé]n|mueve|cambia|haz|hazlo|renombra|quita|elimina|borra|agrega|"
    r"a[nñ]ade|reduce|aumenta|muestra|oculta|centra|alinea|acorta|simplifica|divide|vuelve|escribe|deja|"
    r"convierte|busca|empieza con|enf[oó]cate en)\s+\S|"
    r"\b(?:debe(?:r[ií]a)? (?:ser|decir|mostrar|estar|tener)|quiero que|que sea|en vez de|en lugar de|sino)\b",
    re.I)


def _v2_human_text(text):
    """The person's own words in a typed message, or "" when another AI wrote it."""
    if not isinstance(text, str) or _V2_RELAYED_RE.match(text):
        return ""
    marks = list(_V2_REQUEST_MARK_RE.finditer(text))
    if marks:
        text = text[marks[-1].end():]
    elif text.lstrip().startswith("<wake"):
        text = re.sub(r"<[^>]*>", " ", text)
    return text.strip()


def _v2_task_start(ep):
    """True when the episode opens with a brief for new work (P1 counts only these)."""
    text = _v2_human_text(ep["start"])
    if (not text or _V2_FOLLOWUP_RE.fullmatch(text) or _V2_SMALL_TALK_RE.fullmatch(text)
            or _V2_SLASH_RE.match(text)):
        return False
    if len(_v2_words(text)) < 3 and not ep["parts"][0]:
        return False
    if ep.get("opens", True):
        return True
    # A pause split the session here. Count it only when it reads as a new request,
    # not as a reply or a question about the work so far.
    return bool(ep["parts"][0] and not _V2_CONTINUE_RE.match(text) and not text.rstrip().endswith("?"))


_V2_FIX_RESET_RE = re.compile(
    r"\b(?:start over|start (?:a )?(?:fresh|new) (?:session|chat|conversation)|let'?s start fresh|"
    r"empieza de nuevo|empecemos de nuevo|(?:abre|inicia) una sesi[oó]n nueva)\b", re.I)
_V2_FIX_PUSHBACK_RE = re.compile(
    r"\s*(?:(?:please|pls|and|but|ok|okay)[,\s]+)?(?:(?:never|don'?t|do not|stop|quit) (?:use|using|add|adding|do|"
    r"doing|put|putting|write|writing|say|saying|change|changing|touch|touching|remove|removing)\b|"
    r"(?:nunca|no|deja de) (?:uses|usar|pongas|poner|escribas|escribir|digas|decir|cambies|cambiar|toques|"
    r"tocar|quites|quitar|agregues|agregar)\b)", re.I)
# An instruction at the start of a sentence or after "please", "let's" or "can you".
_V2_FIX_DIRECTIVE_RE = re.compile(
    r"(?:^|[.!?,;:\n]\s*|\b(?:please|pls|plz|porfa|por favor|let'?s|lets|can you|could you|just|and|then|now|"
    r"instead)\s+)"
    r"(?:use|set|replace|restore|keep|move|change|make|rename|remove|delete|add|drop|switch|reduce|increase|put|"
    r"show|hide|align|center|shorten|simplify|split|merge|revert|undo|write|swap|lower|raise|slow|limit|leave|"
    r"convert|search|start with|focus on|"
    r"usa|pon|reemplaza|restaura|mant[eé]n|mueve|cambia|haz|hazlo|renombra|quita|elimina|borra|agrega|a[nñ]ade|"
    r"reduce|aumenta|muestra|oculta|centra|alinea|acorta|simplifica|divide|vuelve|escribe|deja|convierte|busca)\b",
    re.I)
# "Never use X" or "don't touch Y" names both the target and the change.
_V2_FIX_NEGATIVE_RE = re.compile(
    r"\b(?:never|don'?t|do not|stop|nunca|no) (?:use|using|add|adding|put|putting|write|writing|say|saying|"
    r"change|changing|touch|touching|remove|removing|uses|usar|pongas|escribas|digas|cambies|toques|quites|"
    r"agregues)\s+[^\s.,!?]", re.I)
_V2_FIX_CONTRAST_RE = re.compile(
    r"\b(?:sino|instead of|rather than|en vez de|en lugar de|not .{1,40}?\bbut|meant .{1,40}?\bnot)\b", re.I)


def _v2_own_words(text):
    """The part of a message the person wrote: pasted blocks and long quoted material removed."""
    text = re.sub(r"<pasted_content\b.*?(?:</pasted_content[^>]*>|$)", " ", text, flags=re.S)
    lead = re.match(r"([^\n:]{0,160}):\s*\S", text)
    if lead and len(text) > lead.end() + 200:
        return lead.group(1)
    return text[:600]


def _v2_correction(text, earlier):
    """Return None when ``text`` is not a correction, else whether it is an exact one.

    Exact means it names the target and the change wanted, or it is a deliberate reset
    after two corrections that did not land.
    """
    own = _v2_own_words(_v2_human_text(text))
    if not own.strip():
        return None
    reset = bool(_V2_FIX_RESET_RE.search(own))
    # A short "never/don't/stop doing X" right after the AI acted pushes back on what it did.
    pushback = len(_v2_words(own)) <= 40 and _V2_FIX_PUSHBACK_RE.match(own)
    if not (reset or pushback or _V2_CORRECTION_RE.search(own[:300])):
        return None
    if reset and len(earlier) >= 2:
        return True
    if _V2_FIX_CONTRAST_RE.search(own) or _V2_FIX_NEGATIVE_RE.search(own):
        return True
    # A specific instruction names its target and the change, or gives the change as a full instruction.
    if _V2_FIX_CHANGE_RE.search(own) and (ARTIFACT_RE.search(own) or _V2_FIX_TARGET_RE.search(own)):
        return True
    return bool(_V2_FIX_DIRECTIVE_RE.search(own) and len(_v2_words(own)) >= 6)


def _v2_fixes(ep):
    """Corrections in an episode, including one that reopens the work after a pause."""
    fixes = list(ep["corrections"])
    if not ep.get("opens", True):
        value = _v2_correction(ep["start"], [])
        if value is not None:
            fixes.insert(0, (ep["start"], value, ep["ts"]))
    return fixes


def _v2_brief_parts(text):
    return (
        bool(_is_action_prompt(text) or _V2_GOAL_RE.search(text)),
        bool(_has_constraint(text) or _has_intent(text) or ARTIFACT_RE.search(text)
             or _V2_BRIEF_CONTEXT_RE.search(text)),
        bool(_V2_DONE_CHECK_RE.search(text)),
    )


def _v2_edit_targets(action):
    """Files a tool call changes, or None when it changes nothing in the project.
    "?" stands for a change whose file the log does not name."""
    if action.get("rejected"):
        return None
    name = action["name"]
    if name in EDIT_TOOLS:
        path = action.get("file") or "?"
        # Scratch files and the AI's own plan or memory notes are not project changes.
        return None if _v2_scratch_path(path) else (path,)
    if name == "bash":
        shell = _v2_shell(action.get("cmd"))
        return shell["targets"] if shell["edit"] else None
    return None


def _v2_edit(action):
    return _v2_edit_targets(action) is not None


def _v2_material(action):
    """A change a check could cover: anything but notes, logs and other prose files."""
    targets = _v2_edit_targets(action)
    return bool(targets) and not all(_V2_PROSE_FILE_RE.search(path) for path in targets)


def _v2_available(capabilities):
    return {key for key, required in _V2_HABIT_CAPS.items()
            if all(capabilities.get(cap, True) for cap in required)}


def _v2_checked(attempts, results, closed):
    """A check must start on the final version and return before completion."""
    completed = any(result["completed"] and
                    (result["status"] in ("pass", "fail") or "browser" in action["checks"])
                    for action, result in results)
    if completed:
        return True
    if attempts or results or not closed:
        return None
    return False


def _v2_passed(attempts, results, closed):
    # A later result can supersede a failure of the same command.
    known = {(kind, action.get("cmd")): result["status"] for action, result in results
             for kind in action["checks"]}
    if any(status == "fail" for status in known.values()):
        return False
    if known and all(status == "pass" for status in known.values()) and not attempts:
        return True
    if attempts or known or not closed:
        return None
    return False


_V2_READ_ONLY_AGENTS = {"explore", "plan", "claude-code-guide", "web-fetch", "statusline-setup",
                        "researcher", "research"}
_V2_READ_ONLY_TASK_RE = re.compile(
    r"\bread[- ]only\b|\b(?:do not|don't|never) (?:modify|edit|change|write|touch)\b|"
    r"\bno (?:file )?(?:edits|changes)\b|\bresearch (?:task|question)\b|\buse web ?search\b|\b(?:research|investigate|find out|look up|search the web)\b.{0,80}"
    r"\b(?:report|summari[sz]e|return)\b|\bsolo lectura\b|\bno (?:edites|modifiques)\b", re.I | re.S)
# Custom helper roles whose names say they look, judge or take notes rather than build.
_V2_READ_ONLY_ROLE_RE = re.compile(
    r"review|critic|audit|checker|judge|scout|research|explor|scribe|note-?taker|historian")
# Helpers asked to review, judge or compare something, or only to write up notes,
# hand back an opinion or a record, not work to build on.
_V2_REVIEW_TASK_RE = re.compile(
    r"\b(?:review|audit|assess|judge|compare|critique|evaluate|rate|analy[sz]|examine|inspect|cold read|blind (?:check|test|compar)|"
    r"second opinion|revisa|eval[uú]a|compara)\w*\b|\byour (?:standard )?(?:reply|verdict)\b|"
    r"\b(?:write|append|update)\b.{0,60}\b(?:journal|records?|changelog|notes)\b", re.I | re.S)


_V2_REVIEW_HANDOFF_RE = re.compile(r"\b(?:review|audit|critique|second opinion|revisa|revisi[oó]n)\w*", re.I)


def _v2_review_handoff(action):
    """A helper asked for a second look at the work (a reviewer or an audit)."""
    role = (action.get("agent_type") or "").lower()
    task = action.get("task") if isinstance(action.get("task"), str) else ""
    return bool(re.search(r"review|audit", role) or _V2_REVIEW_HANDOFF_RE.search(task[:300]))


def _v2_read_only_handoff(action):
    """A helper that only reads, researches or reviews hands back findings, not work."""
    agent_type = (action.get("agent_type") or "").lower()
    if agent_type in _V2_READ_ONLY_AGENTS or _V2_READ_ONLY_ROLE_RE.search(agent_type):
        return True
    task = action.get("task")
    if not isinstance(task, str):
        return False
    return bool(_V2_READ_ONLY_TASK_RE.search(task[:1500]) or _V2_REVIEW_TASK_RE.search(task[:300]))


def _v2_release_reviewed(checked, big, review, resolved):
    """A big change also needs a second review whose findings were handled."""
    if checked and big:
        return bool(review and resolved)
    return checked


def _v2_release_checked(attempts, results, changed):
    """Was the version being pushed or published checked first?"""
    done = [(action, result) for action, result in results if result["completed"]]
    # The latest run of each kind of check counts: a full test run that passed after a
    # narrower one failed means the shared version passed.
    latest = {kind: result["status"] for action, result in done for kind in action["checks"]}
    if "fail" in latest.values():
        return False
    if "pass" in latest.values() or "browser" in latest:
        return True
    if attempts or done:
        return None
    # Nothing ran here. Work made in this task was shared unchecked; work made earlier
    # may have been checked before this task began.
    return False if changed else None


_V2_AGENT_PROMPT_RE = re.compile(
    r"\s*(?:<task-notification>|<agent-message\b|Another (?:Claude|AI|agent) session sent a message\b|"
    r"Delegated task node:)", re.I)


_V2_CHECK_CUE = re.compile(
    r"\b(?:run (?:the |all |your )?(?:tests?|checks?|lint|suite|build|pytest)|test (?:it|this|everything)|"
    r"verify (?:it|this|that|the|everything)|corre (?:los )?tests?|ejecuta (?:las )?pruebas?|pru[eé]balo)\b", re.I)


def _v2_check_cue(text):
    # A finish condition like "done when tests pass" does not ask someone to run a check.
    for clause in re.split(r"[.!?;\n]", _v2_human_text(text)):
        if _V2_CHECK_CUE.search(clause) and not re.search(
                r"\b(?:no|never|skip|avoid|don['’]?t|do not|did (?:you|we)|already)\b", clause, re.I):
            return True
    return False


def _v2_episode(events, sid, project, source, available):
    prompts = [event["text"] for event in events if event["kind"] == "prompt"]
    start = prompts[0] if prompts else ""
    actions = [event for event in events if event["kind"] == "tool_use"]
    edits = [action for action in actions if _v2_edit(action)]
    material = [action for action in edits if _v2_material(action)]
    use = _v2_classify_use(prompts, actions)
    code = (any(path == "?" or _V2_CODE_FILE_RE.search(path)
                for action in material for path in _v2_edit_targets(action))
            or any("tests" in action["checks"] for action in actions)
            or use in ("feature_building", "bug_fixing", "code_review")
            or bool(_V2_CODE_FILE_RE.search(start)))
    first_edit = material[0] if material else None
    # Big = 3+ project files or 6+ changes, not counting notes, logs or scratch files.
    changed_files = {path for action in material for path in _v2_edit_targets(action)
                     if path not in ("?", "") and not _V2_PROSE_FILE_RE.search(path)}
    big = bool(first_edit and (len(changed_files) >= 3 or len(material) >= 6))
    discussed = replied = False
    tail = next(event for event in reversed(events) if event["kind"] not in ("episode_boundary", "context_reset"))
    closed = tail["kind"] == "complete"
    parts = _v2_brief_parts(_v2_human_text(start))
    saw_work = first_seen = after_action = planned = plan_requested = False
    review = review_resolved = False
    corrections = []
    attempts = {}
    results = []
    release_checks = []
    handoff_calls = {}
    handoffs = handoffs_read_only = 0
    handoff_joined = handoff_check = None
    requested = bool(_VERIFY_PROMPT_RE.search(start) or _V2_DONE_RE.search(start))
    check_cue = False
    prompted_checks = set()
    opening_complete = all(parts)
    run_steps = 0
    run_changed = False
    runs = []
    unattended = events[0]["kind"] == "automation"
    run_revision = set()
    run_checks = []
    rule_changes = []
    procedures = set()
    observed_classes = []
    rule_reads = set()
    last_ts = None

    material_seen = []
    for position, event in enumerate(events):
        kind = event["kind"]
        last_ts = event.get("ts") or last_ts
        if kind == "procedure" or (kind == "prompt" and not _V2_AGENT_PROMPT_RE.match(event["text"])):
            # A typed message or a slash command ends the solo run. A message from another
            # agent does not: nobody stepped in.
            if run_steps:
                runs.append((run_steps, unattended, _v2_checked(run_revision, run_checks, True), run_changed))
                run_steps = 0
                run_changed = False
                run_revision.clear()
                run_checks.clear()
            # The prompt that a schedule or script starts with is not a person stepping in.
            unattended = unattended and position == 1
        if kind == "prompt":
            text = event["text"]
            if not first_seen:
                first_seen = True
            elif after_action and _v2_correction(text, corrections) is not None:
                corrections.append((text, _v2_correction(text, corrections), event.get("ts")))
            if not saw_work:
                if plan_requested and after_action and _V2_FOLLOWUP_RE.fullmatch(text):
                    planned = True
                plan_requested |= bool(_V2_PLAN_RE.search(text))
                # A brief that lays out the steps, or points at a plan made earlier, is a plan.
                planned |= bool(_V2_STEPS_RE.search(text) or _V2_NUMBERED_RE.search(text))
                # Discuss first: the AI answered without changing anything, then the person replied.
                planned |= replied and discussed
            replied = False
            discussed = True
            after_action = False
            requested |= bool(_VERIFY_PROMPT_RE.search(text) or _V2_DONE_RE.search(text))
            check_cue |= _v2_check_cue(text)
            review |= bool(_V2_REVIEW_RE.search(text))
            review_resolved |= bool(_V2_REVIEW_DISPOSITION_RE.search(text))
        elif kind == "context_reset" and len(corrections) >= 2:
            corrections.append(("", True, event.get("ts")))
        elif kind == "procedure":
            procedures.add(event["name"])
        elif kind == "complete":
            after_action = True
            replied = True
        elif kind == "tool_use":
            name = event["name"]
            locator = id(event)
            if not event.get("same_call"):
                run_steps += 1
            if event.get("rejected") and not event["checks"]:
                continue
            if event is first_edit:
                saw_work = True
            if event in material:
                material_seen.append(event)
            if not saw_work and (name in _V2_PLAN_TOOLS or (
                    name in EDIT_TOOLS and _V2_PLAN_FILE_RE.search(event.get("file") or ""))):
                planned = True     # a plan tool, or a plan file written before the work
            if _v2_edit(event) or event.get("release"):
                discussed = False  # this turn did work; it was not a discussion
            late = event.get("release") and event.get("late_edit")
            if late:
                # git push && rm STOP: the push went out before the command changed anything.
                changed = any(action is not event for action in material_seen)
                release_checks.append((_v2_release_reviewed(
                    _v2_release_checked(attempts, results, changed), big, review, review_resolved), event))
            if _v2_edit(event):
                if _v2_material(event):
                    # Notes and logs written after a check do not undo the check.
                    attempts.clear()
                    results.clear()
                    run_revision.clear()
                    run_checks.clear()
                    run_changed = True
                if _V2_RULE_FILE_RE.search(event.get("file") or ""):
                    rule_changes.append((event.get("ts"), event.get("rule_text") or "", event))
                observed_classes.append("edit")
            if event["checks"]:
                # A check in the same command as an edit runs after it (edit && make test).
                if check_cue:
                    prompted_checks.add(locator)
                attempts[locator] = event
                run_revision.add(locator)
                observed_classes.append("check")
            if event.get("release"):
                if not late:
                    release_checks.append((_v2_release_reviewed(
                        _v2_release_checked(attempts, results, bool(material_seen)), big, review,
                        review_resolved), event))
                observed_classes.append("share")
            if name in _V2_HANDOFF_TOOLS:
                if _v2_read_only_handoff(event):
                    # Research and review helpers return findings, not work to check.
                    handoffs_read_only += 1
                else:
                    handoffs += 1
                    handoff_calls[locator] = None
                    handoff_check = None
            if name in READ_TOOLS or name in ("web_search", "web_fetch"):
                observed_classes.append("read")
                if name == "read" and _V2_RULE_FILE_RE.search(event.get("file") or ""):
                    rule_reads.add(os.path.basename(event["file"]).lower())
            procedure = _v2_procedure_name(event)
            if procedure:
                procedures.add(procedure)
            after_action = True
        elif kind == "outcome":
            call = event["call"]
            locator = id(call)
            if event.get("brief") and not saw_work:
                parts = tuple(a or b for a, b in zip(parts, event["brief"]))
                planned = True
            if locator in attempts:
                del attempts[locator]
                results.append((call, event))
                if handoff_joined and _v2_checked({}, [(call, event)], True):
                    # The latest check after the work came back decides: a failure must be fixed.
                    handoff_check = event["status"] == "pass" or "browser" in call["checks"]
                if review and event["status"] == "pass":
                    review_resolved = True   # the findings were dealt with and checked again
            if locator in run_revision:
                run_revision.remove(locator)
                run_checks.append((call, event))
            if (event.get("joined") and call["name"] in _V2_HANDOFF_TOOLS
                    and _v2_review_handoff(call)):
                review = True
            if locator in handoff_calls:
                if event.get("joined"):
                    del handoff_calls[locator]
                    if not handoff_calls:
                        # The work is back. A check has to come after this point.
                        handoff_joined = True
                        handoff_check = False
                elif event.get("child"):
                    handoff_calls[locator] = event["child"]
            elif call["name"] in _V2_WAIT_TOOLS and event.get("joined"):
                waiting = call.get("waiting")
                waiting = [waiting] if isinstance(waiting, str) else waiting
                if isinstance(waiting, list) and len(waiting) == 1:
                    for handoff, child in list(handoff_calls.items()):
                        if child and child == waiting[0]:
                            del handoff_calls[handoff]
                    if not handoff_calls:
                        handoff_joined = True
                        handoff_check = False

    if run_steps:
        runs.append((run_steps, unattended, _v2_checked(run_revision, run_checks, closed), run_changed))
    final_check = None
    if results:
        ran = {kind for call, _ in results for kind in call["checks"]}
        passed = _v2_passed(attempts, results, closed)
        final_check = ({True: "passed", False: "failed"}.get(passed, "unknown"),
                       next((kind for kind in ("tests", "build", "browser") if kind in ran), "run"))
    handoff_seen = bool(handoffs)
    if handoff_calls or not handoff_joined:
        handoff_checked = None      # the work never came back inside this task
    elif handoff_check is False and not closed:
        handoff_checked = None
    else:
        handoff_checked = handoff_check
    released = [status for status, action in release_checks if not action.get("rejected")]
    tp = [event.get("ts") for event in events if event["kind"] in ("prompt", "procedure") and event.get("ts")]
    return {
        "sid": sid, "project": project, "source": source, "available": available, "use": use, "start": start,
        "ts": tp[0] if tp else last_ts, "code": code, "parts": parts,
        "plan_first": planned if big else None, "big": big,
        "check_last_change": _v2_checked(attempts, results, closed), "edited": bool(edits),
        "requested": requested, "attempted": bool(results or attempts),
        "opening_complete": opening_complete,
        "prompted_check": any(id(call) in prompted_checks and _v2_checked({}, [(call, result)], True)
                              for call, result in results),
        "final_check": final_check, "corrections": corrections,
        "handoff_seen": handoff_seen, "check_handoffs": handoff_checked,
        "handoffs": handoffs, "handoffs_read_only": handoffs_read_only, "material": bool(material),
        "released": bool(released), "check_before_sharing": (
            False if False in released else None if None in released else True),
        "runs": runs, "rule_changes": rule_changes, "procedures": procedures,
        "observed_classes": tuple(dict.fromkeys(observed_classes)),
        "closed": closed, "rule_reads": rule_reads,
        "prompts": prompts, "fresh": events[0]["kind"] == "context_reset",
    }


_V2_PLAIN_RE = re.compile(r"\b(?:plain english|simple english|simple words|lenguaje (?:claro|sencillo)|ingl[eé]s sencillo)\b", re.I)
_V2_DASH_RE = re.compile(r"\b(?:em[\s-]+dashes?|rayas? largas?|guiones? largos?)\b", re.I)
_V2_SHORT_RE = re.compile(
    r"\b(?:concise|concisse|be brief|keep it (?:short|brief)|in short|short(?:er)? (?:answers?|replies|summary|"
    r"version)|respuestas? cortas?|conciso|concisa|breve|en corto)\b", re.I)
# Standing preferences about every answer, checked in any typed message.
_V2_STYLE_KEYS = {"plain_language": _V2_PLAIN_RE, "long_dashes": _V2_DASH_RE, "short_answers": _V2_SHORT_RE}
# What a written rule must say to cover each one ("prints a short summary" is not about answers).
_V2_STYLE_RULE_RE = {
    "plain_language": re.compile(_V2_PLAIN_RE.pattern + r"|\bplain (?:words|language)\b", re.I),
    "long_dashes": _V2_DASH_RE,
    "short_answers": re.compile(
        r"\b(?:concise|be brief|keep (?:it|answers?|replies|responses) (?:short|brief)|"
        r"short (?:answers?|replies|responses|sentences)|respuestas? cortas?)\b", re.I),
}
_V2_AVOID_RE = re.compile(r"\b(?:don't|do not|never|no|without|avoid|sin|nunca|evita)\b", re.I)
_V2_PERMANENT_RE = re.compile(
    r"\b(?:always|never|every (?:time|project|answer)|from now on|as (?:a|the) default|"
    r"my default|i prefer|i (?:do not|don't) want|siempre|nunca|de ahora en adelante|por defecto|prefiero)\b", re.I)
_V2_PROJECT_NOTE_RE = re.compile(
    r"\b(?:for this project|in this (?:project|repo)|en este (?:proyecto|repo)|para este proyecto)\b", re.I)
_V2_MECHANICAL_RE = re.compile(
    r"\b(?:trailing (?:space|spaces|whitespace)|indentation|tabs instead of spaces|"
    r"semicolons|alphabetical order|unused imports|puntuaci[oó]n|sangr[ií]a)\b", re.I)
_V2_TASTE_RE = re.compile(r"\b(?:tone|concise|shorter|friendlier|jargon|style|tono|conciso|estilo)\b", re.I)
_V2_HANDOFF_BRIEF_RE = re.compile(
    r"\b(?:handoff|hand[- ]?off|fresh (?:ai )?session|new (?:ai )?session|traspaso|sesi[oó]n nueva)\b", re.I)
_V2_ORDERED_RE = re.compile(
    r"(?:\b(?:first|primero)\b.{1,500}\b(?:then|next|luego|despu[eé]s)\b|"
    r"(?:^|\n)\s*1[.)]\s+.+\n\s*2[.)]\s+)", re.I | re.S)
_V2_SLASH_RE = re.compile(r"^/([a-z][\w-]*)(?=\s|$)", re.I)
_V2_STOP_WORDS = set(
    "a an and are at be do for in is it just me my of on or please should so that the this to "
    "was would you your de el en la las los me mi para por que se un una y puedes por favor".split()
)


def _v2_words(text):
    return [word for word in re.findall(r"[^\W\d_][\w-]*", text.lower()) if word not in _V2_STOP_WORDS]


def _v2_preference(text, correction=False):
    words = _v2_words(text)
    if len(words) < 3 or len(words) > 400:
        return None
    avoid = bool(_V2_AVOID_RE.search(text))
    if _V2_PLAIN_RE.search(text):
        return "plain_language", not bool(re.search(
            r"\b(?:avoid|never use|don't use|no uses?)\s+(?:plain|simple|lenguaje claro)", text, re.I))
    if _V2_DASH_RE.search(text):
        return "long_dashes", avoid
    if _V2_SHORT_RE.search(text):
        return "short_answers", True
    if len(words) > 65:
        return None
    if not correction and not _V2_PERMANENT_RE.search(text):
        return None
    core = tuple(word for word in words if word not in {
        "no", "not", "avoid", "don't", "never", "always", "actually", "use", "nunca", "siempre", "usa",
        "evita", "don't", "do", "again", "instead", "nuevamente",
    })
    if len(core) < 3 or len(core) > 18:
        return None
    return " ".join(core), not avoid


def _v2_procedure_name(action):
    explicit = action.get("procedure")
    if isinstance(explicit, str) and explicit:
        return explicit.lstrip("/").lower()
    name = action["name"]
    if name in ("skill", "workflow", "run_workflow", "invoke_skill"):
        # An unidentified invocation cannot link a later occurrence to the same task.
        return None
    cmd = action.get("cmd")
    if isinstance(cmd, str):
        m = re.match(r"^(?:(?:python[\d.]*|node|bash|sh)\s+)?(?:\./)?(?:[\w-]+/)*([\w-]+)\.(?:py|sh|m?js)\b", cmd)
        if m:
            return m.group(1).lower()
    if name == "read" and os.path.basename(action.get("file") or "").lower() == "skill.md":
        return os.path.basename(os.path.dirname(action["file"])).lower()
    return None


_V2_BUILTIN_COMMANDS = set(
    "add-dir agents bashes bug clear compact config context cost doctor effort exit export fast fork help hooks "
    "ide init login logout mcp memory model output-style permissions plan plugin pr-comments privacy-settings "
    "release-notes rename resume rewind sandbox status statusline tasks terminal-setup theme todos upgrade usage "
    "vim".split())


def _v2_procedure_key(ep):
    text = _v2_human_text(ep["start"])
    slash = _V2_SLASH_RE.match(text)
    if slash and len(slash.group(1)) > 1 and slash.group(1).lower() not in _V2_BUILTIN_COMMANDS | {"handoff"}:
        # Running your own command is the saved procedure itself.
        return "/" + slash.group(1).lower(), "Save the steps for a task you repeat"
    if ("handoff" in ep["procedures"] or text.lower().startswith("/handoff ")
            or text.lower() == "/handoff"):
        return "handoff", "A /handoff command for fresh sessions"
    if _V2_HANDOFF_BRIEF_RE.search(text) and (_V2_PLAN_RE.search(text) or _V2_CHANGE_RE.search(text)
                                         or re.search(r"\b(?:write|draft|escribe|redacta)\b", text, re.I)):
        return "handoff", "A /handoff command for fresh sessions"
    # Keep the trigger and deliverable together. A broad use family is too coarse.
    words = _v2_words(re.split(r"[.!?\n]", text, maxsplit=1)[0])
    if len(words) >= 4 and _v2_brief_parts(text)[0] and not _v2_preference(text):
        return " ".join(words[:12]), "Save the steps for a task you repeat"
    return None


def _v2_days(episodes):
    return {ep["ts"].date() for ep in episodes if ep["ts"]}


def _v2_asked(episodes):
    """Plain evidence for a request repeated by hand, such as "asked 19 times in 4 tools"."""
    count = len(episodes)
    tools = len({ep["source"] for ep in episodes})
    times = "once" if count == 1 else f"{count} times"
    return f"asked {times} in {tools} tool{'' if tools == 1 else 's'}"


_V2_AUTOLOADED_RULES = {
    "claude-code": {"claude.md"}, "claude-desktop": {"claude.md"}, "codex": {"agents.md"},
    "cursor": {"agents.md", ".cursorrules"}, "antigravity": {"gemini.md", "agents.md"},
}
_V2_GLOBAL_RULE_RE = re.compile(r"(?:^~|^/Users/[^/]+|^/home/[^/]+|^[A-Za-z]:\\Users\\[^\\]+)[/\\]\.(?:claude|codex|gemini)[/\\]")


def _v2_rule_says(contents, key):
    """Whether a written rule covers a recurring preference."""
    if not isinstance(contents, str) or not contents:
        return False
    if key in _V2_STYLE_RULE_RE:
        return bool(_V2_STYLE_RULE_RE[key].search(contents))
    core = set(key.split())
    return len(core & set(_v2_words(contents))) >= max(3, (2 * len(core) + 2) // 3)


def _v2_rule_loaded(ep, written_ep, action):
    """Whether a later episode ran with the written rule in its context."""
    path = action.get("file") or ""
    name = os.path.basename(path).lower()
    if not (_V2_GLOBAL_RULE_RE.search(path) or written_ep["project"] == ep["project"]):
        return False
    return name in ep["rule_reads"] or name in _V2_AUTOLOADED_RULES.get(ep["source"], ())


def _v2_rule_covers(action, written_ep, projects, global_scope):
    """Whether a written rule reaches every project where a request came up."""
    return (not global_scope or bool(_V2_GLOBAL_RULE_RE.search(action.get("file") or ""))
            or projects == {written_ep["project"]})


def _v2_same_request(a, b):
    """Two generic requests match when they share most of their content words."""
    a, b = set(a.split()), set(b.split())
    shared = len(a & b)
    return shared >= 3 and shared * 2 >= len(a | b)


def _v2_setup_item(kind, title, where, episodes, why, prompt, evidence=None):
    count = len(episodes)
    tool_count = len({ep["source"] for ep in episodes})
    return {"kind": kind, "title": title, "where": where,
            "evidence": evidence or f"Asked {_v2_count(count, 'time')} in {_v2_count(tool_count, 'tool')}",
            "count": count, "tools": tool_count, "why": why, "prompt": prompt}


def _v2_count(number, word):
    """3 tasks, 1 tool."""
    return f"{number} {word}" + ("" if number == 1 else "s")


def _v2_rule_items(key, text, episodes, written, automatic):
    count = len(episodes)
    if key == "plain_language":
        title = "Answer me in plain English, everywhere"
        rule = "Start every answer with one plain sentence. Use simple words. Avoid jargon unless I ask for it."
        reason = f"You asked for plain language in {count} tasks."
    elif key == "long_dashes":
        title = "Avoid long dashes in your writing"
        rule = "Avoid em dashes. Use a period or comma where it fits."
        reason = f"You asked to avoid long dashes in {count} tasks."
    elif key == "short_answers":
        title = "Keep answers short, everywhere"
        rule = "Keep answers short. Lead with the answer, then only what I need to act on it."
        reason = f"You asked for short answers in {count} tasks."
    else:
        title = "Save a correction you keep making"
        # This is local report text. The compare record never includes it.
        rule = " ".join(text.split())[:240].replace("\u2014", ", ")
        reason = f"You gave the same correction in {count} tasks."
    is_global = key in _V2_STYLE_KEYS or len({
        ep["project"] for ep in episodes}) > 1 or len({ep["source"] for ep in episodes}) > 1
    location = "All projects" if is_global else "This project"
    target = "my global instructions" if is_global else "this project's instructions"
    items = []
    if not written:
        items.append(_v2_setup_item(
            "rule", title, location, episodes, reason,
            f"Add this standing rule to {target}. Keep a single source for the rule and point each "
            f"AI tool I use to it. Rule to save: {rule} Show me where you saved it.",
            evidence=_v2_asked(episodes)))
    if automatic:
        items.append(_v2_setup_item(
            "automatic_check", "Catch a repeat fix before work is done", location, episodes, reason,
            "Add a lasting automatic check for the following requirement. Use this project's existing "
            "checks if possible and run it before reporting that work is done. Save a small example "
            f"showing what the check catches. Requirement: {rule} Show me how to run it.",
            evidence=f"Asked in {_v2_count(count, 'task')} in "
                     f"{_v2_count(len({ep['source'] for ep in episodes}), 'tool')}"))
    return items


def _v2_carry(episodes, add):
    """Link recurring requests to later opportunities and mine set-up suggestions."""
    preferences = defaultdict(dict)
    opposing = defaultdict(set)
    rules_written = []
    procedures = defaultdict(list)
    project_notes = defaultdict(list)
    eligible = [ep for ep in episodes if ep["ts"]]
    for ep in sorted(eligible, key=lambda ep: ep["ts"]):
        text = _v2_human_text(ep["start"])
        slash = _V2_SLASH_RE.match(text)
        if slash:
            ep["procedures"].add(slash.group(1).lower())
        samples = [(text, False)] if text else []
        # Only a correction that says what to change can become a rule ("I don't see it" cannot).
        samples.extend((_v2_human_text(fix), True) for fix, exact, _ in _v2_fixes(ep) if exact)
        # A standing preference about every answer can come up in any message, not only the first.
        samples.extend((later, False) for later in map(_v2_human_text, ep.get("prompts", [])[1:])
                       if any(pattern.search(later) for pattern in _V2_STYLE_KEYS.values()))
        for sample, correction in samples:
            preference = _v2_preference(sample, correction)
            if preference:
                key, direction = preference
                if key not in _V2_STYLE_KEYS:
                    # The same correction is rarely worded the same way twice.
                    key = next((known for known in preferences if known not in _V2_STYLE_KEYS
                                and _v2_same_request(known, key)), key)
                opposing[key].add(direction)
                if direction or key not in _V2_STYLE_KEYS:
                    preferences[key].setdefault((ep["sid"], ep["ts"]), (ep, sample))
        for ts, contents, action in ep["rule_changes"]:
            if ts:
                rules_written.append((ts, contents, ep, action))
        procedure = _v2_procedure_key(ep)
        if procedure:
            # The same task is rarely asked in the same words: join it to an earlier, similar one.
            procedure = next((known for project, known in procedures if project == ep["project"]
                              and known[1] == procedure[1] and not known[0].startswith("/")
                              and _v2_same_request(known[0], procedure[0])), procedure)
            procedures[(ep["project"], procedure)].append(ep)
        if _V2_PROJECT_NOTE_RE.search(text) and (_has_constraint(text) or _has_intent(text)):
            words = tuple(_v2_words(re.split(r"[.!?\n]", text, maxsplit=1)[0])[:12])
            if len(words) >= 4 and not _v2_preference(text):
                project_notes[(ep["project"], words)].append(ep)

    items = []
    rule_scores = {}
    by_episode = {(ep["sid"], ep["ts"]): ep for ep in eligible}
    for key, occurrences in preferences.items():
        matches = list(occurrences.values())
        observed = [ep for ep, _ in matches]
        if len({ep["sid"] for ep in observed}) < 2 or len(_v2_days(observed)) < 2 or len(opposing[key]) > 1:
            continue
        latest, sample = matches[-1]
        projects = {ep["project"] for ep in observed}
        global_scope = key in _V2_STYLE_KEYS
        changes = [(ts, contents, ep, action) for ts, contents, ep, action in rules_written
                   if ep["project"] in projects or global_scope]
        linked = [(ts, ep, action) for ts, contents, ep, action in changes if _v2_rule_says(contents, key)]
        latest_request = latest["ts"]
        if linked:
            written_at, written_ep, written_action = min(linked, key=lambda row: row[0])
            first_request = observed[0]["ts"]
            matching_tasks = {(ep["project"], ep["use"]) for ep in observed if ep["use"]}
            recurring = {(ep["sid"], ep["ts"]) for ep in observed}
            for ep in eligible:
                if ep["ts"] <= first_request or "rules" not in ep["available"]:
                    continue
                marker = ep["sid"], ep["ts"]
                if marker in recurring:
                    status = False
                elif (ep["ts"] > written_at and _v2_rule_loaded(ep, written_ep, written_action)
                      and (global_scope or (ep["project"], ep["use"]) in matching_tasks)):
                    # The rule reached this later task and the request did not come back.
                    status = True if ep["closed"] else None
                else:
                    continue
                previous = rule_scores.get(marker)
                if previous is not False:
                    rule_scores[marker] = status
        else:
            # Repeating the fix is a later chance to carry it over, even if no rule was written.
            for ep in observed[1:]:
                marker = ep["sid"], ep["ts"]
                rule_scores[marker] = False
        # A later rule change hides the suggestion only when it covers this request. For a project
        # request, any later change to that project's rules counts, as the plan says.
        suppressed = (any(ts >= latest_request and _v2_rule_covers(action, ep, projects, global_scope)
                          for ts, ep, action in linked)
                      or not global_scope and any(ts >= latest_request for ts, _, _, _ in changes))
        recurring_after_rule = any(ts < latest_request for ts, _, _ in linked)
        mechanical = key == "long_dashes" or bool(_V2_MECHANICAL_RE.search(sample))
        # Plain words and short answers are taste: a rule, never an automatic check.
        automatic = ((recurring_after_rule or mechanical) and not _V2_TASTE_RE.search(sample)
                     and key not in ("plain_language", "short_answers"))
        # A preference about every answer is written down once a rule covers every project it came up in.
        written = any(_v2_rule_covers(action, ep, projects, global_scope) for _, ep, action in linked)
        if not suppressed:
            items.extend(_v2_rule_items(key, sample, observed, written, automatic))
    for marker, status in rule_scores.items():
        add(by_episode[marker], "rules", status)

    procedure_scores = {}
    for (_, (key, title)), matches in procedures.items():
        if len(matches) < 3 or len(_v2_days(matches)) < 2:
            continue
        # Require a repeated sequence or a procedure with a matching name.
        name_match = ("handoff" if key == "handoff" else key[1:] if key.startswith("/")
                      else "-".join(key.split()[:3]))
        invoked = [name_match in ep["procedures"] or
                   any(name.replace("-", " ") in key for name in ep["procedures"])
                   for ep in matches]
        patterns = Counter(ep["observed_classes"] for ep in matches if len(ep["observed_classes"]) >= 2)
        ordered = (any(count >= 2 for count in patterns.values())
                   or sum(bool(_V2_ORDERED_RE.search(ep["start"])) for ep in matches) >= 2)
        if not any(invoked) and not ordered:
            continue
        for ep, used in zip(matches[1:], invoked[1:]):
            marker = ep["sid"], ep["ts"]
            status = True if used else False if ep["closed"] else None
            if procedure_scores.get(marker) is not True:
                procedure_scores[marker] = status
        if any(invoked):
            continue
        if key == "handoff":
            prompt = ("Create reusable /handoff steps in my user commands. Have them write a plan for a fresh AI "
                      "session with the goal, limits, files, ordered steps and how to check the result. "
                      "Save the command and use a past handoff to show how it works.")
        else:
            example = " ".join(matches[-1]["start"].split())[:240].replace("\u2014", ", ")
            prompt = ("Save reusable steps for the task below as a project command. Say when to use it, what it "
                      "makes, which steps run in order and how to check the result. Save an example and show me "
                      f"how to run it. Task example: {example}")
        items.append(_v2_setup_item("saved_steps", title, "Reusable command", matches,
                                    f"You asked for the same work in {len(matches)} tasks.", prompt,
                                    evidence=f"Same request in {_v2_count(len(matches), 'task')} on "
                                             f"{_v2_count(len(_v2_days(matches)), 'day')}"))

    for marker, status in procedure_scores.items():
        add(by_episode[marker], "saved_steps", status)

    for matches in project_notes.values():
        if len({ep["sid"] for ep in matches}) < 3 or len(_v2_days(matches)) < 2:
            continue
        last = matches[-1]
        if any(ts >= last["ts"] and ep["project"] == last["project"] for ts, _, ep, _ in rules_written):
            continue
        items.append(_v2_setup_item(
            "project_note", "A project note every tool reads first", "This project", matches,
            f"You explained the same project limits in {len(matches)} tasks.",
            "Add a short AGENTS.md for this project and let CLAUDE.md and other tools point to it. "
            "Describe what this project does, what I want the AI to leave alone and how it should check the work. "
            "Keep the existing project rules and show me the files you changed.",
            evidence=_v2_asked(matches)))
    return items


def _v2_automatic_items(episodes):
    items = []
    background = []
    missed = [ep for ep in episodes if ep["code"] and ep["material"] and ep["check_last_change"] is False]
    unattended_count = unattended_checked = unattended_unchecked = 0
    for ep in episodes:
        for _, unattended, checked, changed in ep["runs"]:
            # A run that changed no files has nothing to check.
            if unattended and changed:
                if checked is False:
                    background.append(ep)
                unattended_count += 1
                unattended_checked += checked is True
                unattended_unchecked += checked is False
    # Only suggest it when a real share of these runs went unchecked.
    if unattended_unchecked >= 3 and unattended_unchecked >= 0.2 * unattended_count:
        items.append(_v2_setup_item(
            "automatic_check", "Check the work the AI does alone", "Background runs", background,
            "Some background runs had no check the logs could show.",
            "Add a standing rule to my global instructions for scheduled work and background runs. "
            "Set up an automatic check that runs the project's existing checks after the last change. "
            "Run it once and show me the results and where the rule and check are saved.",
            evidence=f"{unattended_checked} of {_v2_count(unattended_count, 'unattended run')} "
                     "that changed files ended with a check"))
    if len(missed) >= 3:
        items.append(_v2_setup_item(
            "automatic_check", "Run the project checks after the last change", "Coding work", missed,
            f"The logs show {len(missed)} coding tasks that ended without a check after the last change.",
            "Add a standing rule to my global instructions and set up an automatic check in this project "
            "so existing lint and test commands run after the final change. Keep them in the project instructions. "
            "Show me what passed, what failed and where you saved the check.",
            evidence=f"{_v2_count(len(missed), 'coding task')} ended without a check"))
    return items


_V2_SCORING_VERSION = "2.1.0"
_V2_LEVEL_NAMES = ["Starting", "Developing", "Proficient", "Advanced", "Expert"]
_V2_LEVEL_CRITERIA = [
    {"level": 2, "text": "Any two habits at 25% or more"},
    {"level": 3, "text": "Check after the last change 55%+, Say what you need 30%+, Say exactly what to fix 60%+"},
    {"level": 4, "text": "Level 3, plus checks 70%+, Check before you share it 60%+, and rules or saved steps"},
    {"level": 5, "text": "Level 4, plus Check work you hand off 60%+, and both rules and saved steps"},
]
_V2_LEVEL_RATES = {
    3: {"check_last_change": 55, "say_what_you_need": 30, "exact_fixes": 60},
    4: {"check_last_change": 70, "check_before_sharing": 60},
    5: {"check_handoffs": 60},
}


def _v2_habit_stats(counts):
    x, no, u = counts[True], counts[False], counts[None]
    n = x + no
    rate = x / n if n else None
    lo = hi = None
    if n:
        z = 1.6448536269514722       # central 90% Wilson interval
        denominator = 1 + z * z / n
        center = (rate + z * z / (2 * n)) / denominator
        margin = z * math.sqrt(rate * (1 - rate) / n + z * z / (4 * n * n)) / denominator
        lo, hi = max(0.0, center - margin), min(1.0, center + margin)
    coverage = n / (n + u) if n + u else 0.0
    return {"x": x, "n": n, "u": u, "rate": rate, "lo": lo, "hi": hi,
            "coverage": coverage, "enough": n >= 20 and 5 * n >= 4 * (n + u)}


def _v2_level(stats):
    def meets(key, threshold):
        habit = stats[key]
        return habit["enough"] and (habit["x"] * 100 >= threshold * habit["n"]
                                    if threshold else habit["x"] > 0)

    def missing(key, threshold):
        habit = stats[key]
        n = habit["n"]
        target = (threshold * n + 99) // 100 if threshold else 1
        return {"habit": key, "need": threshold / 100, "have": habit["rate"],
                "more": max(0, target - habit["x"]), "of": n}

    value = 1
    goals = {}
    unknown = False
    gaps = []
    starter = [key for key in stats if meets(key, 25)]
    if len(starter) < 2:
        outstanding = sorted((key for key in stats if key not in starter),
                             key=lambda key: (not stats[key]["enough"], -(stats[key]["rate"] or 0)))
        goals = {key: 25 for key in outstanding}
        gaps = [missing(key, 25) for key in outstanding[:2 - len(starter)]]
        unknown = (len(starter) + sum(not habit["enough"] for habit in stats.values())) >= 2
    else:
        value = 2
        for target_level, thresholds in _V2_LEVEL_RATES.items():
            goals = thresholds
            gaps = [missing(key, rate) for key, rate in thresholds.items() if not meets(key, rate)]
            carry = ("rules", "saved_steps")
            if target_level == 4 and not any(meets(key, 0) for key in carry):
                # Present the closer of the two options. Either one would meet this requirement.
                preferred = max(carry, key=lambda key: (not stats[key]["enough"], stats[key]["x"], stats[key]["n"]))
                gaps.append(missing(preferred, 0))
            if target_level == 5:
                gaps.extend(missing(key, 0) for key in carry if not meets(key, 0))
            if gaps:
                unknown = any(not stats[gap["habit"]]["enough"] for gap in gaps)
                break
            value = target_level
    next_level = {"value": value + 1, "name": _V2_LEVEL_NAMES[value], "missing": gaps} if value < 5 else None
    level = {"value": value, "name": _V2_LEVEL_NAMES[value - 1], "at_least": unknown,
             "beta": True, "names": list(_V2_LEVEL_NAMES), "next": next_level,
             "criteria": [dict(item) for item in _V2_LEVEL_CRITERIA]}
    return level, goals if next_level else {}


def _v2_runs(episodes):
    runs = [run for ep in episodes for run in ep["runs"]]
    if len(runs) < 10:
        return None
    steps = sorted(run[0] for run in runs)
    unattended = [run for run in runs if run[1]]
    return {"count": len(steps), "usual": int(statistics.median(steps)),
            "p90": steps[math.ceil(len(steps) * 0.9) - 1], "longest": steps[-1],
            "unattended": len(unattended), "unattended_checked": sum(run[2] is True for run in unattended)}


def _v2_session_capabilities(corpus, sid, source):
    if sid in corpus.session_caps:
        return corpus.session_caps[sid]
    adapter = ADAPTERS.get(source)
    caps = adapter.capabilities if adapter else {}
    if source == "cursor" and not any(event["kind"] == "tool_use" for event in corpus.v2_timelines[sid]):
        caps = dict(caps, edits=False, verify=False, delegation=False)
    return caps


def _v2_comparisons(episodes):
    """Two fixed splits of coding tasks. Keep missing checks separate from failing checks."""
    rows = []
    for key in ("say_what_you_need", "plan_first"):
        groups = [Counter(), Counter()]
        sessions = [set(), set()]
        for ep in episodes:
            if not (ep["material"] and ep["code"] and key in ep["available"]
                    and "check_last_change" in ep["available"]):
                continue
            if key == "plan_first":
                if not ep["big"]:
                    continue
                flag = ep["plan_first"]
            else:
                if not _v2_task_start(ep):
                    continue
                flag = ep["opening_complete"]
            if flag is None:
                continue
            check = ep["check_last_change"]
            outcome = ep["final_check"][0] if check and ep["final_check"] else (
                "unchecked" if check is False else "unknown")
            groups[flag][outcome] += 1
            if outcome in ("passed", "failed"):
                sessions[flag].add(ep["sid"])
        def summary(index):
            counts = groups[index]
            return {**{k: counts[k] for k in ("passed", "failed", "unknown", "unchecked")},
                    "sessions": len(sessions[index])}
        rows.append({"habit": key, "with": summary(1), "without": summary(0),
                     "show": all(g["passed"] + g["failed"] >= 10 and len(ids) >= 3
                                 for g, ids in zip(groups, sessions))})
    return rows


def build_report_data_v2(corpus, source=None):
    """Build the private report from a corpus read by parse() or merge_corpora()."""
    tool_habits = defaultdict(set)
    tool_messages = Counter()
    episodes = []
    uses = []
    use_rows = []   # (tool, model key, model name, model kind, use) per conversation
    for sid, timeline in corpus.v2_timelines.items():
        project = corpus.sessions[sid]["project"]
        tool = getattr(corpus, "session_source", {}).get(sid, source or corpus.source or "claude-code")
        caps = _v2_available(_v2_session_capabilities(corpus, sid, tool))
        tool_habits[tool].update(caps)
        tool_messages[tool] += sum(event["kind"] == "prompt" for event in timeline)
        observed = [_v2_episode(events, sid, project, tool, caps) for events in
                    _segment_events_into_episodes(timeline, include_unattended=True)]
        for index, ep in enumerate(observed):
            ep["opens"] = index == 0 or ep["fresh"]
        episodes.extend(observed)
        # Uses describe conversations. Rate each conversation's first and later typed messages once.
        prompts = [event["text"] for event in timeline if event["kind"] == "prompt"]
        if prompts:
            actions = [event for event in timeline if event["kind"] == "tool_use"]
            use = _v2_classify_use(prompts, actions)
            uses.append(use)
            use_rows.append((tool, *_v2_model_of(getattr(corpus, "session_models", {}).get(sid)), use))

    counts = defaultdict(Counter)
    brief_parts = Counter({"goal": 0, "limit": 0, "done": 0})
    outcomes = Counter({"passed": 0, "failed": 0, "unknown": 0})
    kinds = Counter()
    requested = attempted = prompted = 0
    practice = defaultdict(list)

    def add(ep, habit, value):
        if habit in ep["available"]:
            counts[habit][value] += 1
            if value is not None and ep["ts"]:
                practice[habit].append((ep["ts"], bool(value)))

    for ep in episodes:
        if _v2_task_start(ep):
            add(ep, "say_what_you_need", all(ep["parts"]))
            for label, part in zip(("goal", "limit", "done"), ep["parts"]):
                brief_parts[label] += part
        if ep["big"]:
            add(ep, "plan_first", ep["plan_first"])
        if ep["material"] and ep["code"] and "check_last_change" in ep["available"]:
            add(ep, "check_last_change", ep["check_last_change"])
            if ep["check_last_change"] and ep["final_check"]:
                # One entry per checked task: how its last check ended and the strongest kind.
                outcomes[ep["final_check"][0]] += 1
                prompted += ep["prompted_check"]
                kinds[ep["final_check"][1]] += 1
            requested += ep["requested"]
            attempted += ep["attempted"]
        fixes = _v2_fixes(ep)
        if fixes:
            add(ep, "exact_fixes", fixes[-1][1])
        if ep["handoff_seen"]:
            add(ep, "check_handoffs", ep["check_handoffs"])
        if ep["released"]:
            add(ep, "check_before_sharing", ep["check_before_sharing"])

    setup = _v2_carry(episodes, add) + _v2_automatic_items(episodes)
    setup.sort(key=lambda item: (-item["count"], -item["tools"], item["kind"] != "rule", item["title"]))
    filtered_setup = []
    automatic_count = 0
    for item in setup:
        automatic_count += item["kind"] == "automatic_check"
        if item["kind"] != "automatic_check" or automatic_count <= 3:
            filtered_setup.append(item)

    # One number per habit: the level reads the same counts the report shows.
    # Check after the last change only counts coding tasks, by definition (see above).
    stats = {key: _v2_habit_stats(counts[key]) for key in _V2_HABITS}
    level, goals = _v2_level(stats)
    habits = {}
    for key, (name, loop, d4) in _V2_HABITS.items():
        goal = goals[key] / 100 if key in goals else None
        habits[key] = {"name": name, "loop": loop, "d4": d4, **stats[key],
                       "goal": goal, "goal_level": level["next"]["value"] if goal is not None else None,
                       "detail": {}}
    n_briefs = habits["say_what_you_need"]["n"]
    habits["say_what_you_need"]["detail"] = {"parts": dict(brief_parts), "briefs": n_briefs}
    planned = habits["plan_first"]
    planned["detail"] = {"big": planned["n"], "planned": planned["x"]}
    habits["check_last_change"]["detail"] = {**outcomes, "kinds": dict(kinds),
                                             "requested": requested, "attempted": attempted,
                                             "prompted": prompted}
    for key, habit in habits.items():
        recent = sorted(practice[key], key=lambda pair: pair[0])[-5:]
        habit["recent"] = {"n": len(recent), "x": sum(value for _, value in recent)}
    tools_used = sorted(tool_habits, key=lambda key: (-tool_messages[key], key))
    bench = {"schema": "af.bench.v1", "scoring_version": _V2_SCORING_VERSION, "level": level["value"],
             "habits": {key: min(90, 10 * (10 * habit["x"] // habit["n"])) if habit["enough"] else None
                        for key, habit in habits.items()}}
    return {
        "schema": "af.report.v2", "scoring_version": _V2_SCORING_VERSION, "generated": datetime.now().date().isoformat(),
        "data": {"messages": sum(tool_messages.values()), "sessions": len(corpus.v2_timelines),
                 "episodes": len(episodes), "projects": len(corpus.projects), "tools": tools_used,
                 "first_day": corpus.first_ts.astimezone().date().isoformat() if corpus.first_ts else "",
                 "last_day": corpus.last_ts.astimezone().date().isoformat() if corpus.last_ts else "",
                 "active_hours": round(corpus.active_seconds / 3600, 1)},
        "level": level, "habits": habits, "runs": _v2_runs(episodes), "uses": _v2_uses_breakdown(uses, use_rows),
        "setup": filtered_setup[:6],
        "comparisons": _v2_comparisons(episodes),
        "tools": [{"key": key, "name": _V2_SOURCE_NAMES.get(key, key), "messages": tool_messages[key],
                   "habits": [habit for habit in _V2_HABITS if habit in tool_habits[key]]}
                  for key in tools_used],
        "bench": bench,
    }


def _terminal_summary_v2(data, path):
    level = data["level"]
    minimum = "at least " if level["at_least"] else ""
    lines = [f"AI Fluency Level {minimum}{level['value']} of 5 ({level['name']}, beta)"]
    order = sorted(data["habits"].values(), key=lambda h: (h["enough"], h["rate"] or 0, h["n"]), reverse=True)
    for habit in order[:3]:
        suffix = "" if habit["enough"] else " (not enough yet)"
        lines.append(f"  {habit['name']}: {habit['x']} of {habit['n']}{suffix}")
    lines.append(f"  Report: {path}")
    return "\n".join(lines)


_V2_HISTORY_FILE = "insight_history_v2.json"
_V2_HISTORY_KEEP = 120


def _v2_history_entry(data, source_key):
    """The dated summary kept after each report: level plus count and rate per habit. Numbers
    only (no prompts, names or paths), so the history file says nothing the report didn't."""
    level = data.get("level") or {}
    habits = {}
    for key, h in (data.get("habits") or {}).items():
        enough = bool(h.get("enough")) and h.get("rate") is not None
        habits[key] = {"x": h.get("x"), "n": h.get("n"), "rate": h.get("rate")} if enough else None
    recent = {key: h["recent"]["x"] for key, h in (data.get("habits") or {}).items()
              if h.get("enough") and h.get("recent", {}).get("n") == 5}
    return {"date": data.get("generated"), "source": source_key, "recent": recent,
            "scoring_version": data.get("scoring_version"),
            "level": level.get("value"), "at_least": bool(level.get("at_least")), "habits": habits}


def _v2_record_history(archive_dir, source_key, data, record=True):
    """Keep one summary per day and source in <archive>/insight_history_v2.json, and return this
    source's summaries made with the same scoring version, oldest first (today's included).
    Summaries from another scoring version are kept on disk but never compared."""
    if not archive_dir:
        return []
    path = os.path.join(os.path.expanduser(archive_dir), _V2_HISTORY_FILE)
    hist = []
    try:
        with open(path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        hist = [h for h in loaded if isinstance(h, dict) and h.get("date")] if isinstance(loaded, list) else []
    except (OSError, ValueError):
        hist = []
    entry = _v2_history_entry(data, source_key)
    if record and entry["date"]:
        hist = [h for h in hist if not (h.get("source") == source_key and h.get("date") == entry["date"])]
        hist.append(entry)
        hist.sort(key=lambda h: (str(h.get("date")), str(h.get("source"))))
        hist = hist[-_V2_HISTORY_KEEP:]
        tmp = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(hist, fh, indent=2)
            os.replace(tmp, path)
        except OSError:
            pass
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    else:
        hist = hist + [entry]
    seen = {}
    for h in hist:
        if h.get("source") == source_key and h.get("scoring_version") == entry["scoring_version"]:
            seen[h["date"]] = h
    return [seen[d] for d in sorted(seen)]


def _write_report(args, corpus, result, source=None, legacy=None, on_report=None):
    data = build_report_data_v2(corpus, source)
    if legacy is None:
        use_archive = not (getattr(args, "no_archive", False) or getattr(args, "path", None))
        history = _v2_record_history(
            args.archive if use_archive else None, source or "combined", data,
            record=not getattr(args, "quiet", False),
        )
        if history:
            data["history"] = history
    document = legacy if legacy is not None else render_report_v2(data)
    out_path = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(document)
    if getattr(args, "json_out", None):
        jp = os.path.abspath(os.path.expanduser(args.json_out))
        os.makedirs(os.path.dirname(jp) or ".", exist_ok=True)
        with open(jp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    if on_report is not None:
        on_report(data, result, document)
    if not args.quiet:
        print(_terminal_summary_v2(data, out_path))
    if not args.no_open:
        try:
            webbrowser.open("file://" + out_path)
        except Exception:
            pass
    return 0


def _run_all_sources(args, on_report=None):
    """--source all: every source with data on this machine, combined into ONE report with
    one score and one profile. The blend is honest per dimension: each dimension is scored
    over the merged data of only the sources that can observe it (see analyze_combined);
    per-source sub-scores ride along for the report's source-mix panel."""
    if args.path:
        print("--source all reads each source's standard location and can't be combined with "
              "an explicit path. Pass a specific --source together with the path.", file=sys.stderr)
        return 2
    entries = []
    keep_history = not (args.json or args.no_archive or args.quiet)
    v2_only = not (args.json_v1 or args.html_v1 or args.evidence or args.analysis or on_report or keep_history)
    archive_info = None
    for adapter in ADAPTERS.values():
        try:
            if not adapter.detect():
                continue
        except Exception:
            continue
        files = adapter.discover(None)
        if adapter.archive_enabled:
            files, ainfo = _merge_archive(files, adapter, args)
            if files or ainfo["archived_sessions"]:
                if archive_info is None:
                    archive_info = dict(ainfo)
                else:
                    for k in ("live_sessions", "archived_sessions", "merged_sessions", "new", "updated"):
                        archive_info[k] += ainfo[k]
        if not files:
            continue
        corpus = parse(files, adapter, outcomes=not args.json_v1)
        if not corpus.real_prompts and (args.json_v1 or not corpus.v2_timelines):
            continue
        if v2_only:
            entries.append({"source": adapter.name, "corpus": corpus})
        else:
            caps = getattr(adapter, "capabilities_observed", None)
            caps = caps(corpus) if caps else adapter.capabilities
            r = analyze(corpus, caps)
            entries.append({"source": adapter.name, "corpus": corpus, "caps": caps,
                            "overall": r["overall"], "band": r["band"],
                            "dims": {k: round(r["shrunk"][k]) for k in r["measurable"]}})
    if not entries:
        print("We couldn't find any chats to analyze on this computer.\n"
              "Try sending a message in Claude Code, Claude Cowork, Codex, Cursor, "
              "Google Antigravity or Vercel fx, then run the report again.", file=sys.stderr)
        return 1

    if v2_only:
        corpus = merge_corpora([(entry["source"], entry["corpus"]) for entry in entries])
        if args.json:
            print(json.dumps(build_report_data_v2(corpus), indent=2))
            return 0
        return _write_report(args, corpus, None)

    merged, result = analyze_combined(entries)
    cards, strength = build_action_plan(merged, result)
    caps_union = {k: any(e["caps"].get(k, True) for e in entries)
                  for k in ("prompts", "edits", "verify", "reads", "delegation")}

    analysis, analysis_note, rc = _load_analysis(
        args, result.get("fingerprint"), corpus=merged, source="combined"
    )
    if rc:
        return rc

    if args.evidence:
        bundle = build_evidence(merged, result, cards, archive_info,
                                source="combined", capabilities=caps_union)
        text = json.dumps(bundle, indent=2)
        if args.evidence == "-":
            print(text)
        else:
            ep = os.path.abspath(args.evidence)
            os.makedirs(os.path.dirname(ep) or ".", exist_ok=True)
            with open(ep, "w", encoding="utf-8") as f:
                f.write(text)
            if not args.quiet:
                print(f"  Evidence: {ep}", file=sys.stderr)

    if args.json:
        print(json.dumps(build_report_data_v2(merged), indent=2))
        return 0
    if args.json_v1:
        payload = {
            "source": "combined",
            "sources": result["sources"],
            "not_measurable": result["na_dims"],
            "overall": result["overall"], "overall_raw": result["overall_raw"],
            "band": result["band"], "archetype": result["archetype"]["label"],
            "dimensions_raw": result["raw"], "dimensions_adjusted": result["shrunk"],
            "confidence": result["conf"], "detail": result["detail"],
            "data_ingested": {
                "files": merged.files, "projects": len(merged.projects),
                "bytes": merged.total_bytes, "user_records": merged.user_records,
                "real_prompts": len(merged.real_prompts), "filtered": dict(merged.filtered),
                "active_hours": round(merged.active_seconds / 3600, 1),
                "prompt_distribution": result["dist"],
                "archive": archive_info,
            },
        }
        print(json.dumps(payload, indent=2))
        return 0

    hist_runs = _record_and_read_history(
        args.archive if not args.no_archive else None,
        "combined", result, merged,
        record=bool(not args.no_archive and not args.quiet),
    )
    legacy = None
    if args.html_v1 or args.analysis:
        legacy = build_html(merged, result, cards, strength, archive_info, analysis, analysis_note,
                            source="all sources", history_runs=hist_runs)
    return _write_report(args, merged, result, legacy=legacy, on_report=on_report)


def _configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


# >>> REPORT_TEMPLATE_V2 (generated by tools/build_engine.py from report/template.html; do not edit by hand)
REPORT_TEMPLATE_V2 = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<title>Your AI Fluency report</title>
<style>
/* VOICE a kind teacher: one plain sentence, one big picture, per screen
   IDEA a lesson in chapters; every count is squares you can see
   COLOUR deep green #00463c, lime = you, coral = goal (always labelled) */
:root{color-scheme:light dark;--g:#00463c;--g3:#003a32;--lime:#d4f57a;--bg:light-dark(#ffffff,#0c1613);--ink:light-dark(#10201b,#e8efe9);--mute:light-dark(#5f716b,#9fb2ab);--line:light-dark(#e3e9e6,#22322d);--soft:light-dark(#f2f6f3,#13221d);--you:light-dark(#00463c,#d4f57a);--youSoft:light-dark(#00463c2e,#d4f57a3a);--goal:light-dark(#d9482b,#ff8a70);--empty:light-dark(#d5dfdb,#2a3b35)}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}
i{font-style:normal}
body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.55 Inter,system-ui,sans-serif;overflow-x:clip}
h1,h2,h3{font-family:"Inter Tight",Inter,system-ui,-apple-system,"Segoe UI",sans-serif;letter-spacing:-.025em;line-height:1.05;margin:0}
a{color:inherit}
.prog{position:fixed;top:0;left:0;height:4px;width:0;background:var(--lime);z-index:6}
.ch{min-height:86vh;display:grid;align-content:center;justify-items:center;text-align:center;padding:clamp(56px,8vw,96px) max(5vw,16px);border-top:1px solid var(--line)}
.ch>*{max-width:760px;width:100%}
.n{font:700 13px Inter,sans-serif;letter-spacing:.08em;text-transform:uppercase;color:var(--mute)}
.ch h2,.ch h1{font-size:clamp(32px,5vw,56px);font-weight:800;margin-top:12px;max-width:18ch;justify-self:center}
.tell{margin:16px auto 0;font-size:clamp(17px,1.6vw,20px);color:var(--mute);max-width:46ch}
.tell b{color:var(--ink)}
.viz{margin-top:clamp(28px,4vw,44px)}
.fine{margin-top:14px;font-size:13.5px;color:var(--mute)}
/* hero */
.hero{background:var(--g);color:#eef6ef;border-top:0;margin-top:calc(-1*env(safe-area-inset-top,0px))}
.hero .n{color:#a9c8bc}
.hero h1{color:#fff}
.hero h1 em{font-style:normal;color:var(--lime)}
.hero .tell{color:#cfe3d9}.hero .tell b{color:#fff}
.hero .fine{color:#a9c8bc}
.stairs{--dp:clamp(8px,1.5vw,15px);display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:max(12px,calc(var(--dp) + 6px));padding:var(--dp) var(--dp) 0 0;align-items:end;height:260px}
.st{--fc:#0f5a4c;--tp:#2b7867;--sd:#083a30;border-radius:2px 0 0 0;background:var(--fc);position:relative;display:flex;align-items:flex-end;justify-content:center;padding-bottom:10px;font:700 14px "Inter Tight",sans-serif;color:#a9c8bc}
.st::before,.st::after{content:"";position:absolute;pointer-events:none}
.st::before{left:0;right:0;bottom:100%;height:var(--dp);background:var(--tp);transform:skewX(-45deg);transform-origin:left bottom}
.st::after{top:0;bottom:0;left:100%;width:var(--dp);background:var(--sd);transform:skewY(-45deg);transform-origin:left bottom}
.st.done{--fc:#2f7a6b;--tp:#5aa592;--sd:#1b5246;color:#e6f5c8}
.st.me{--fc:var(--lime);--tp:#f1ffc6;--sd:#97b83f;color:#0f2a24}
.st .you{position:absolute;top:calc(-1*var(--dp) - 42px);left:50%;transform:translateX(-50%);background:#fff;color:var(--g);font:800 14px "Inter Tight",sans-serif;border-radius:999px;padding:4px 12px;box-shadow:0 6px 16px #0004}
.st.next{background:transparent;outline:2px dashed var(--lime);outline-offset:-2px;color:var(--lime)}
.st.next::before,.st.next::after{display:none}
.anim .hero .st{transform:scaleY(.2);transform-origin:bottom;opacity:0}
.anim .hero.in .st{transition:transform .7s cubic-bezier(.2,1.2,.4,1),opacity .3s;transform:none;opacity:1}
.anim .hero.in .st:nth-child(2){transition-delay:.12s}.anim .hero.in .st:nth-child(3){transition-delay:.24s}.anim .hero.in .st:nth-child(4){transition-delay:.36s}.anim .hero.in .st:nth-child(5){transition-delay:.48s}
.stl{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;margin-top:8px;font-size:13px;color:#a9c8bc}
/* squares */
.sq{display:grid;grid-template-columns:repeat(10,minmax(0,1fr));gap:clamp(5px,.9vw,9px);max-width:520px;margin:0 auto}
.sq i{aspect-ratio:1;border-radius:7px;background:var(--empty);display:grid;place-items:center}
.sq i.f{background:linear-gradient(145deg,#e2fb93,#c3ea5c);box-shadow:inset 0 -3px 0 #a9d244}
.sq i.f::after{content:"";width:38%;height:22%;border-left:3px solid #0f3a31;border-bottom:3px solid #0f3a31;transform:translateY(-15%) rotate(-45deg)}
.sq i.gl{background:transparent;border:2.5px dashed var(--goal)}
.leg{display:flex;gap:18px;justify-content:center;flex-wrap:wrap;margin-top:16px;font-size:14px;color:var(--mute)}
.leg span{display:inline-flex;gap:8px;align-items:center}
.leg i{width:16px;height:16px;border-radius:4px;display:inline-block}
.leg .a{background:var(--lime);box-shadow:inset 0 -2px 0 #a9d244}.leg .y{background:var(--you);border-radius:50%}.leg .g{border:2px dashed var(--goal)}.leg .e{background:var(--empty)}
.big{font:800 clamp(64px,10vw,120px)/1 "Inter Tight",sans-serif;color:var(--you);letter-spacing:-.04em}
.big small{font-size:.35em;color:var(--mute);letter-spacing:0;margin-left:6px}
/* reveal */
.anim .ch .viz{opacity:0;transform:translateY(18px);transition:opacity .5s,transform .5s}
.anim .ch.in .viz{opacity:1;transform:none}
.anim .ch .sq i.f{transform:scale(.3);opacity:0}
.anim .ch.in .sq i.f{animation:pop .4s cubic-bezier(.3,1.5,.5,1) forwards;animation-delay:calc(var(--d)*18ms + 250ms)}
@keyframes pop{to{transform:none;opacity:1}}
/* bubbles */
.bub{display:grid;gap:18px;max-width:600px;margin:0 auto}
.br{display:grid;grid-template-columns:110px minmax(0,1fr) 84px;gap:14px;align-items:center;text-align:left}
.br>span{font-weight:600}
.br>b{font:800 22px "Inter Tight",sans-serif;text-align:right;white-space:nowrap}
.bs{display:grid;grid-template-columns:repeat(10,minmax(0,1fr));gap:6px}
.bs svg{width:100%;height:auto;display:block}
.bs path{fill:var(--empty)}
.bs .on path{fill:var(--you)}
.bs.goal .on path{fill:var(--goal)}
.bs .part path{fill:var(--you);opacity:.4}
/* bars */
.bars{display:grid;gap:22px;max-width:640px;margin:0 auto;text-align:left}
.bl{display:flex;justify-content:space-between;gap:12px;font-weight:600;margin-bottom:8px}
.bl b{font:800 22px "Inter Tight",sans-serif}
.bl b small{font:500 14px Inter,sans-serif;color:var(--mute);margin-left:6px}
.bt{height:36px;border-radius:18px;background:var(--soft);position:relative;overflow:hidden}
.bt i{position:absolute;left:0;top:0;bottom:0;border-radius:18px;background:var(--you);min-width:8px}
.bt i.lo{background:var(--goal)}
/* action */
.act{background:var(--g);color:#eef6ef;border-radius:24px;padding:clamp(22px,3vw,34px);text-align:left;display:grid;gap:14px}
.act h3{font-size:clamp(22px,2.6vw,30px);color:#fff}
.act .why{font-size:15px;color:#cfe3d9}
.act .why b{color:var(--lime)}
.ask{background:var(--g3);border-radius:14px;padding:16px;font-size:16px;color:#e6f5c8;display:grid;gap:10px}
.ask span{font-size:12px;text-transform:uppercase;letter-spacing:.07em;font-weight:700;color:#a9c8bc}
.cp{justify-self:start;font:600 14px Inter,sans-serif;border:0;border-radius:10px;padding:8px 14px;background:var(--lime);color:#0f2a24;cursor:pointer}
.more{margin-top:26px;display:grid;gap:8px;text-align:left}
.more h3{font-size:14px;font-family:Inter,sans-serif;color:var(--mute);text-transform:uppercase;letter-spacing:.07em;margin-bottom:4px}
/* recap */
.rc{display:grid;gap:12px;max-width:680px;margin:0 auto;text-align:left}
.rr{display:grid;grid-template-columns:minmax(0,220px) minmax(0,1fr) 64px;gap:14px;align-items:center}
.rr>span{font-weight:600;font-size:15.5px}
.rt{height:14px;border-radius:7px;background:var(--soft);position:relative}
.rt i{position:absolute;left:0;top:0;bottom:0;border-radius:7px;background:var(--you)}
.rt u{position:absolute;top:-5px;bottom:-5px;width:3px;margin-left:-1.5px;border-radius:2px;background:var(--goal)}
.rt.few{background:transparent;border:1.5px dashed var(--line);display:flex;align-items:center;padding-left:10px;font-size:12.5px;color:var(--mute);height:22px}
.rr>b{text-align:right;font:800 17px "Inter Tight",sans-serif}
.rr>b small{display:block;font:500 12px Inter,sans-serif;color:var(--mute)}
.rg{font:700 12px Inter,sans-serif;letter-spacing:.07em;text-transform:uppercase;color:var(--mute);margin-top:10px}
/* cta */
.cta{background:var(--g);color:#eef6ef;border-top:0}
.cta h2{color:#fff}.cta .tell{color:#cfe3d9}.cta .n{color:#a9c8bc}
.btn{display:inline-block;font:600 17px Inter,sans-serif;border-radius:14px;padding:14px 26px;cursor:pointer;border:0;background:var(--lime);color:#0f2a24;text-decoration:none}
.world{width:min(420px,80vw);margin:0 auto;display:block}
footer{padding:28px max(5vw,16px);font-size:13.5px;color:var(--mute);text-align:center}
footer details{max-width:640px;margin:0 auto;text-align:left}
footer summary{cursor:pointer;font-weight:600;text-align:center}
footer li{margin:4px 0}
/* ring */
.ring{width:min(420px,100%);height:auto;display:block;margin:0 auto}
.anim .ch .ring .arc{stroke-dashoffset:var(--c)}
.anim .ch.in .ring .arc{transition:stroke-dashoffset 1.2s cubic-bezier(.3,.9,.3,1) .3s;stroke-dashoffset:var(--o)}
/* fork */
.fork{width:min(680px,100%);height:auto;display:block;margin:0 auto}
.change{width:min(680px,100%);height:auto;display:block;margin:0 auto;overflow:visible}
.anim .ch .fork .flow{clip-path:inset(0 100% 0 0)}
.anim .ch.in .fork .flow{transition:clip-path 1.1s ease-out .3s;clip-path:inset(0 0 0 0)}
/* clusters */
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:clamp(12px,3vw,40px);max-width:680px;margin:0 auto}
.pair figure{margin:0;display:grid;justify-items:center;gap:6px}
.pair svg{width:100%;max-width:300px;height:auto}
.pair .one{font:800 clamp(34px,5vw,52px)/1 "Inter Tight",sans-serif;color:var(--you)}
.pair .one.lo{color:var(--goal)}
.pair figcaption{font-weight:600}
.pair small{display:block;font-size:13.5px;color:var(--mute);font-weight:500}
/* rose */
.rose{position:relative;width:min(640px,100%);aspect-ratio:1;margin:0 auto}
.rose svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.rose .lab{position:absolute;width:30%;font-size:clamp(12.5px,1.5vw,15px);line-height:1.25;font-weight:600}
.rose .lab b{display:block;font:800 clamp(16px,2vw,22px) "Inter Tight",sans-serif;color:var(--you)}
.rose .lab.few b{font:500 12.5px Inter,sans-serif;color:var(--mute)}
.rose .lab.few{color:var(--mute)}
.rose.sm{aspect-ratio:1/1.3}.rose.sm .lab{width:30%;font-size:12px}
.rose .r{text-align:left;transform:translateY(-50%)}.rose .l{text-align:right;transform:translate(-100%,-50%)}
.anim .ch .rose .pet{transform:scale(0)}
.anim .ch.in .rose .pet{transition:transform .7s cubic-bezier(.3,1.3,.5,1);transition-delay:calc(var(--d)*90ms + 250ms);transform:none}
/* what counts as a check */
.counts{margin:20px auto 0;max-width:600px}
.counts h3{font:700 12px Inter,sans-serif;letter-spacing:.07em;text-transform:uppercase;color:var(--mute);margin-bottom:10px}
.counts ul{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:8px;justify-content:center}
.counts li{font-size:14.5px;font-weight:600;border-radius:999px;padding:6px 13px 6px 7px;display:inline-flex;gap:8px;align-items:center;background:var(--soft)}
.counts li::before{content:"\2713";width:21px;height:21px;border-radius:50%;display:grid;place-items:center;font-size:12px;font-weight:800;background:var(--lime);color:#0f2a24}
.counts li.no{color:var(--mute);background:transparent;border:1.5px dashed var(--line)}
.counts li.no::before{content:"\2715";background:var(--empty);color:var(--mute)}
/* first-message examples */
:root{--h1:light-dark(#d4f57a,#d4f57a55);--h2:light-dark(#b9defc,#7cc4ff50);--h3:light-dark(#ffd2a6,#ffad6050)}
.msgs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:clamp(14px,2.5vw,28px);max-width:780px;margin:0 auto;text-align:left;align-items:stretch}
.msg{margin:0;border:1px solid var(--line);border-radius:22px;padding:18px;display:grid;gap:14px;align-content:start;background:var(--bg)}
.msg.good{border:2px solid var(--you)}
.msg figcaption{display:flex;justify-content:space-between;gap:10px;align-items:baseline;font-size:14.5px}
.msg figcaption span{color:var(--mute);font-size:13px;white-space:nowrap}
.msg.good figcaption span{color:var(--you);font-weight:700}
.bubble{background:var(--soft);border-radius:18px 18px 18px 5px;padding:14px 16px;font-size:clamp(17px,1.9vw,20px);line-height:1.75;font-weight:500}
.bubble mark{color:inherit;padding:1px 2px;border-radius:3px;-webkit-box-decoration-break:clone;box-decoration-break:clone}
.bubble .m1{background:linear-gradient(transparent 52%,var(--h1) 52%)}.bubble .m2{background:linear-gradient(transparent 52%,var(--h2) 52%)}.bubble .m3{background:linear-gradient(transparent 52%,var(--h3) 52%)}
.parts{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:6px}
.parts li{font-size:13.5px;font-weight:600;border-radius:999px;padding:4px 11px;display:inline-flex;gap:6px;align-items:center}
.parts li.ok::before{content:"\2713";font-weight:800}
.parts li.m1{background:var(--h1)}.parts li.m2{background:var(--h2)}.parts li.m3{background:var(--h3)}
.parts li.no{border:1.5px dashed var(--line);color:var(--mute)}.parts li.no::before{content:"\2715"}
.anim .ch .bubble mark{background-size:0 100%;background-repeat:no-repeat}
.anim .ch.in .bubble mark{transition:background-size .6s ease-out;background-size:100% 100%}
.anim .ch.in .bubble .m2{transition-delay:.5s}.anim .ch.in .bubble .m3{transition-delay:1s}
/* trail */
.trail{width:min(740px,100%);height:auto;display:block;margin:0 auto;overflow:visible}
.anim .ch .trail .run{stroke-dashoffset:var(--L)}
.anim .ch.in .trail .run{transition:stroke-dashoffset 2.4s cubic-bezier(.5,0,.3,1) .3s;stroke-dashoffset:0}
.anim .ch .trail .mk{opacity:0}
.anim .ch.in .trail .mk{transition:opacity .4s;transition-delay:var(--t);opacity:1}
.tkey{list-style:none;margin:14px auto 0;padding:0;display:grid;gap:6px;max-width:300px;text-align:left;font-size:15px;color:var(--mute)}.tkey b{display:inline-block;min-width:44px;font:800 18px "Inter Tight",sans-serif;color:var(--ink)}.tkey .lo b{color:var(--goal)}
@media(max-width:600px){.msgs{grid-template-columns:minmax(0,1fr)}}
/* treemap */
.tmap{position:relative;width:min(760px,100%);aspect-ratio:16/10;margin:0 auto}
.tmap .t{position:absolute;border-radius:10px;padding:10px 11px;text-align:left;overflow:hidden;display:flex;flex-direction:column;justify-content:space-between;outline:3px solid var(--bg);outline-offset:-1.5px}
.tmap .t b{font:700 clamp(12.5px,1.45vw,15px)/1.2 Inter,sans-serif}
.tmap .t span{font:800 clamp(20px,3vw,34px)/1 "Inter Tight",sans-serif;letter-spacing:-.02em}
.tmap .t.s{padding:7px 8px}.tmap .t.s b{font-size:12px}.tmap .t.s span{font-size:17px}
.tmap .t.xs{padding:0}.tmap .t.xs>*{display:none}
.anim .ch .tmap .t{opacity:0;transform:scale(.92)}
.anim .ch.in .tmap .t{transition:opacity .45s,transform .45s cubic-bezier(.3,1.3,.5,1);transition-delay:calc(var(--d)*70ms + 200ms);opacity:1;transform:none}
.leg .fm{width:14px;height:14px;border-radius:4px}
@media(max-width:600px){.tmap{aspect-ratio:1/1.05}}
/* setup list */
.scope{display:flex;gap:8px;flex-wrap:wrap}
.scope span{font-size:12.5px;font-weight:600;border-radius:999px;padding:3px 10px;background:#0f5a4c;color:#e6f5c8}
details.mi{display:block;padding:0;border:1px solid var(--line);border-radius:14px}
details.mi summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:minmax(0,1fr) auto 18px;gap:12px;align-items:center;padding:12px 14px}
details.mi summary::-webkit-details-marker{display:none}
details.mi summary::after{content:"+";font:600 20px Inter,sans-serif;color:var(--mute);text-align:center}
details.mi[open] summary::after{content:"\2212"}
.mi .ic{width:34px;height:34px;border-radius:10px;background:var(--soft);display:grid;place-items:center;font-size:17px}
.mi summary b{font-weight:600;display:block}
.mi summary em{font-style:normal;font-size:13px;color:var(--mute)}
.mi .ev{font-size:13px;color:var(--mute);background:var(--soft);border-radius:999px;padding:2px 10px;white-space:nowrap}
.mi .mb{padding:0 14px 14px;display:grid;gap:10px}
.mi .mb p{margin:0;font-size:14.5px;color:var(--mute)}
.mi .ask{background:var(--g);color:#e6f5c8}
/* dialog */
dialog{border:0;border-radius:20px;padding:0;max-width:min(500px,94vw);width:100%;background:var(--bg);color:var(--ink);box-shadow:0 24px 70px rgba(0,0,0,.35)}
dialog::backdrop{background:rgba(5,20,16,.55)}
.dlg{padding:24px;display:grid;gap:16px}
.dlg h2{font-size:24px}
.dlg h3{font:700 12px Inter,sans-serif;text-transform:uppercase;letter-spacing:.07em;color:var(--mute);margin-bottom:8px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chips span{font-size:14px;border-radius:999px;padding:4px 11px;background:var(--youSoft);font-weight:600}
.chips.no span{background:var(--soft);color:var(--mute);text-decoration:line-through;font-weight:500}
.dlg p{margin:0;font-size:14px;color:var(--mute)}
.dlg label{display:flex;gap:10px;align-items:flex-start;font-size:15px}
.dlg input{width:18px;height:18px;margin-top:2px}
.dlg .row{display:flex;gap:10px;justify-content:flex-end}
.dlg .btn{font-size:15px;padding:11px 18px;background:var(--you);color:var(--bg)}
.dlg .btn.no{background:var(--soft);color:var(--ink)}
.dlg .btn:disabled{opacity:.45;cursor:not-allowed}
/* star */
.star{position:fixed;right:max(16px,env(safe-area-inset-right,0px));bottom:max(16px,env(safe-area-inset-bottom,0px));z-index:5;width:min(330px,calc(100vw - 32px));background:var(--g);color:#eef6ef;border-radius:16px;padding:16px;display:grid;grid-template-columns:40px minmax(0,1fr);gap:12px;box-shadow:0 18px 50px rgba(0,0,0,.3);transform:translateY(140%);opacity:0;transition:transform .35s cubic-bezier(.2,1.2,.4,1),opacity .2s;text-align:left}
.star.on{transform:none;opacity:1}
.star .si{width:40px;height:40px;border-radius:12px;background:var(--g3);display:grid;place-items:center;font-size:22px;color:var(--lime)}
.star b{display:block;font:700 16px "Inter Tight",sans-serif;color:#fff}
.star span{font-size:13.5px;color:#cfe3d9}
.star .sr{grid-column:1/-1;display:flex;gap:8px;justify-content:flex-end}
.star a,.star button{font:600 14px Inter,sans-serif;border-radius:10px;padding:8px 14px;cursor:pointer;text-decoration:none;border:0}
.star a{background:var(--lime);color:#0f2a24}.star button{background:transparent;color:#cfe3d9}
@media(prefers-reduced-motion:reduce){.star{transition:none}}
@media(max-width:600px){.stairs{height:200px}.br{grid-template-columns:minmax(0,1fr) 56px}.br .bs{grid-column:1/-1;grid-row:2}.rr{grid-template-columns:minmax(0,1fr) 56px;gap:4px 12px}.rr .rt{grid-column:1/-1;grid-row:2}details.mi summary{grid-template-columns:minmax(0,1fr) 18px}.mi .ev{grid-column:1;justify-self:start;grid-row:2}details.mi summary::after{grid-row:1/span 2;grid-column:2}}
/* shadcn-style controls (from the GPT design pass) */
:where(a,button,summary,input,textarea):focus-visible{outline:2px solid var(--ring,#d4f57a);outline-offset:3px}
.ui-btn{min-height:44px;padding:9px 16px;border:1px solid transparent;border-radius:10px;display:inline-flex;justify-content:center;align-items:center;gap:8px;font:600 15px/1.2 Inter,sans-serif;text-decoration:none;cursor:pointer;white-space:nowrap}
.ui-btn svg{width:17px;height:17px;flex:none}
.ui-btn.primary{background:var(--you);color:var(--bg)}
.ui-btn.secondary{background:transparent;color:var(--ink);border-color:var(--line)}
.ui-btn.lime{background:var(--lime);color:#0f2a24}
.ui-btn.glass{background:#ffffff14;color:#fff;border-color:#ffffff3a}
@media(hover:hover){.ui-btn.secondary:hover,.ui-btn.glass:hover{background:#ffffff22}.ui-btn.primary:hover,.ui-btn.lime:hover{box-shadow:inset 0 0 0 2px #0000002a}}
/* share dialog */
dialog.sh{max-width:min(560px,94vw);max-height:calc(100svh - 32px);overflow:auto;border:1px solid var(--line)}
.sh .dlg{gap:18px}
.sh .x{position:absolute;right:12px;top:12px;width:40px;height:40px;border-radius:10px;border:0;background:transparent;color:var(--mute);font-size:24px;cursor:pointer}
.sh .pick{display:flex;flex-wrap:wrap;gap:6px}
.sh .pick button{font:600 14px Inter,sans-serif;border-radius:999px;padding:7px 13px;border:1px solid var(--line);background:transparent;color:var(--ink);cursor:pointer}
.sh .pick button[aria-pressed=true]{background:var(--you);color:var(--bg);border-color:transparent}
.sh textarea{width:100%;min-height:150px;resize:vertical;border:1px solid var(--line);border-radius:12px;padding:12px;font:15px/1.5 Inter,sans-serif;background:var(--soft);color:var(--ink)}
.sh .acts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.sh .acts .wide{grid-column:1/-1}
.sh .note{font-size:13px;color:var(--mute);display:flex;gap:8px;align-items:flex-start}
.sh .st8{font-size:13.5px;color:var(--you);font-weight:600;min-height:1.2em;margin:0}
/* the card: raised rim, sheen that follows the pointer, gentle tilt */
.share-preview{width:min(100%,420px);margin:0 auto;perspective:900px}
.share-card{position:relative;overflow:hidden;display:grid;gap:16px;padding:22px 22px 18px;border-radius:22px;text-align:left;color:#f2f8f3;
 background:radial-gradient(120% 80% at var(--mx,80%) var(--my,0%),#ffffff26,transparent 55%),linear-gradient(150deg,#00594b,#00463c 45%,#0a2b24);
 border:1px solid #5f9486;box-shadow:inset 0 1px 0 #ffffff40,0 6px 0 #04211b,0 22px 40px #0007;transform:rotateX(var(--rx,0deg)) rotateY(var(--ry,0deg));transition:transform .14s ease-out;transform-style:preserve-3d}
.share-card::after{content:"";position:absolute;inset:-40% -10% auto auto;width:220px;height:220px;border-radius:50%;background:radial-gradient(circle,#d4f57a55,transparent 68%);pointer-events:none}
.share-card .ey{font:700 11.5px Inter,sans-serif;letter-spacing:.1em;text-transform:uppercase;color:#bed9cb;display:flex;justify-content:space-between;gap:8px}
.share-card .hl{font:800 clamp(23px,5.4vw,29px)/1.08 "Inter Tight",sans-serif;letter-spacing:-.02em;color:#fff;text-wrap:balance}
.share-card .hl em{font-style:normal;color:#d4f57a}
.share-card .sts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.share-card .sts div{background:#ffffff12;border:1px solid #ffffff1f;border-radius:12px;padding:10px 10px 9px;transform:translateZ(18px)}
.share-card .sts b{display:block;font:800 clamp(19px,4.4vw,25px)/1 "Inter Tight",sans-serif;color:#d4f57a;white-space:nowrap}
.share-card .sts span{display:block;margin-top:5px;font-size:12px;line-height:1.25;color:#cfe3d9}
.share-card .ft{display:flex;flex-wrap:wrap;justify-content:space-between;gap:2px 10px;align-items:baseline;border-top:1px solid #ffffff26;padding-top:12px;font-size:12.5px;color:#cfe3d9}
.share-card .ft b{color:#fff;font-weight:700;white-space:nowrap}.share-card .ft span{white-space:nowrap}
@media(prefers-reduced-motion:no-preference){.share-preview.idle .share-card{animation:float 6s ease-in-out infinite}}
@keyframes float{0%,100%{transform:rotateX(4deg) rotateY(-6deg)}50%{transform:rotateX(-3deg) rotateY(6deg)}}
@media(max-width:600px){dialog.sh{position:fixed;inset:auto 0 0;margin:0;width:100%;max-width:none;max-height:92svh;border-radius:22px 22px 0 0}.sh .dlg{padding-bottom:max(20px,env(safe-area-inset-bottom))}}
dialog.sh{border-radius:22px;padding:0;width:100%;background:var(--bg);color:var(--ink);box-shadow:0 24px 70px rgba(0,0,0,.4)}
dialog.sh::backdrop{background:rgba(5,20,16,.62);backdrop-filter:blur(3px)}
.sh .dlg{position:relative;padding:24px;display:grid;text-align:left}
.sh h2:focus{outline:none}.sh h2{font:800 24px/1.1 "Inter Tight",sans-serif;letter-spacing:-.02em;padding-right:40px}
.sh h3{font:700 12px Inter,sans-serif;text-transform:uppercase;letter-spacing:.07em;color:var(--mute);margin:0 0 8px}
.shr{margin-top:22px;display:flex;gap:10px;justify-content:center;flex-wrap:wrap}
/* additions for the data-driven report */
body{font-family:Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.terms{margin:6px 0 0;padding-left:20px;display:grid;gap:4px;text-align:left;font-size:15px;line-height:1.45}
.crit{list-style:none;margin:10px 0 0;padding:0;display:grid;gap:6px}
.crit li{display:grid;grid-template-columns:28px minmax(0,1fr);gap:8px}
.crit li b{font:800 15px "Inter Tight",Inter,system-ui,sans-serif;color:var(--you)}
.tt{width:100%;border-collapse:collapse;margin-top:8px;font-size:13px}
.tt th,.tt td{text-align:left;padding:6px 4px;border-bottom:1px solid var(--line);vertical-align:top}
.tt th{color:var(--mute);font-weight:600}
.need{list-style:none;margin:18px auto 0;padding:0;display:grid;gap:8px;max-width:520px;text-align:left}
.need li{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:12px;align-items:center;border:1px solid #ffffff2e;border-radius:12px;padding:10px 14px;color:#e6f5c8;font-size:15px}
.need li b{color:#fff;font-weight:600}
.need li span{font:800 15px "Inter Tight",Inter,system-ui,sans-serif;color:var(--lime);white-space:nowrap}
.one{margin:0 auto;display:grid;gap:10px;max-width:640px}
.empty{color:var(--mute)}
.theme{position:fixed;top:12px;right:12px;z-index:7;width:40px;height:40px;border-radius:12px;border:1px solid #ffffff3a;background:#00463ccc;color:#fff;cursor:pointer;display:grid;place-items:center}
.theme svg{width:18px;height:18px}
@media print{.prog,.star,.theme,.shr{display:none!important}.ch{min-height:0;break-inside:avoid}}

/* Use the same green, lime and full-page rhythm as the level chapter. */
.team{background:var(--g);color:#fff;border:0}
.team .n,.team .fine,.team small{color:#cfe3d9}
.team .viz{max-width:1000px;margin-top:24px}
.switch{display:inline-flex;width:auto;justify-self:center;border:1px solid #ffffff45;border-radius:30px;padding:4px;gap:3px}
.switch button,.player{border:0;background:transparent;color:inherit;font:inherit;cursor:pointer}
.switch button{padding:9px 18px;border-radius:24px;font-size:15px;font-weight:650}
.switch button[aria-pressed=true]{background:var(--lime);color:#10201b}
#lineup{margin:34px auto;display:flex;flex-wrap:wrap;justify-content:center;gap:28px 12px}
.player{display:flex;flex-direction:column;align-items:center;justify-content:start;width:18%;min-width:152px;font-size:16px;gap:6px;padding:6px}
.player strong{min-height:2.5em;display:grid;align-content:center;line-height:1.15;font-size:18px;letter-spacing:-.02em}
.player small{font-size:13px}
.orbit{width:min(142px,100%);aspect-ratio:1;border-radius:50%;background:conic-gradient(var(--paint) var(--share),#ffffff22 0);display:grid;place-items:center;margin:8px auto 12px}
.orbit b{width:77%;aspect-ratio:1;border-radius:50%;background:var(--g);display:grid;place-items:center;font-size:32px;letter-spacing:-.045em}
.player:hover .orbit,.player[aria-expanded=true] .orbit{outline:2px solid var(--paint);outline-offset:5px}
.more-label{font-size:14px;color:var(--lime);font-weight:650;margin-top:auto;padding-top:8px}
#breakdown:not(:empty){max-width:600px;margin:auto;padding:24px;border-radius:22px;background:#003a32}
#breakdown h3{margin-bottom:20px}
#breakdown p{margin:12px 0 0;color:#cfe3d9;font-size:15px}
.use-row{display:grid;grid-template-columns:1fr 1fr 34px;gap:12px;align-items:center;text-align:left;font-size:15px;margin:8px 0}
.use-row i{height:12px;border-radius:8px;background:linear-gradient(to right,var(--lime) var(--share),#ffffff24 0)}
.use-row b{text-align:right}
.use-list{max-width:440px;margin:16px auto 0;color:var(--mute);font-size:15px}
.use-list summary{cursor:pointer}
.use-list p{display:flex;justify-content:space-between;margin:6px}
.outcome{background:#f6f1e4;color:#10201b}
.outcome .n,.outcome .tell,.outcome .fine{color:#465c54}
.outcome .tell b{color:#00463c}
.outcome .switch{border-color:#00463c45;margin:20px auto 14px}
.outcome .switch button[aria-pressed=true]{background:#00463c;color:white}
#comparison h2{margin:12px auto 0;max-width:22ch}
.compare-bars{display:flex;justify-content:center;gap:clamp(20px,6vw,72px);margin:28px auto}
.compare-bars>div{display:flex;flex-direction:column;align-items:center;width:40%;max-width:190px}
.compare-bars strong{font-size:clamp(42px,6vw,76px);line-height:1;letter-spacing:-.055em;color:#00463c}
.pillar{height:clamp(100px,21vh,200px);width:78%;margin:22px 0 12px;display:flex;align-items:end;background:#e5e2d7}
.pillar i{display:block;width:100%;position:relative;background:#00463c;transform-origin:bottom}
.pillar i:before{content:"";position:absolute;inset:-10px 0 100%;transform:skewX(-45deg);transform-origin:bottom;background:#368375}
.pillar i:after{content:"";position:absolute;inset:0 -10px 0 100%;transform:skewY(-45deg);transform-origin:left;background:#002e28}
.pillar i[style="height:0%"]:before{display:none}
.compare-bars>div+div i{background:#92c8b6}
.compare-bars>div+div i:before{background:#b1e4d4}
.compare-bars>div+div i:after{background:#468976}
.compare-bars small{color:#465c54}
.fine{overflow-wrap:anywhere}
.ch .fine{max-width:68ch}
.ask.practice{max-width:560px;margin:auto;text-align:left;padding:26px;gap:16px;font-size:20px}
.practice .cp{padding:12px 18px}
.ch .switch button:focus-visible,.ch .player:focus-visible{outline:3px solid #70c5ff}
@media(prefers-reduced-motion:no-preference){.anim .ch.in .pillar i{animation:grow .7s ease-out}@keyframes grow{from{transform:scaleY(0)}}}
@media(max-width:650px){
  .player{min-width:0;width:46%;font-size:14px}.player strong{font-size:16px}.orbit{width:104px}.orbit b{font-size:26px}
  .switch button{font-size:14px;padding:10px 12px}
  .player small{font-size:12px}.compare-bars b{line-height:1.2;margin:6px auto}
  .use-row{grid-template-columns:1.5fr 1fr 26px;font-size:13px}
  .ch .need li{font-size:14px;gap:6px;padding:9px}.need li span{font-size:14px}
}
.ch h1,.ch h2,.hero .n{text-wrap:balance}
.team h2{max-width:22ch}
.ask,.mi summary,.mi .ev,.player{overflow-wrap:anywhere}
.mi .ev{white-space:normal}
@media(max-width:380px){.stl span{font-size:10px}.stl{gap:4px}.ch .need li{font-size:13px}}
@media(min-width:560px) and (max-width:810px){.rose:not(.sm) .lab{width:23%}}
</style>
</head>
<body>
<div class="prog" id="prog" aria-hidden="true"></div>
<main id="app"><section class="ch"><p class="tell">Loading your report…</p></section></main>

<footer id="foot"></footer>

<dialog id="dlg" aria-labelledby="dlgT">
 <form method="dialog" class="dlg">
  <h2 id="dlgT">Share this to compare?</h2>
  <div><h3>What's shared</h3><ul class="terms">
   <li>Your level, from 1 to 5.</li>
   <li>Each habit as a rounded number, in steps of 10%, like "30 to 40%".</li>
   <li>Which version of the rules made those numbers.</li>
  </ul></div>
  <div><h3>Never shared</h3><div class="chips no"><span>messages</span><span>code</span><span>names</span><span>folders</span><span>dates</span><span>tools</span><span>IDs</span></div></div>
  <div><h3>What happens next</h3><ul class="terms">
   <li>You sign in with Google or GitHub, so each person counts once.</li>
   <li>Your rounded numbers are saved once a month, linked to your account but not to your name or email.</li>
   <li>You can delete them at any time. Months already published stay as they are.</li>
   <li>Only group totals are published, for anyone to see and use. A group is only shown once enough people are in it.</li>
  </ul></div>
  <label><input type="checkbox" id="agree"> <span>I agree to the <a href="https://feloguarin.github.io/ai-fluency/#privacy" target="_blank" rel="noopener">privacy notice and terms</a></span></label>
  <div class="row"><button class="btn no" value="cancel" type="submit">Not now</button><button class="btn" id="send" type="button" disabled>Open the comparison</button></div>
 </form>
</dialog>

<dialog id="shDlg" class="sh" aria-labelledby="shT">
 <div class="dlg">
  <button class="x" type="button" id="shX" aria-label="Close">×</button>
  <h2 id="shT" tabindex="-1" autofocus>Show people how you work with AI.</h2>
  <div class="share-preview idle" id="shPrev"><div class="share-card" id="shCard"></div></div>
  <div><h3>Pick your headline</h3><div class="pick" id="shPick" role="group" aria-label="Pick your headline"></div></div>
  <div><h3><label for="shText">Your post (you can edit it)</label></h3><textarea id="shText"></textarea></div>
  <div class="acts">
   <button class="ui-btn primary wide" type="button" id="shNative" hidden><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 3v12M7 8l5-5 5 5M5 13v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6"/></svg>Share…</button>
   <a class="ui-btn secondary" id="shX1" target="_blank" rel="noopener"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M17.8 3h3.1l-6.8 7.7L22 21h-6.2l-4.9-6.4L5.3 21H2.2l7.2-8.3L1.8 3h6.4l4.4 5.8L17.8 3zm-1.1 16.2h1.7L7.4 4.7H5.6l11.1 14.5z"/></svg>Post on X</a>
   <a class="ui-btn secondary" id="shLi" target="_blank" rel="noopener"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M4.98 3.5a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5zM3 9.5h4V21H3zM9.5 9.5h3.8v1.6h.1c.5-1 1.8-2 3.8-2 4 0 4.8 2.6 4.8 6V21h-4v-5.2c0-1.2 0-2.9-1.8-2.9s-2 1.4-2 2.8V21h-4z"/></svg>LinkedIn</a>
   <button class="ui-btn secondary wide" type="button" id="shCopy"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>Copy post</button>
  </div>
  <p class="st8" id="shSt" aria-live="polite"></p>
  <p class="note"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" style="flex:none;margin-top:2px"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg><span>Only what's in this post is shared, and only if you post it. Your messages, code and names never leave your computer.</span></p>
 </div>
</dialog>

<script>
window.AIF_DATA = /*AIF_DATA*/null;
</script>
<script>
/* AI Fluency report v2. Draws every screen from window.AIF_DATA (af.report.v2, see
   docs/v2/report-data.md). One plain sentence and one big picture per screen, strengths
   before gaps, never the same kind of chart twice in a row. No network calls. */
(function () {
"use strict";
const D = window.AIF_DATA;
const $ = (id) => document.getElementById(id);
const app = $("app");
if (!D || D.schema !== "af.report.v2") {
  app.innerHTML = '<section class="ch"><h2>No report data yet.</h2><p class="tell">Run the AI Fluency engine to fill this page.</p></section>';
  return;
}
const COMPARE_URL = "https://feloguarin.github.io/ai-fluency/compare/";
const SITE_URL = "https://feloguarin.github.io/ai-fluency/";
const ORDER = ["say_what_you_need", "plan_first", "check_last_change", "exact_fixes", "rules", "saved_steps", "check_handoffs", "check_before_sharing"];
const H = D.habits || {};
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pct = (r) => Math.round((r || 0) * 100);
const percent = (r) => r > 0 && r < .01 ? "<1%" : r > .99 && r < 1 ? ">99%" : pct(r) + "%";
const fmt = (n) => Number(n || 0).toLocaleString("en-US");
const tens = (r) => Math.max(0, Math.min(10, Math.round((r || 0) * 10)));
// Rate in words. Under 1 in 10 says "1 in 20", not a rounded-up "1 in 10".
const inTen = (r) => {
  r = r || 0;
  if (r <= 0) return "none";
  if (r >= 0.095) return r < 1 && tens(r) === 10 ? "over 9 in 10" : `${tens(r)} in 10`;
  if (r < 0.01) return "under 1 in 100";
  const n = 1 / r;
  return `1 in ${n < 12.5 ? Math.round(n) : [15, 20, 25, 30, 40, 50, 100].reduce((a, b) => Math.abs(b - n) < Math.abs(a - n) ? b : a)}`;
};
const plural = (n, one, many) => n === 1 ? one : (many || one + "s");
const motion = !matchMedia("(prefers-reduced-motion: reduce)").matches;
if (motion && "IntersectionObserver" in window) document.documentElement.classList.add("anim");
const range = (h) => h && h.lo != null && h.hi != null ? `Likely range ${pct(h.lo)} to ${pct(h.hi)}%` : "";
const goalNote = (h) => h && h.goal != null ? `Level ${h.goal_level} goal ${pct(h.goal)}%` : "";
const joinFine = (...p) => p.filter(Boolean).join(" · ");
const name = (k) => (H[k] && H[k].name) || k;
const enough = (k) => H[k] && H[k].enough && H[k].rate != null;
const moreFor = (h) => h.goal != null && h.rate < h.goal ? Math.max(1, Math.ceil(h.goal * h.n - h.x)) : 0;

/* ---------- words for each habit ---------- */
const T = {
  exact_fixes: {
    good: "You tell the AI exactly what to fix.", grow: "Say exactly what to fix.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> times you named the problem and the fix.` + (h.goal != null && h.rate >= h.goal ? ` That's already past the Level ${h.goal_level} mark.` : ""),
    growTell: (h) => `In <b>${h.n - h.x} of ${h.n}</b> corrections the AI had to guess what was wrong. Name the thing and the change you want.`,
    head: (h) => [`Exact fixes`, `How I tell my AI exactly what to fix, ${pct(h.rate)}% of the time.`, `How I tell my AI exactly what to fix, <em>${pct(h.rate)}% of the time.</em>`],
    stat: (h) => [`${pct(h.rate)}%`, "of my fixes say exactly what to change"],
  },
  plan_first: {
    good: "Big changes often start with a plan.", grow: "Plan before big changes.",
    goodTell: (h) => `A plan appeared before editing in <b>${h.x} of ${h.n}</b> large changes. The assistant can create that plan too.`,
    growTell: (h) => `Before <b>${h.n - h.x} of ${h.n}</b> big changes, the AI started editing with no plan. Ask for a short plan first when a change touches many files.`,
    head: (h) => [`Planning`, `I plan before ${tens(h.rate)} in 10 big AI changes. Here's my report.`, `I plan before <em>${tens(h.rate)} in 10</em> big AI changes. Here's my report.`],
    stat: (h) => [`${tens(h.rate)} in 10`, "big changes planned first"],
  },
  check_last_change: {
    good: "Your workflow includes final checks.", grow: "Check the work after the AI's last change.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> coding tasks ended with a real check after the last change.`,
    growTell: (h) => `In <b>${h.n - h.x} of ${h.n}</b> coding tasks, the log showed no check after the last edit. Ask for lint and test results on the final version.`,
    head: (h) => [`Checks`, `My logs show a final check on ${pct(h.rate)}% of coding tasks.`, `I check my AI's work after <em>${pct(h.rate)}%</em> of its changes.`],
    stat: (h) => [`${pct(h.rate)}%`, "of tasks checked after the last change"],
  },
  say_what_you_need: {
    good: "You give the AI the whole job up front.", grow: "Give the AI the whole job in your first message.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> of your task briefs included a goal, a limit and how to tell it's done.`,
    growTell: (h) => (h.rate > 0 ? `Only <b>${inTen(h.rate)}</b> of your task briefs include all three parts.` : "None of your first messages give the whole job yet.") + (h.goal != null ? ` The Level ${h.goal_level} target is <b>${percent(h.goal)}</b>.` : "") + " Try stating all three parts before work starts.",
    head: (h) => [`Clear asks`, `I give my AI the whole job up front, ${pct(h.rate)}% of the time.`, `I give my AI the whole job up front, <em>${pct(h.rate)}% of the time.</em>`],
    stat: (h) => [`${pct(h.rate)}%`, "of first messages give the whole job"],
  },
  check_before_sharing: {
    good: "Checks often come before sharing.", grow: "Check before you push or publish.",
    goodTell: (h) => `<b>${tens(h.rate)} times in 10</b>, the work was checked before you pushed, published or shipped it.`,
    growTell: (h) => `<b>${h.n - h.x} of ${h.n}</b> times, work went out with no check of the final version. Run the tests right before you push.`,
    head: (h) => [`Shipping`, `I check before I ship, ${tens(h.rate)} times in 10.`, `I check before I ship, <em>${tens(h.rate)} times in 10.</em>`],
    stat: (h) => [`${tens(h.rate)} in 10`, "releases checked first"],
  },
  check_handoffs: {
    good: "Your handoffs include a review.", grow: "Check the work you hand to AI helpers.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> jobs you handed to other AI helpers came back checked.`,
    growTell: (h) => `<b>${h.n - h.x} of ${h.n}</b> jobs you handed off were never checked when they came back.`,
    head: (h) => [`Hand-offs`, `I check ${pct(h.rate)}% of the work I hand to AI.`, `I check <em>${pct(h.rate)}%</em> of the work I hand to AI.`],
    stat: (h) => [`${pct(h.rate)}%`, "of hand-offs checked"],
  },
  rules: {
    good: "You turn repeat fixes into rules.", grow: "Turn repeat fixes into saved rules.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> things you had to correct more than once became a saved rule.`,
    growTell: (h) => `You corrected the same thing again and again <b>${h.n - h.x} times</b> without saving it as a rule.`,
    head: (h) => [`Rules`, `I turn repeat fixes into rules for my AI.`, `I turn repeat fixes into <em>rules</em> for my AI.`],
    stat: (h) => [`${h.x}`, "repeat fixes saved as rules"],
  },
  saved_steps: {
    good: "You reuse saved steps.", grow: "Save jobs you repeat as steps you can rerun.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> jobs you do again and again ran from saved steps.`,
    growTell: (h) => `You typed the same kind of job by hand <b>${h.n - h.x} times</b>. Save it once and run it by name.`,
    head: (h) => [`Saved steps`, `I reuse saved steps for the jobs I repeat.`, `I reuse <em>saved steps</em> for the jobs I repeat.`],
    stat: (h) => [`${h.x}`, "repeat jobs run from saved steps"],
  },
};

/* ---------- pick what to show ---------- */
const nextMissing = ((D.level && D.level.next && D.level.next.missing) || []).filter((m) => enough(m.habit)).sort((a,b)=>a.have-b.have);
const missingKeys = nextMissing.map((m) => m.habit);
const isGood = (k) => { const h = H[k]; return h.goal != null ? h.rate >= h.goal : h.rate >= 0.5; };
const ready = ORDER.filter(enough);
let strengths = ready.filter((k) => isGood(k) && !missingKeys.includes(k)).sort((a, b) => H[b].rate - H[a].rate).slice(0, 2);
if (!strengths.length) strengths = ready.filter((k) => !missingKeys.includes(k) && H[k].rate >= 0.3).sort((a, b) => H[b].rate - H[a].rate).slice(0, 1);
let grows = [];
missingKeys.concat(ready.filter((k) => !isGood(k)).sort((a, b) => H[a].rate - H[b].rate)).forEach((k) => {
  if (!grows.includes(k) && !strengths.includes(k)) grows.push(k);
});
grows = grows.slice(0, 2);

/* ---------- charts ---------- */
const post = [];   // drawing that needs the element on the page (sizes)
const CH = {};
CH.ring = (h, id) => {
  const v = h.rate, r = 120, C = 2 * Math.PI * r;
  let goal = "";
  if (h.goal != null) {
    const ga = (h.goal * 360 - 90) * Math.PI / 180, gx = (a) => 150 + a * Math.cos(ga), gy = (a) => 150 + a * Math.sin(ga);
    goal = `<line x1="${gx(96)}" y1="${gy(96)}" x2="${gx(146)}" y2="${gy(146)}" style="stroke:var(--goal)" stroke-width="5" stroke-linecap="round"/>
 <text x="${gx(160)}" y="${gy(160) + 6}" text-anchor="${h.goal > .5 ? "end" : "start"}" style="fill:var(--goal)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="700" font-size="17">Level ${h.goal_level} · ${pct(h.goal)}%</text>`;
  }
  return `<svg class="ring" id="${id}" viewBox="-70 -10 440 330" role="img" aria-label="${h.x} of ${h.n}: ${pct(v)} percent.">
 <circle cx="150" cy="150" r="${r}" fill="none" style="stroke:var(--empty)" stroke-width="34"/>
 <circle class="arc" transform="rotate(-90 150 150)" cx="150" cy="150" r="${r}" fill="none" style="stroke:var(--you);--c:${C.toFixed(1)};--o:${(C * (1 - v)).toFixed(1)}" stroke-width="34" stroke-linecap="round" stroke-dasharray="${C.toFixed(1)}" stroke-dashoffset="${(C * (1 - v)).toFixed(1)}"/>${goal}
 <text x="150" y="162" text-anchor="middle" style="fill:var(--you)" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="66">${pct(v)}%</text>
 <text x="150" y="192" text-anchor="middle" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-size="16">${h.x} of ${h.n}</text></svg>`;
};
CH.fork = (h, id) => {
  const big = (h.detail && h.detail.big) || h.n, planned = (h.detail && h.detail.planned != null) ? h.detail.planned : h.x;
  const T0 = 40, B = 260, Hh = B - T0, x0 = 24, x1 = 170, x2 = 430, x3 = 460, hp = Math.max(8, Math.min(Hh - 14, Hh * planned / Math.max(1, big))), top2 = 18, bot2 = top2 + hp + 40, hb = Hh - hp - 6;
  const band = (ya, yb, yc, yd) => `M${x1},${ya} C${(x1 + x2) / 2},${ya} ${(x1 + x2) / 2},${yc} ${x2},${yc} L${x3},${yc} L${x3},${yd} L${x2},${yd} C${(x1 + x2) / 2},${yd} ${(x1 + x2) / 2},${yb} ${x1},${yb}Z`;
  const ly1 = Math.max(top2 + 34, top2 + hp / 2), ly2 = Math.max(bot2 + hb / 2, ly1 + 70);
  return `<svg class="fork" id="${id}" viewBox="0 0 680 310" role="img" aria-label="${big} big changes. ${planned} were planned first, ${big - planned} jumped straight in.">
 <rect x="${x0}" y="${T0}" width="${x1 - x0}" height="${Hh}" rx="14" style="fill:var(--ink)"/>
 <text x="${(x0 + x1) / 2}" y="${T0 + Hh / 2}" text-anchor="middle" style="fill:var(--bg)" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="48">${big}</text>
 <text x="${(x0 + x1) / 2}" y="${T0 + Hh / 2 + 28}" text-anchor="middle" style="fill:var(--bg)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="600" font-size="16">big changes</text>
 <g class="flow"><path d="${band(T0, T0 + hp, top2, top2 + hp)}" style="fill:var(--you)"/><path d="${band(T0 + hp + 6, B, bot2, bot2 + hb)}" style="fill:var(--empty)"/></g>
 <text x="${x3 + 16}" y="${ly1 - 4}" style="fill:var(--you)" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="46">${planned}</text>
 <text x="${x3 + 16}" y="${ly1 + 22}" style="fill:var(--ink)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="600" font-size="17">planned first</text>
 <text x="${x3 + 16}" y="${ly2 - 2}" style="fill:var(--mute)" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="30">${big - planned}</text>
 <text x="${x3 + 16}" y="${ly2 + 20}" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="600" font-size="17">jumped in</text></svg>`;
};
CH.squares = (h) => {
  let n = h.n, f = h.x, g = moreFor(h), unit = "";
  if (n > 100) { const k = n / 100; n = 100; f = Math.round(h.rate * 100); g = h.goal != null && h.rate < h.goal ? Math.round(h.goal * 100) - f : 0; unit = ` · each square is about ${Math.round(k)} tasks`; }
  const cells = Array.from({ length: n }, (_, i) => i < f ? `<i class="f" style="--d:${i}"></i>` : i < f + g ? '<i class="gl"></i>' : "<i></i>").join("");
  const leg = `<span><i class="a"></i>Checked · ${h.x}</span>` + (g ? `<span><i class="g"></i>${moreFor(h)} more to meet this target at the same sample size</span>` : "") + `<span><i class="e"></i>No check recorded</span>`;
  const d = h.detail || {}, kinds = d.kinds || {};
  const counts = `<div class="counts"><h3>What counts as a check</h3><ul><li class="ok">Ran the tests</li><li class="ok">Opened the page or app</li><li class="ok">Ran it and read the output</li><li class="no">Only re-read the code</li></ul></div>`;
  const outcome = d.passed != null ? `${d.passed} passed · ${d.failed || 0} failed · ${d.unknown || 0} unclear` : "";
  // Asking for a check is good, but only a check that really ran counts.
  const asked = h.x && d.prompted != null ? `${d.prompted} of ${h.x} checked tasks showed an earlier request to verify. No request detected in ${h.x-d.prompted}. Standing instructions may be missing.` : "";
  return { html: `<div class="sq" role="img" aria-label="${h.x} of ${h.n} checked">${cells}</div><div class="leg">${leg}</div>${counts}`, fine: joinFine(outcome, asked, unit.replace(/^ · /, "")) };
};
CH.msgs = (h) => {
  const p = (h.detail && h.detail.parts) || null, b = (h.detail && h.detail.briefs) || h.n;
  const share = p ? ` · in your first messages: the goal ${pct(p.goal / b)}%, a limit ${pct(p.limit / b)}%, done when ${pct(p.done / b)}%` : "";
  return { html: `<div class="msgs">
  <figure class="msg"><figcaption><b>What a short ask looks like</b><span>1 of 3 parts</span></figcaption>
   <div class="bubble"><mark class="m1">Fix the login page.</mark></div>
   <ul class="parts"><li class="ok m1">The goal</li><li class="no">A limit</li><li class="no">Done when</li></ul></figure>
  <figure class="msg good"><figcaption><b>What the whole job looks like</b><span>3 of 3 parts</span></figcaption>
   <div class="bubble"><mark class="m1">Fix the login button on phones.</mark> <mark class="m2">Don't change the design.</mark> <mark class="m3">Done when I can log in on my iPhone.</mark></div>
   <ul class="parts"><li class="ok m1">The goal</li><li class="ok m2">A limit</li><li class="ok m3">Done when</li></ul></figure>
 </div>`, fine: "Examples are made up" + share };
};
const BUBBLE = '<svg viewBox="0 0 24 24"><path d="M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-8l-5 4v-4H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z"/></svg>';
// Ten bubbles. A rate under 1 in 10 lights part of the first bubble instead of a whole one.
const bubbles = (r, cls) => {
  const on = r >= 0.095 ? tens(r) : 0;
  const part = !on && r > 0;
  return `<div class="bs${cls ? " " + cls : ""}" role="img" aria-label="${inTen(r)}">${Array.from({ length: 10 }, (_, i) => `<span class="${i < on ? "on" : part && i === 0 ? "part" : ""}">${BUBBLE}</span>`).join("")}</div>`;
};
CH.bubbles = (h) => {
  let rows = `<div class="br"><span>You</span>${bubbles(h.rate || 0)}<b>${inTen(h.rate)}</b></div>`;
  if (h.goal != null) rows += `<div class="br"><span>Level ${h.goal_level}</span>${bubbles(h.goal, "goal")}<b>${inTen(h.goal)}</b></div>`;
  return { html: `<div class="bub">${rows}</div>`, fine: "" };
};
CH.bars = (h) => {
  let rows = `<div><div class="bl"><span>You</span><b>${pct(h.rate)}%<small>${h.x} of ${h.n}</small></b></div><div class="bt"><i style="width:${pct(h.rate)}%"></i></div></div>`;
  if (h.goal != null) rows += `<div><div class="bl"><span>Level ${h.goal_level} goal</span><b>${pct(h.goal)}%</b></div><div class="bt"><i class="lo" style="width:${pct(h.goal)}%"></i></div></div>`;
  return { html: `<div class="bars">${rows}</div>`, fine: "" };
};
const CHART_FOR = { exact_fixes: "ring", plan_first: "fork", check_last_change: "squares", say_what_you_need: "msgs", check_before_sharing: "bubbles", check_handoffs: "bars", rules: "bars", saved_steps: "bars" };

/* ---------- screens ---------- */
const sec = (o) => `<section class="ch${o.cls ? " " + o.cls : ""}" id="${o.id}">
 <div class="n">${o.n}</div>
 ${o.h1 ? `<h1>${o.h1}</h1>` : `<h2>${o.title}</h2>`}
 ${o.lead ? `<p class="tell">${o.lead}</p>` : ""}
 ${o.viz ? `<div class="viz">${o.viz}</div>` : ""}
 ${o.tell ? `<p class="tell">${o.tell}</p>` : ""}
 ${o.extra || ""}
 ${o.fine ? `<p class="fine">${esc(o.fine)}</p>` : ""}
</section>`;
const SHARE_BTN = D.example ? `<a class="ui-btn glass" href="${SITE_URL}#start">Make my report ↗</a>` : `<button class="ui-btn glass sh-open" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 3v12M7 8l5-5 5 5M5 13v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6"/></svg>Share my report</button>`;

if (!D.data.sessions) {
  app.innerHTML = '<section class="ch hero"><h1>No sessions found.</h1><p class="tell">Choose a folder containing conversations from a supported AI tool and run the report again.</p></section>';
  return;
}
const S = [];
// 0. level
{
  const L = D.level || { value: 1, names: ["Starting", "Developing", "Proficient", "Advanced", "Expert"] };
  const names = L.names || ["Starting", "Developing", "Proficient", "Advanced", "Expert"];
  const v = L.value || 1, nx = L.next;
  const stairs = names.map((nm, i) => {
    const lv = i + 1, cls = lv < v ? "done" : lv === v ? "me" : nx && lv === nx.value ? "next" : "";
    return `<div class="st ${cls}" style="height:${20 * lv}%">${lv === v ? '<span class="you">You</span>' : ""}${lv}</div>`;
  }).join("");
  const best = strengths[0], gap = nextMissing[0]?.habit;
  let lead = best ? T[best].good : "Your logs show how you work with AI.";
  if (best === "exact_fixes" && gap === "say_what_you_need") {
    lead = `You gave specific feedback in <b>${H[best].x} of ${H[best].n}</b> corrections. Bring that detail to your opening requests.`;
  } else if (gap) lead += " Next step. " + T[gap].grow;
  else if (nx) lead += " We need more examples to place you higher.";
  else lead += " You’ve reached the highest level.";
  const need = nx && nextMissing.length ? `<ul class="need">${nextMissing.map((m) => `<li><b>${esc(name(m.habit))}</b><span>${percent(m.have)} → ${m.need ? percent(m.need) : "Once"}</span></li>`).join("")}</ul>` : "";
  S.push(`<section class="ch hero" id="c0">
 <div class="n">${D.example ? "Example · Synthetic data" : "Your AI report"} · ${fmt(D.data.sessions)} ${plural(D.data.sessions, "session")} · ${(D.data.tools || []).length} ${plural((D.data.tools || []).length, "tool")}</div>
 <h1>${!ready.length ? "Your first AI report." : L.at_least ? `You're at <em>Level ${v}</em> or higher.` : `You're at <em>Level ${v}</em> of 5.`}</h1>
 <p class="tell">${lead}</p>
 ${ready.length ? `<div class="viz"><div class="stairs" aria-label="Five levels. You are on level ${v}.">${stairs}</div>
  <div class="stl">${names.map((n) => `<span>${esc(n)}</span>`).join("")}</div></div>` : ""}
 ${need}
 <p class="fine">Levels are experimental. They reflect recorded habits, including actions your AI took. <a href="#foot">How levels work</a></p>
 <p class="shr">${SHARE_BTN}</p>
</section>`);
}
// U. what you use AI for
const U = D.uses || {};
const FAM = { software: ["#00463c", "#fff", "to build software"], research: ["#d4f57a", "#142510", "for research"], ideas_design: ["#9fd8c7", "#0f2a24", "to design and find ideas"], learning: ["#f1e3bd", "#2b2410", "to learn"], operations: ["#b9defc", "#0d2333", "to automate work"], customers: ["#ffc2b0", "#3a1408", "for customer work"] };
if (U.show && U.families && U.families.length) {
  const fams = U.families.filter((f) => f.uses && f.uses.some((u) => u.n > 0));
  const allUses = fams.flatMap((f) => f.uses).filter((u) => u.n > 0).sort((a, b) => b.n - a.n);
  const tied = allUses[0].n === allUses[1]?.n;
  const topUse = esc(allUses[0].short || allUses[0].name);
  S.push(sec({ id: "cu", n: "What you use AI for", title: tied ? "Here’s your mix of work." : `Your top use is ${esc(allUses[0].name.toLowerCase())}.`,
    viz: `<div class="tmap" id="tmap" role="img" aria-label="Your conversations by use case. ${esc(allUses.map((u) => u.name + " " + u.n).join(", "))}."></div><div class="leg" id="tleg"></div>`,
    tell: tied ? "Several uses share the lead. Bigger boxes mean more conversations." : `<b>${topUse}</b> came up in <b>${allUses[0].n} of ${U.classified}</b> classified conversations.`,
    extra: `<details class="use-list"><summary>All uses and counts</summary>${allUses.map(u=>`<p>${esc(u.name)} <b>${u.n}</b></p>`).join("")}</details>`,
    fine: `${fmt(U.classified)} of your ${fmt(U.total)} conversations had a clear use · the other ${fmt(U.total - U.classified)} aren't shown · beta` }));
  post.push(() => {
    drawTreemap(fams);
    if (window.ResizeObserver) new ResizeObserver(()=>drawTreemap(fams)).observe($("tmap"));
  });
}
// Each tool opens its own breakdown. Model rows use only that tool's conversations.
const leader = group => group.show && group.uses[0]?.n > (group.uses[1]?.n || 0) ? group.uses[0] : null;
const toolGroups = U.by_tool || [];
const knownModels = (U.by_model || []).filter(g => g.kind === "model");
if (toolGroups.length) {
  const featured = toolGroups.filter(leader).slice(0, 2);
  const unique = featured.length === 2 && leader(featured[0]).key !== leader(featured[1]).key;
  const title = unique ? "Different tools, different jobs." : "What you ask each tool to do.";
  S.push(sec({id:"team", cls:"team", n:"Your AI team", title,
    viz:`<div class="switch" id="switch"><button aria-pressed="true">Tools</button>${knownModels.length ? '<button aria-pressed="false">Models</button>' : ""}</div>
      <div id="lineup"></div><div id="breakdown" aria-live="polite"></div>`,
    fine:`Percentages use classified conversations. A top use needs 10 conversations, 60% classified and a clear leader. ${fmt(U.models_recorded.model)} of ${fmt(U.total)} conversations identify one known model.`}));
  post.push(() => {
    const tabs = [...$("switch").children];
    function render(groups) {
      $("lineup").innerHTML = groups.map((g,i) => {
        const top = leader(g);
        const share = top ? pct(top.n/g.classified) : 0;
        return `<button class="player" aria-expanded="false" aria-controls="breakdown">
          <strong>${esc(g.name)}</strong>
          <span class="orbit" style="--share:${share}%;--paint:${["#d4f57a","#9fd8c7","#b9defc","#ffd2a6","#ffc2b0"][i%5]}">
           <b>${top ? percent(top.n / g.classified) : "—"}</b></span>
          <b>${top ? esc(top.name) : g.show ? "Shared lead" : "No clear lead"}</b>
          <small>${top ? `${top.n} of ${g.classified} classified` : `${g.classified} of ${g.total} classified`}</small>
          <span class="more-label">See uses +</span></button>`;
      }).join("");
      const buttons = [...$("lineup").children];
      $("breakdown").innerHTML = "";
      buttons.forEach((button,i) => button.onclick = () => {
        const opening = button.getAttribute("aria-expanded") !== "true";
        buttons.forEach((b,j) => {
          b.setAttribute("aria-expanded", opening && i === j);
          b.querySelector(".more-label").textContent = opening && i === j ? "Close −" : "See uses +";
        });
        const group = groups[i];
        if (!opening) { $("breakdown").innerHTML = ""; return; }
        const modelRows = (group.models || []).map(m => {
          const top = leader(m);
          return `<p><strong>${esc(m.name)}</strong> · ${top ? esc(top.name)+" · "+top.n+" of "+m.classified+" classified" : fmt(m.total)+" conversations"}</p>`;
        }).join("");
        $("breakdown").innerHTML = `<h3>${esc(group.name)} · ${fmt(group.total)} conversations</h3>
          ${group.uses.map(u=>`<div class="use-row"><span>${esc(u.name)}</span><i style="--share:${100*u.n/group.total}%"></i><b>${fmt(u.n)}</b></div>`).join("")}
          <p>${fmt(group.total-group.classified)} unclear</p>${modelRows}`;
        $("breakdown").scrollIntoView({block:"nearest"});
      });
    }
    tabs.forEach((tab,i) => tab.onclick = () => {
      tabs.forEach(t=>t.setAttribute("aria-pressed",t===tab));
      render(i ? knownModels : toolGroups);
    });
    render(toolGroups);
  });
}

// habits: strengths, then where to grow
const habitScreen = (k, i, kind) => {
  const h = H[k], t = T[k], chart = CHART_FOR[k], id = "h-" + k;
  const c = CH[chart](h, id + "-v");
  const html = typeof c === "string" ? c : c.html, cf = typeof c === "string" ? "" : c.fine;
  return sec({ id, n: kind === "good" ? `What you do well · ${i + 1}` : `Where you can grow · ${i + 1}`,
    title: kind === "good" ? t.good : t.grow, viz: html, tell: kind === "good" ? t.goodTell(h) : t.growTell(h),
    fine: joinFine(h.d4, cf, kind === "grow" ? `${h.x} of ${h.n}` : "", range(h), kind === "grow" ? goalNote(h) : "") });
};
strengths.forEach((k, i) => S.push(habitScreen(k, i, "good")));
grows.forEach((k, i) => S.push(habitScreen(k, i, "grow")));
if (!ready.length) {
  S.push(sec({ id: "few", n: "Not enough yet", title: "We need a few more tasks to judge your habits.",
    tell: "Each habit needs at least 20 examples before it counts. Keep working with your AI tools and run this again in a week or two." }));
}
// runs
const R = D.runs;
if (R && R.longest) {
  const uc = R.unattended_checked || 0, un = R.unattended || 0;
  let tell = `Typically, AI took <b>${fmt(R.usual)} steps</b> between requests.`;
  if (un >= 5) tell += ` Of ${fmt(un)} background runs, ${fmt(uc)} ended with a recorded check.`;
  S.push(sec({ id: "c5", n: "How you work", title: `Your longest run took ${fmt(R.longest)} steps.`,
    viz: `<svg class="trail" id="trail" role="img" aria-label="How many steps the AI takes before you step in: usually ${R.usual}. One run in 10 goes past ${R.p90}. Your longest run was ${R.longest} steps."></svg>`,
    tell, fine: "A step is one action, like running a command or editing a file." }));
  post.push(drawTrail);
}
// do this next
const KIND = { rule: "A standing instruction", automatic_check: "An automatic check", saved_steps: "A reusable skill", project_note: "A note every AI tool reads" };
const FALLBACK = {
  check_last_change: { kind: "automatic_check", title: "Make your AI run your tests after every change.", where: "This project", evidence: "", why: "", prompt: "Set this project up so that after your last change you always run the tests and show me the result. Add it to this project's notes for every AI tool (CLAUDE.md and AGENTS.md) and add a hook that runs the tests when you finish." },
  say_what_you_need: { kind: "saved_steps", title: "A /brief command that asks for the whole job.", where: "All projects", evidence: "", why: "", prompt: "Create a reusable /brief skill I can run in any project. It asks me three questions before any work starts: what I want, what must not change, and how we'll know it's done. Then it writes those three lines at the top of the task. Save it in my user skills folder and show me how to run it." },
};
const setup = (D.setup || []).slice();
if (!setup.length) { const g = grows.find((k) => FALLBACK[k]); if (g) setup.push(Object.assign({ why: T[g].growTell(H[g]).replace(/<[^>]+>/g, "") }, FALLBACK[g])); }
if (setup.length) {
  const lead = setup[0];
  const more = setup.slice(1).map((m, i) => `<details class="mi"><summary><span><b>${esc(m.title)}</b><em>${esc(KIND[m.kind] || m.where)}</em></span><span class="ev">${esc(m.evidence)}</span></summary><div class="mb"><p>${esc(m.why)}</p><div class="ask"><span>Copy this to your AI</span><div>${esc(m.prompt)}</div><button class="cp cpm" type="button" data-i="${i + 1}">Copy</button></div></div></details>`).join("");
  S.push(`<section class="ch" id="setup">
 <div class="n">Repeated patterns</div>
 <h2>What could you set up once?</h2>
 <div class="viz">
  <div class="act">
   <h3>${esc(lead.title)}</h3>
   <div class="scope"><span>${esc(KIND[lead.kind] || "Set-up")}</span><span>Saved in: ${esc(lead.where)}</span></div>
   <div class="why">${esc(lead.why)}${lead.evidence ? ` <b>${esc(lead.evidence)}</b>` : ""}</div>
   <div class="ask"><span>Copy this to your AI</span><div>${esc(lead.prompt)}</div><button class="cp cpm" type="button" data-i="0">Copy</button></div>
  </div>
  ${more ? `<div class="more"><h3>Also worth setting up, once</h3>${more}</div>` : ""}
 </div>
 <p class="fine">Read each prompt before copying it. It can include details from your work. Ask your assistant to show the changes before saving.</p>
</section>`);
}
// summary flower
S.push(sec({ id: "c7", n: "Summary", title: "All 8 habits at a glance.",
  viz: `<div class="rose" id="rose" role="img" aria-label="${esc(ORDER.map((k) => name(k) + (enough(k) ? " " + pct(H[k].rate) + " percent" : " not enough yet")).join(", "))}"></div>
  <div class="leg"><span><i class="y" style="border-radius:4px"></i>you</span><span><i style="width:16px;height:4px;border-radius:2px;background:var(--goal)"></i>next level goal</span><span><i style="border:1.5px dashed var(--mute);background:transparent"></i>not enough yet</span></div>`,
  tell: "A longer petal means you do it more often." }));
post.push(()=>{ drawRose(); if (window.ResizeObserver) new ResizeObserver(drawRose).observe($("rose")); });
// change over time (from the dated summaries kept on this computer)
const HIST = (D.history || []).filter((h) => h && h.date && h.habits && h.scoring_version === D.scoring_version);
if (HIST.length >= 2) {
  const first = HIST[HIST.length - 2], last = HIST[HIST.length - 1];
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const day = (d) => { const [y, m, dd] = String(d).split("-").map(Number); return m ? `${MON[m - 1]} ${dd}${y !== +String(last.date).slice(0, 4) ? ", " + y : ""}` : esc(d); };
  const rate = (e, k) => e.habits[k] && e.habits[k].rate != null ? e.habits[k].rate : null;
  const rows = ORDER.filter((k) => rate(first, k) != null && rate(last, k) != null)
    .map((k) => ({ k, a: rate(first, k), b: rate(last, k), d: rate(last, k) - rate(first, k) }));
  const up = rows.filter((r) => r.d >= 0.05).sort((x, y) => y.d - x.d), down = rows.filter((r) => r.d <= -0.05).sort((x, y) => x.d - y.d);
  const since = day(first.date);
  const lv0 = first.level, lv1 = last.level;
  const title = lv0 && lv1 && lv1 > lv0 ? `You went up from Level ${lv0} to Level ${lv1} since ${since}.`
    : lv0 && lv1 && lv1 < lv0 ? `You moved from Level ${lv0} to Level ${lv1} since ${since}.`
    : `Here's how you've changed since ${since}.`;
  let tell = up.length ? `Your biggest step: <b>${esc(name(up[0].k).toLowerCase())}</b>, from ${pct(up[0].a)}% to ${pct(up[0].b)}%.` : rows.length ? "Your habits look about the same as before." : "";
  if (down.length) tell += ` Watch <b>${esc(name(down[0].k).toLowerCase())}</b>: it went from ${pct(down[0].a)}% to ${pct(down[0].b)}%.`;
  const W = 680, L0 = 200, R0 = 640, RH = 44, x = (r) => L0 + (R0 - L0) * r;
  const svg = rows.length ? `<svg class="change" viewBox="0 0 ${W} ${rows.length * RH + 34}" role="img" aria-label="${esc(rows.map((r) => `${name(r.k)}: ${pct(r.a)}% then, ${pct(r.b)}% now`).join(". "))}.">
 ${rows.map((r, i) => { const y = 24 + i * RH + RH / 2; return `<text x="${L0 - 16}" y="${y + 5}" text-anchor="end" style="fill:var(--ink, currentColor)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-size="15">${esc(name(r.k))}</text>
 <line x1="${L0}" y1="${y}" x2="${R0}" y2="${y}" style="stroke:var(--empty)" stroke-width="6" stroke-linecap="round"/>
 <line x1="${x(r.a)}" y1="${y}" x2="${x(r.b)}" y2="${y}" style="stroke:var(--you)" stroke-width="6" stroke-linecap="round" opacity=".45"/>
 <circle cx="${x(r.a)}" cy="${y}" r="7" style="fill:var(--bg, #fff);stroke:var(--mute)" stroke-width="2.5"/>
 <circle cx="${x(r.b)}" cy="${y}" r="9" style="fill:var(--you)"/>`; }).join("\n ")}
 <text x="${L0}" y="14" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-size="13">0%</text>
 <text x="${R0}" y="14" text-anchor="end" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-size="13">100%</text></svg>
 <div class="leg"><span><i style="background:transparent;border:2.5px solid var(--mute);border-radius:50%"></i>${since}</span><span><i class="y" style="border-radius:50%"></i>now</span></div>` : "";
  S.push(sec({ id: "hist", n: "Over time", title, viz: svg, tell: tell || "Keep running your report. Habits show up here once each has enough examples on two different days.",
    fine: `Compared with the previous report · sessions can overlap · saved only on this computer, never sent` }));
}
// Do not compare a missing check with a failed one. Only known results enter the two rates.
const comparisons = (D.comparisons || []).filter(row=>row.show);
if (comparisons.length) {
  const comparisonView = row => {
    const brief = row.habit === "say_what_you_need";
    const labels = brief ? ["All three parts", "Missing a part"] : ["Plan recorded", "No plan recorded"];
    const groups = [row.with, row.without];
    const n = g => g.passed + g.failed;
    const rates = groups.map(g=>g.passed/n(g));
    const title = brief ? "How often did final checks pass?" : "How often did big changes pass checks?";
    const excluded = key => groups.reduce((sum,g)=>sum+g[key],0);
    const delta = pct(rates[0])-pct(rates[1]);
    const result = delta ? `The pass rate was <b>${Math.abs(delta)} percentage ${plural(Math.abs(delta),"point")} ${delta>0?"higher":"lower"}</b> ${brief?"when the opening request included a goal, a limit and a finish line":"when a plan came before a large edit"}.` : "The two pass rates were the same after rounding.";
    return `<h2>${title}</h2><div class="compare-bars">${groups.map((g,i)=>`
       <div><strong>${percent(rates[i])}</strong><div class="pillar"><i style="height:${rates[i]*100}%"></i></div>
       <b>${labels[i]}</b><small>${g.passed} of ${n(g)} passed</small></div>`).join("")}</div>
       <p class="tell">${result}</p>
       <p class="fine">${excluded("unchecked")} tasks without a final check and ${excluded("unknown")} with unclear results are excluded. Task difficulty and check types may differ. This comparison can’t tell us why.</p>`;
  };
  S.push(`<section class="ch outcome" id="personal"><div class="n">Your own results</div>
    ${comparisons.length>1?'<div class="switch"><button aria-pressed="true">Opening request</button><button aria-pressed="false">Planning</button></div>':""}
    <div id="comparison" aria-live="polite">${comparisonView(comparisons[0])}</div></section>`);
  post.push(()=>{
    const tabs = [...$("personal").querySelectorAll("button")];
    tabs.forEach((t,i)=>t.onclick=()=>{
      tabs.forEach(b=>b.setAttribute("aria-pressed",b===t));
      $("comparison").innerHTML=comparisonView(comparisons[i]);
    });
  });
} else if (ready.length) {
  const best = strengths[0], next = nextMissing[0]?.habit;
  const keys = [...new Set([best,next,...ready].filter(Boolean))].slice(0,3);
  S.push(sec({id:"personal",n:"Your starting point", title:"Here’s what you can track today.",
    viz:`<div class="rc">${keys.map(k=>`<div class="rr"><span>${esc(name(k))}</span><div class="rt"><i style="width:${H[k].rate*100}%"></i></div><b>${percent(H[k].rate)}</b></div>`).join("")}</div>`,
    fine:"To compare pass rates with and without a complete opening request or plan, each group needs 10 known results across at least three sessions."}));
}
const challenge = nextMissing[0]?.habit || grows[0];
if (challenge) {
  const prompts = {
    say_what_you_need:"My goal is ___. Keep ___ unchanged. We’re done when ___. Show how you verified it.",
    plan_first:"Before editing, list the files involved, the risks and how to test the change. Wait for my review.",
    check_last_change:"After the last edit, run the project’s existing lint and test commands. Rerun them if anything changes. Show what passed, failed or couldn’t run.",
    exact_fixes:"The problem is ___. Change ___ to ___. Check it by ___.",
    rules:"Draft a project rule for this repeated correction. Show one good and one bad example before saving.",
    saved_steps:"Turn this task into a reusable skill with inputs, steps, expected output and a test case.",
    check_handoffs:"Review the returned work against my brief. Show evidence for each requirement and flag gaps.",
    check_before_sharing:"Run the project checks on the final version before publishing. Stop if any fail and show the results."
  };
  const h=H[challenge], recent=h.recent;
  const previous = HIST[HIST.length-2]?.recent?.[challenge];
  const lastFive = recent?.n===5 ? `<b>${recent.x} of your last 5</b> clear cases showed this habit.` : "";
  const followup = Number.isInteger(previous) && lastFive
    ? ` At your previous report it was ${previous} of 5. These groups may overlap.`
    : " Run the report again after five more examples.";
  const bridge=challenge==="say_what_you_need" && strengths.includes("exact_fixes");
  S.push(sec({id:"challenge", n:"Your next five tasks",title:bridge?"Bring your best feedback to the start.":T[challenge].grow,
    lead:bridge?`You named the fix in <b>${H.exact_fixes.x} of ${H.exact_fixes.n}</b> corrections. Try giving that much detail before the work begins.`:"Try this prompt on the next five tasks where it applies.",
    viz:`<div class="ask practice"><span>Copy this to your AI</span><div>${esc(prompts[challenge])}</div><button class="cp" id="practice-copy">Copy prompt</button></div>`,
    tell:lastFive+followup,
    fine:joinFine(name(challenge),percent(h.rate)+" overall",goalNote(h))}));
  post.push(()=>$("practice-copy").onclick=e=>copy(prompts[challenge],e.currentTarget));
}

// compare
S.push(`<section class="ch cta" id="c8">
 <div class="n">Next</div>
 <h2>How do your habits compare?</h2>
 <div class="viz"><svg class="world" viewBox="0 0 420 120" aria-hidden="true" id="crowd"></svg></div>
 <p class="tell">See your own patterns first. Community counts appear after a month closes with at least 25 contributors using the same rules. Small groups stay hidden.</p>
 <p class="shr">${D.example ? '<a class="btn" href="../compare/">Preview Compare</a>' : ready.length ? '<button class="btn" id="cmpBtn" type="button">Compare with others</button>' : ""}${SHARE_BTN}</p>
</section>`);

app.innerHTML = S.join("\n");

/* ---------- footer: how we counted ---------- */
{
  const d = D.data || {}, few = ORDER.filter((k) => H[k] && !H[k].enough);
  const toolRows = (D.tools || []).map((t) => `<tr><td>${esc(t.name)}</td><td>${fmt(t.messages)}</td><td>${(t.habits || []).length} of 8</td></tr>`).join("");
  const crit = ((D.level && D.level.criteria) || []).map((c) => `<li><b>${c.level}</b><span>${esc(c.text)}</span></li>`).join("");
  $("foot").innerHTML = `<details><summary>How we counted</summary><ul>
  <li>${fmt(d.messages)} messages you typed · ${fmt(d.sessions)} sessions · ${fmt(d.episodes)} tasks · ${(d.tools || []).length} AI ${plural((d.tools || []).length, "tool")}${d.first_day ? ` · ${esc(d.first_day)} to ${esc(d.last_day)}` : ""}.</li>
  <li>The level uses task evidence, including linked briefs and assistant actions. “Likely range” is a 90% statistical interval. Missing logs and detection errors can affect it.</li>
  <li>A habit counts toward your level once it has 20 examples and we could judge at least 8 in 10 of them.${few.length ? " Not there yet: " + few.map((k) => `${esc(name(k))} (${H[k].x} of ${H[k].n})`).join(", ") + "." : ""}</li>
  <li>Re-reading code never counts as a check. Running tests, a build, the app or the page does.</li>
  <li>Nothing in this report left your computer. It was made on ${esc(D.generated)} with scoring version ${esc(D.scoring_version)}.</li>
 </ul>
 ${crit ? `<h3 class="rg">How levels work (beta)</h3><ul class="crit"><li><b>1</b><span>Everyone starts here</span></li>${crit}</ul>` : ""}
 ${toolRows ? `<h3 class="rg">Where this comes from</h3><table class="tt"><thead><tr><th>Tool</th><th>Messages</th><th>Habits its logs can show</th></tr></thead><tbody>${toolRows}</tbody></table>` : ""}
 </details><p>AI Fluency is open source · <a href="${SITE_URL}" target="_blank" rel="noopener">feloguarin.github.io/ai-fluency</a></p>`;
}

/* ---------- drawings that need sizes ---------- */
function drawTreemap(F) {
  const box = $("tmap"); if (!box) return;
  const W = box.clientWidth, Hh = box.clientHeight;
  const worst = (row, w) => { const s = row.reduce((a, b) => a + b.a, 0), mx = Math.max(...row.map((r) => r.a)), mn = Math.min(...row.map((r) => r.a)); return Math.max(w * w * mx / (s * s), s * s / (w * w * mn)); };
  const squarify = (items, x, y, w, h) => {
    const out = []; let rest = items.slice();
    while (rest.length) {
      const side = Math.min(w, h); let row = [rest[0]], i = 1;
      while (i < rest.length && worst(row.concat(rest[i]), side) <= worst(row, side)) { row.push(rest[i]); i++; }
      const s = row.reduce((a, b) => a + b.a, 0);
      if (w >= h) { const cw = s / h; let cy = y; row.forEach((r) => { const rh = r.a / cw; out.push(Object.assign({}, r, { x, y: cy, w: cw, h: rh })); cy += rh; }); x += cw; w -= cw; }
      else { const rh = s / w; let cx = x; row.forEach((r) => { const cw2 = r.a / rh; out.push(Object.assign({}, r, { x: cx, y, w: cw2, h: rh })); cx += cw2; }); y += rh; h -= rh; }
      rest = rest.slice(i);
    }
    return out;
  };
  const sum = (f) => f.uses.reduce((b, u) => b + u.n, 0);
  const tot = F.reduce((a, f) => a + sum(f), 0) || 1, k = W * Hh / tot;
  const fams = squarify(F.map((f) => ({ f, a: sum(f) * k })).filter((x) => x.a > 0).sort((a, b) => b.a - a.a), 0, 0, W, Hh);
  const fit = (txt, w, px) => txt.length * px * .52 + 16 <= w;
  const lab = (t) => { const big = t.w > 118 && t.h > 64, px = big ? 14 : 12; if (big && (fit(t.u.name, t.w, px) || t.h > 90)) return `<b>${esc(t.u.name)}</b>`; return fit(t.u.short || t.u.name, t.w, 12) ? `<b>${esc(t.u.short || t.u.name)}</b>` : "<b></b>"; };
  let html = "", d = 0;
  fams.forEach((fr) => {
    const c = FAM[fr.f.key] || ["#9fd8c7", "#0f2a24"];
    squarify(fr.f.uses.filter((u) => u.n > 0).map((u) => ({ u, a: u.n * k })).sort((a, b) => b.a - a.a), fr.x, fr.y, fr.w, fr.h).forEach((t) => {
      const big = t.w > 118 && t.h > 64, mid = t.w > 50 && t.h > 40;
      html += `<div class="t${big ? "" : mid ? " s" : " xs"}" title="${esc(t.u.name)}: ${t.u.n}" style="--d:${d++};left:${t.x}px;top:${t.y}px;width:${t.w}px;height:${t.h}px;background:${c[0]};color:${c[1]}">${lab(t)}<span>${t.u.n}</span></div>`;
    });
  });
  box.innerHTML = html;
  $("tleg").innerHTML = F.map((f) => `<span><i class="fm" style="background:${(FAM[f.key] || ["#9fd8c7"])[0]}"></i>${esc(f.name)}</span>`).join("");
}
function drawTrail() {
  const el = $("trail"); if (!el) return;
  const sm = el.clientWidth < 520, W = sm ? 360 : 720, r = sm ? 20 : 26, xa = sm ? 34 : 60, xb = W - xa, y0 = sm ? 64 : 104, rows = sm ? 3 : 4, Hh = y0 + (rows - 1) * 2 * r + (sm ? 70 : 112);
  el.setAttribute("viewBox", `0 0 ${W} ${Hh}`);
  let d = `M${xa},${y0}`;
  for (let i = 0; i < rows; i++) { const y = y0 + i * 2 * r, ltr = i % 2 === 0; d += ` H${ltr ? xb : xa}`; if (i < rows - 1) d += ` A${r} ${r} 0 0 ${ltr ? 1 : 0} ${ltr ? xb : xa},${y + 2 * r}`; }
  const sw = sm ? 11 : 14;
  el.innerHTML = `<path d="${d}" fill="none" style="stroke:var(--empty)" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"/><path class="run" id="run" d="${d}" fill="none" style="stroke:var(--you)" stroke-width="${sw}" stroke-linecap="round"/>`;
  const run = $("run"), L = run.getTotalLength(), top = Math.max(1, R.longest), at = (n) => run.getPointAtLength(L * Math.min(1, n / top));
  run.style.setProperty("--L", L.toFixed(0)); run.setAttribute("stroke-dasharray", L.toFixed(0));
  const fs = sm ? 28 : 40;
  const mk = (n, t, cap, anchor, dy, big) => { const p = at(n), x = anchor === "end" ? p.x + (sm ? 12 : 20) : anchor === "start" ? p.x - (sm ? 12 : 20) : p.x;
    return `<g class="mk" style="--t:${t}s"><circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${(big ? 15 : 11) * (sm ? .8 : 1)}" style="fill:var(--bg);stroke:var(${big ? "--goal" : "--ink"})" stroke-width="${sm ? 4 : 5}"/>
  <text x="${x.toFixed(1)}" y="${(p.y + dy).toFixed(1)}" text-anchor="${anchor}" style="fill:var(${big ? "--goal" : "--ink"})" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="${fs}">${n}</text>` + (sm ? "" : `
  <text x="${x.toFixed(1)}" y="${(p.y + dy + 26).toFixed(1)}" text-anchor="${anchor}" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="600" font-size="20">${cap}</text>`) + `</g>`; };
  let marks = "", keys = [];
  if (R.usual && R.usual < R.longest) { marks += mk(R.usual, .5, "steps on a usual run", "start", sm ? -22 : -60); keys.push(`<li><b>${R.usual}</b> steps on a usual run</li>`); }
  if (R.p90 && R.p90 > R.usual && R.p90 < R.longest * 0.85) { marks += mk(R.p90, 1, "1 run in 10 goes this far", "end", sm ? -22 : -60); keys.push(`<li><b>${R.p90}</b> 1 run in 10 goes this far</li>`); }
  marks += mk(R.longest, 2.6, "steps: your longest run", "start", sm ? 46 : 66, true); keys.push(`<li class="lo"><b>${R.longest}</b> your longest run</li>`);
  el.innerHTML += marks;
  if (sm) el.insertAdjacentHTML("afterend", `<ul class="tkey">${keys.join("")}</ul>`);
}
function drawRose() {
  const box = $("rose"); if (!box) return;
  const sm = box.clientWidth < 520; box.classList.toggle("sm", sm);
  const Rr = sm ? 18 : 29, ri = sm ? 2 : 3, step = Math.PI * 2 / 8, gap = .05, P = (r, a) => `${(r * Math.sin(a)).toFixed(2)},${(-r * Math.cos(a)).toFixed(2)}`;
  const wedge = (r, a0, a1) => `M${P(ri, a0)} L${P(r, a0)} A${r} ${r} 0 0 1 ${P(r, a1)} L${P(ri, a1)} A${ri} ${ri} 0 0 0 ${P(ri, a0)}Z`;
  let svg = "", lab = "";
  ORDER.forEach((k, i) => {
    const h = H[k] || {}, ok = enough(k), a0 = i * step + gap, a1 = (i + 1) * step - gap, am = (a0 + a1) / 2;
    svg += `<path d="${wedge(Rr, a0, a1)}" style="fill:${ok ? "var(--soft)" : "none"};stroke:${ok ? "none" : "var(--mute)"}" stroke-width=".35" stroke-dasharray="1.2 1"/>`;
    if (ok && h.rate > 0) { const r = ri + (Rr - ri) * Math.sqrt(h.rate); svg += `<path class="pet" style="--d:${i};fill:var(--you)" d="${wedge(r, a0, a1)}"/>`; }
    if (ok && h.goal != null) { const rg = ri + (Rr - ri) * Math.sqrt(h.goal); svg += `<path d="M${P(rg, a0)} A${rg} ${rg} 0 0 1 ${P(rg, a1)}" fill="none" style="stroke:var(--goal)" stroke-width="1" stroke-linecap="round"/>`; }
    const lr = Rr + 4, lx = 50 + lr * Math.sin(am), ly = sm ? 50 - lr * 1.5 * Math.cos(am) / 1.3 : 50 - lr * Math.cos(am), side = Math.sin(am) >= 0 ? "r" : "l";
    lab += `<div class="lab ${side}${ok ? "" : " few"}" style="left:${lx.toFixed(1)}%;top:${ly.toFixed(1)}%">${esc(name(k))}<b>${ok ? pct(h.rate) + "%" : "not enough yet" + (sm ? "" : ` · ${h.x || 0} of ${h.n || 0}`)}</b></div>`;
  });
  box.innerHTML = `<svg viewBox="-50 -50 100 100" aria-hidden="true">${svg}</svg>` + lab;
}
post.forEach((f) => { try { f(); } catch (e) { console.error(e); } });

/* crowd of dots, you in lime (decoration) */
{ let c = ""; for (let y = 0; y < 4; y++) for (let x = 0; x < 14; x++) { const me = y === 2 && x === 5; c += `<circle cx="${18 + x * 29.5}" cy="${18 + y * 28}" r="${me ? 11 : 8}" fill="${me ? "#d4f57a" : "#2f7a6b"}"/>`; } $("crowd").innerHTML = c; }

/* copy buttons */
const copy = async (t, b) => {
  try {
    await navigator.clipboard.writeText(t);
    b.textContent = "Copied";
  } catch (_) {
    window.getSelection()?.selectAllChildren(b.previousElementSibling);
    b.textContent = "Text selected. Press Ctrl+C or ⌘C.";
  }
};
app.addEventListener("click", (e) => { const b = e.target.closest(".cpm"); if (b) copy(setup[+b.dataset.i].prompt, b); });

/* progress + reveal */
const P = $("prog");
addEventListener("scroll", () => { const h = document.documentElement; P.style.width = (100 * h.scrollTop / Math.max(1, h.scrollHeight - h.clientHeight)) + "%"; }, { passive: true });
if (document.documentElement.classList.contains("anim")) {
  const io = new IntersectionObserver((es) => es.forEach((e) => { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }), { threshold: .01 });
  document.querySelectorAll(".ch").forEach((s) => io.observe(s));
}

document.querySelector('a[href="#foot"]').onclick=()=>{ $("foot").querySelector("details").open=true; };

/* share: pick a headline, edit the post, then share, post or copy */
{
  const heads = [], stats = [], bullets = [];
  strengths.concat(ready.filter((k) => !strengths.includes(k) && isGood(k))).slice(0, 3).forEach((k) => { heads.push(T[k].head(H[k])); stats.push(T[k].stat(H[k])); bullets.push(T[k].head(H[k])[1].replace(/\. Here's my report\.$/, ".")); });
  if (R && R.longest >= 50) { heads.push(["Solo runs", `My AI ran ${R.longest} steps on its own. Here's how I work with it.`, `My AI ran <em>${R.longest} steps</em> on its own. Here's how I work with it.`]); stats.push([String(R.longest), "steps my AI ran on its own"]); bullets.push(`My AI ran ${R.longest} steps on its own in one go`); }
  if (!heads.length) heads.push(["My report", "I measured how I actually work with AI. Here's my report.", "I measured how I <em>actually</em> work with AI."]);
  if (!stats.length) stats.push([fmt(D.data.messages), "messages measured"], [String((D.data.tools || []).length), "AI tools"]);
  const Sx = { eyebrow: "My AI report", tag: "From my own logs", url: SITE_URL, heads, stats: stats.slice(0, 3),
    body: "I measured how I actually work with AI, straight from my own logs:\n" + bullets.slice(0, 4).map((b) => "• " + b).join("\n"),
    cta: "Find your level in 2 minutes. Free, private, runs on your computer:", xTail: "Measured from my own AI logs. Find your level:" };
  const dlg = $("shDlg"), card = $("shCard"), pick = $("shPick"), txt = $("shText"), st = $("shSt"), prev = $("shPrev"); let cur = 0;
  const postText = (i) => `${Sx.heads[i][1]}\n\n${Sx.body}\n\n${Sx.cta} ${Sx.url}`;
  const links = () => { const head = Sx.heads[cur][1]; $("shX1").href = "https://twitter.com/intent/tweet?text=" + encodeURIComponent(head + " " + Sx.xTail) + "&url=" + encodeURIComponent(Sx.url); $("shLi").href = "https://www.linkedin.com/sharing/share-offsite/?url=" + encodeURIComponent(Sx.url); };
  const draw = (i) => { cur = i; card.innerHTML = `<div class="ey"><span>${Sx.eyebrow}</span><span>${Sx.tag}</span></div><div class="hl">${Sx.heads[i][2]}</div><div class="sts">${Sx.stats.map((x) => `<div><b>${esc(x[0])}</b><span>${esc(x[1])}</span></div>`).join("")}</div><div class="ft"><span>Find your level, free and private →</span><b>${Sx.url.replace(/^https?:\/\//, "").replace(/\/$/, "")}</b></div>`;
    [...pick.children].forEach((b, j) => b.setAttribute("aria-pressed", j === i)); txt.value = postText(i); links(); };
  pick.innerHTML = Sx.heads.map((h, i) => `<button type="button" data-i="${i}">${esc(h[0])}</button>`).join("");
  pick.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) draw(+b.dataset.i); });
  const say = (m) => { st.textContent = m; };
  const copyTxt = async () => { try { await navigator.clipboard.writeText(txt.value); return true; } catch (_) { txt.select(); return false; } };
  $("shCopy").addEventListener("click", async () => say(await copyTxt() ? "Copied. Paste it anywhere." : "Press Ctrl+C or Cmd+C to copy the selected text."));
  $("shLi").addEventListener("click", async () => { await copyTxt(); say("Your post is copied. Paste it into LinkedIn."); });
  if (navigator.share) { $("shNative").hidden = false; $("shNative").addEventListener("click", async () => { try { await navigator.share({ title: Sx.heads[cur][1], text: txt.value }); } catch (_) {} }); }
  const open = () => { say(""); draw(cur); dlg.showModal ? dlg.showModal() : dlg.setAttribute("open", ""); };
  document.querySelectorAll(".sh-open").forEach((b) => b.addEventListener("click", open));
  $("shX").addEventListener("click", () => dlg.close());
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  const fine = matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)");
  prev.addEventListener("pointermove", (e) => { if (!fine.matches) return; prev.classList.remove("idle"); const r = prev.getBoundingClientRect(), u = (e.clientX - r.left) / r.width, v = (e.clientY - r.top) / r.height;
    card.style.setProperty("--ry", ((u - .5) * 14).toFixed(2) + "deg"); card.style.setProperty("--rx", ((.5 - v) * 12).toFixed(2) + "deg"); card.style.setProperty("--mx", (u * 100).toFixed(0) + "%"); card.style.setProperty("--my", (v * 100).toFixed(0) + "%"); }, { passive: true });
  prev.addEventListener("pointerleave", () => { ["--rx", "--ry", "--mx", "--my"].forEach((p) => card.style.removeProperty(p)); prev.classList.add("idle"); });
  draw(0);
}

/* compare: show plain terms (what's shared, what isn't, what happens), then open the comparison page */
{
  const dlg = $("dlg"), agree = $("agree"), send = $("send");
  const rec = D.bench || null;
  $("cmpBtn")?.addEventListener("click", () => { dlg.showModal ? dlg.showModal() : dlg.setAttribute("open", ""); });
  agree.addEventListener("change", () => { send.disabled = !agree.checked || !rec; });
  send.addEventListener("click", () => {
    const b64 = btoa(unescape(encodeURIComponent(JSON.stringify(rec)))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    dlg.close();
    window.open(COMPARE_URL + "#r=" + b64, "_blank", "noopener");
  });
}
})();
</script>
</body>
</html>
"""
# <<< REPORT_TEMPLATE_V2


def render_report_v2(data):
    payload = json.dumps(data, ensure_ascii=False)
    payload = payload.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return REPORT_TEMPLATE_V2.replace("/*AIF_DATA*/null", payload, 1)


def main(argv=None, on_report=None):
    _configure_stdio()
    ap = argparse.ArgumentParser(description="AI Fluency v2 shows how you work with AI from logs on this machine.")
    ap.add_argument("path", nargs="?", help="transcript dir or .jsonl file (default: the source's standard location)")
    ap.add_argument("--source", default="auto", choices=["auto", "all"] + sorted(ADAPTERS),
                    help="which AI tool logs to read. Use 'all' to read every tool on this machine.")
    ap.add_argument("-o", "--out", default="ai_fluency_report.html", help="HTML output path")
    formats = ap.add_mutually_exclusive_group()
    formats.add_argument("--json", action="store_true", help="print report data as JSON")
    formats.add_argument("--json-v1", action="store_true", help="print the old scores as JSON")
    formats.add_argument("--html-v1", action="store_true", help="write the old HTML report")
    ap.add_argument("--json-out", metavar="PATH",
                    help="also save the report data (af.report.v2 JSON) to PATH while writing the report")
    ap.add_argument("--no-open", action="store_true", help="don't auto-open the report in a browser")
    ap.add_argument("--archive", default=os.environ.get("CLAUDE_INSIGHT_ARCHIVE", DEFAULT_ARCHIVE_DIR),
                    metavar="DIR",
                    help="persistent archive that preserves transcripts beyond Claude Code's "
                         "30-day cleanup so history accumulates (default ~/.claude/insight-archive; "
                         "keep it private to you — a folder shared between people mixes their data)")
    ap.add_argument("--no-archive", action="store_true",
                    help="don't copy this run's transcripts into the archive (still reads an existing one)")
    ap.add_argument("--evidence", metavar="PATH",
                    help="write the de-contaminated evidence bundle (JSON) for the two-model "
                         "analysis pipeline to PATH ('-' for stdout), then continue")
    ap.add_argument("--analysis", metavar="PATH",
                    help="merge an AI analysis (JSON from the Opus stage) into the report's skill map")
    ap.add_argument("--analysis-evidence", metavar="PATH", dest="analysis_evidence",
                    help="the evidence bundle the --analysis was produced from; its run_fingerprint "
                         "is checked against this run so a stale/foreign analysis can't be merged")
    ap.add_argument("--quiet", action="store_true",
                    help="suppress the terminal summary (the skill's internal measure pass uses this "
                         "so the score isn't surfaced before the full AI report is ready)")
    args = ap.parse_args(argv)

    if args.source == "all":
        return _run_all_sources(args, on_report=on_report)

    # Single source: named, or auto (an explicit path defaults to Claude Code's format —
    # point another format at it with an explicit --source).
    if args.source == "auto":
        adapter = ADAPTERS["claude-code"] if args.path else detect_adapter()
    else:
        adapter = ADAPTERS[args.source]

    files = adapter.discover(args.path)

    # Default mode: maintain + read the persistent archive so we can analyze more than the
    # ~30 days Claude Code keeps on disk. Skipped when an explicit path is given, or for
    # sources whose store isn't subject to that churn.
    archive_info = None
    if not args.path and adapter.archive_enabled:
        files, archive_info = _merge_archive(files, adapter, args)

    if not files:
        where = args.path or "the usual folder"
        print(f"We couldn't find any saved chats for {adapter.name} in {where}.\n"
              "To check all supported tools, run: python3 insight.py --source all", file=sys.stderr)
        return 1

    corpus = parse(files, adapter, outcomes=not args.json_v1)
    if not corpus.real_prompts and (args.json_v1 or not corpus.v2_timelines):
        print("Found transcripts but no real human-typed prompts to analyze.", file=sys.stderr)
        return 1

    if args.json and not (args.evidence or args.analysis):
        print(json.dumps(build_report_data_v2(corpus, adapter.name), indent=2))
        return 0
    caps = getattr(adapter, "capabilities_observed", None)
    caps = caps(corpus) if caps else adapter.capabilities
    result = analyze(corpus, caps)
    cards, strength = build_action_plan(corpus, result)

    if args.evidence:
        bundle = build_evidence(corpus, result, cards, archive_info,
                                source=adapter.name, capabilities=caps)
        text = json.dumps(bundle, indent=2)
        if args.evidence == "-":
            print(text)
        else:
            ep = os.path.abspath(args.evidence)
            os.makedirs(os.path.dirname(ep) or ".", exist_ok=True)
            with open(ep, "w", encoding="utf-8") as f:
                f.write(text)
            if not args.quiet:
                print(f"  Evidence: {ep}", file=sys.stderr)

    analysis, analysis_note, rc = _load_analysis(
        args, result.get("fingerprint"), corpus=corpus, source=adapter.name
    )
    if rc:
        return rc

    if args.json:
        print(json.dumps(build_report_data_v2(corpus, adapter.name), indent=2))
        return 0
    if args.json_v1:
        payload = {
            "source": adapter.name,
            "not_measurable": result["na_dims"],
            "overall": result["overall"], "overall_raw": result["overall_raw"],
            "band": result["band"], "archetype": result["archetype"]["label"],
            "dimensions_raw": result["raw"], "dimensions_adjusted": result["shrunk"],
            "confidence": result["conf"], "detail": result["detail"],
            "data_ingested": {
                "files": corpus.files, "projects": len(corpus.projects),
                "bytes": corpus.total_bytes, "user_records": corpus.user_records,
                "real_prompts": len(corpus.real_prompts), "filtered": dict(corpus.filtered),
                "active_hours": round(corpus.active_seconds / 3600, 1),
                "prompt_distribution": result["dist"],
                "archive": archive_info,
            },
        }
        print(json.dumps(payload, indent=2))
        return 0

    # Render fully before touching the file, so a render error can't leave a 0-byte report.
    hist_runs = _record_and_read_history(
        args.archive if (not args.no_archive and not args.path) else None,
        adapter.name, result, corpus,
        record=bool(not args.no_archive and not args.path and not args.quiet),
    )
    legacy = None
    if args.html_v1 or args.analysis:
        legacy = build_html(corpus, result, cards, strength, archive_info, analysis, analysis_note,
                            source=adapter.name, history_runs=hist_runs)
    return _write_report(args, corpus, result, source=adapter.name, legacy=legacy, on_report=on_report)


if __name__ == "__main__":
    raise SystemExit(main())
