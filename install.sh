#!/usr/bin/env bash
set -euo pipefail

SKILL_NAME="ag-usage"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$SCRIPT_DIR/$SKILL_NAME"

# config.json holds the user's pool calibration, so it is never overwritten and never
# counts as a difference between the installed copy and this repository.
CONFIG_FILE="config.json"

FORCE=0
ALL=0
NAME="ag-usage"
SKILLS_DIR="${AI_SKILLS_DIR:-$HOME/.agents/skills}"

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Options:
  -a, --all              Install to ~/.agents/skills, ~/.claude/skills and
                         ~/.gemini/config/skills
  -f, --force            Replace an existing copy without asking
      --name NAME        Install as ag-usage (default) or antigravity-usage
      --skills-dir PATH  Install to a custom skills root (or set AI_SKILLS_DIR)
  -h, --help             Show this help

An existing config.json (your pool calibration) is always kept.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -a|--all)
      ALL=1
      ;;
    -f|--force)
      FORCE=1
      ;;
    --name)
      shift
      if [ "$#" -eq 0 ]; then
        echo "Missing value for --name" >&2
        exit 1
      fi
      NAME="$1"
      ;;
    --skills-dir)
      shift
      if [ "$#" -eq 0 ]; then
        echo "Missing value for --skills-dir" >&2
        exit 1
      fi
      SKILLS_DIR="$1"
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
  shift
done

case "$NAME" in
  ag-usage|antigravity-usage)
    ;;
  *)
    echo "Invalid name: $NAME (use ag-usage or antigravity-usage)" >&2
    exit 1
    ;;
esac

if [ ! -f "$SOURCE/SKILL.md" ]; then
  echo "Skill folder not found: $SOURCE" >&2
  exit 1
fi

# Expand a leading ~ that the shell did not (for example --skills-dir=~/skills).
case "$SKILLS_DIR" in
  "~")   SKILLS_DIR="$HOME" ;;
  "~/"*) SKILLS_DIR="$HOME/${SKILLS_DIR#\~/}" ;;
esac

if [ "$ALL" -eq 1 ]; then
  TARGETS=(
    "$HOME/.agents/skills"
    "$HOME/.claude/skills"
    "$HOME/.gemini/config/skills"
  )
else
  TARGETS=("$SKILLS_DIR")
fi

STAGE="$(mktemp -d)"
INCOMING=""
CONFIG_BACKUP=""
cleanup() {
  rm -rf "$STAGE"
  [ -n "$INCOMING" ] && rm -rf "$INCOMING"
  [ -n "$CONFIG_BACKUP" ] && rm -f "$CONFIG_BACKUP"
  return 0
}
trap cleanup EXIT

cp -R "$SOURCE/." "$STAGE/"
find "$STAGE" -name __pycache__ -type d -prune -exec rm -rf {} +
chmod 755 "$STAGE"

if [ "$NAME" != "$SKILL_NAME" ]; then
  sed -i.bak "s/^name:[[:space:]]*ag-usage[[:space:]]*\$/name: $NAME/" "$STAGE/SKILL.md"
  rm -f "$STAGE/SKILL.md.bak"
fi

installed=0

for skills_root in "${TARGETS[@]}"; do
  target="$skills_root/$NAME"
  mkdir -p "$skills_root"
  keep_config=0

  if [ -e "$target" ]; then
    if [ -d "$target" ]; then
      if diff -qr -x "$CONFIG_FILE" "$STAGE" "$target" >/dev/null 2>&1; then
        echo "Already installed and identical: $target"
        continue
      fi
      if [ -f "$target/$CONFIG_FILE" ]; then
        CONFIG_BACKUP="$(mktemp)"
        cp "$target/$CONFIG_FILE" "$CONFIG_BACKUP"
        keep_config=1
      fi
    fi

    if [ "$FORCE" -eq 0 ]; then
      if [ ! -t 0 ]; then
        echo "Target exists and differs: $target" >&2
        echo "Re-run with --force to replace it." >&2
        exit 1
      fi
      printf "Target exists and differs: %s\nReplace? [y/N] " "$target"
      read -r answer
      case "$answer" in
        y|Y|yes|YES)
          ;;
        *)
          echo "Skipped: $target"
          [ -n "$CONFIG_BACKUP" ] && rm -f "$CONFIG_BACKUP" && CONFIG_BACKUP=""
          continue
          ;;
      esac
    fi
  fi

  # Build the new copy next to the old one and swap, so a failed copy never leaves no skill.
  INCOMING="$skills_root/.$NAME.new-$$"
  rm -rf "$INCOMING"
  cp -R "$STAGE" "$INCOMING"
  if [ "$keep_config" -eq 1 ]; then
    cp "$CONFIG_BACKUP" "$INCOMING/$CONFIG_FILE"
  fi
  if [ -e "$target" ]; then
    rm -rf "$target"
  fi
  mv "$INCOMING" "$target"
  INCOMING=""
  [ -n "$CONFIG_BACKUP" ] && rm -f "$CONFIG_BACKUP" && CONFIG_BACKUP=""

  echo "Installed: $target"
  if [ "$keep_config" -eq 1 ]; then
    echo "  kept your existing $CONFIG_FILE"
  fi
  installed=$((installed + 1))
done

if [ "$installed" -gt 0 ]; then
  echo
  echo "Restart the agent session in T3 Code, then type \$$NAME."
fi
