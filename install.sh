#!/usr/bin/env bash
set -euo pipefail

# AI Fluency — installs the /ai-fluency skill into Claude Code.
# Usage: curl -fsSL https://raw.githubusercontent.com/Feloguarin/ai-fluency/main/install.sh | bash
#
# After this, open Claude Code in any folder and run:  /ai-fluency

REPO="Feloguarin/ai-fluency"
SKILL_DIR="${HOME}/.claude/skills/ai-fluency"

# Python 3 is required — the skill runs the bundled engine with it.
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is required but was not found. Install Python 3.8+ and re-run."
  exit 1
fi
# Resolve the same tested tag as the one-line download. Avoid the API rate
# limit and never fall back to an untested branch on a network error.
LATEST="https://github.com/${REPO}/releases/latest"
if ! TARGET="$(curl -fsSI --connect-timeout 5 --max-time 15 -o /dev/null -w '%{redirect_url}' "$LATEST")"; then
  echo "Could not check for updates. Any installed copy is unchanged." >&2
  exit 1
fi
REF="${TARGET##*/}"
if [[ "$TARGET" != "https://github.com/${REPO}/releases/tag/$REF" || ! "$REF" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Could not identify the latest stable release." >&2
  exit 1
fi
if [[ "${1:-}" == "--if-needed" && -f "$SKILL_DIR/version" && -f "$SKILL_DIR/insight.py" && "$(cat "$SKILL_DIR/version")" == "$REF" ]]; then
  echo "AI Fluency $REF is current."
  exit 0
fi
echo "Installing AI Fluency $REF"
URL="https://github.com/${REPO}/archive/refs/tags/${REF}.tar.gz"
DIRNAME="ai-fluency-${REF#v}"

# Download the repo into a temp dir (tarball — no git or pip needed).
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
echo "Downloading…"
if ! curl -fsSL "$URL" | tar -xz -C "$TMP"; then
  echo "Download failed. Check your connection and try again."
  exit 1
fi
SRC="${TMP}/${DIRNAME}"

# Install the skill self-contained: the engine and the framework live next to SKILL.md.
mkdir -p "$SKILL_DIR/reference"
# Stage each file beside its destination so the running updater is never
# overwritten in place. Write the version last so interrupted updates retry.
install_file() {
  local stage
  stage="$(mktemp "$2.XXXXXX")"
  cp "$1" "$stage"
  mv -f "$stage" "$2"
}
install_file "$SRC/insight.py" "$SKILL_DIR/insight.py"
install_file "$SRC/reference/ai-fluency-framework.md" "$SKILL_DIR/reference/ai-fluency-framework.md"
install_file "$SRC/.claude/skills/ai-fluency/SKILL.md" "$SKILL_DIR/SKILL.md"
install_file "$SRC/install.sh" "$SKILL_DIR/update.sh"
echo "$REF" > "$SKILL_DIR/version"

echo "Installed:"
echo "   • skill    → $SKILL_DIR"
echo ""
echo "Done. Open Claude Code in any folder and run:"
echo ""
echo "      /ai-fluency"
echo ""
echo "   The report lands in ~/.claude/insight/ai_fluency_report.html"
