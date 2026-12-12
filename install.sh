#!/usr/bin/env bash
set -euo pipefail

SKILL_NAME="ag-usage"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$SCRIPT_DIR/$SKILL_NAME"

FORCE=0
ALL=0
NAME="ag-usage"
SKILLS_DIR="${SKILLS_DIR:-$HOME/.agents/skills}"

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Options:
  -a, --all              Install to ~/.agents/skills, ~/.claude/skills and
                         ~/.gemini/config/skills
  -f, --force            Replace an existing copy without asking
      --name NAME        Install as ag-usage (default) or antigravity-usage
      --skills-dir PATH  Install to a custom skills root
  -h, --help             Show this help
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
trap 'rm -rf "$STAGE"' EXIT
cp -R "$SOURCE/." "$STAGE/"

if [ "$NAME" != "$SKILL_NAME" ]; then
  sed -i.bak "s/^name: ag-usage$/name: $NAME/" "$STAGE/SKILL.md"
  rm -f "$STAGE/SKILL.md.bak"
fi

installed=0

for skills_root in "${TARGETS[@]}"; do
  target="$skills_root/$NAME"
  mkdir -p "$skills_root"

  if [ -e "$target" ]; then
    if [ -d "$target" ] && diff -qr "$STAGE" "$target" >/dev/null 2>&1; then
      echo "Already installed and identical: $target"
      continue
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
          continue
          ;;
      esac
    fi

    rm -rf "$target"
  fi

  cp -R "$STAGE" "$target"
  echo "Installed: $target"
  installed=$((installed + 1))
done

if [ "$installed" -gt 0 ]; then
  echo
  echo "Restart the agent session in T3 Code, then type \$$NAME."
fi
