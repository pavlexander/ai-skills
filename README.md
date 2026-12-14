# AI skills

Small, self-contained skills for T3 Code and other Agent Skills harnesses.

## Skills

### ag-usage

Antigravity usage for T3 Code: a compact card with the 5-hour and weekly windows. Also installable under the descriptive name `antigravity-usage`.

- Reads the live quota with `agy usage --json`.
- Shows the 5-hour and weekly windows.
- Pale layer: the shared pool's usage.
- Strong layer: this PC's share, estimated from local T3 token history.
- Black line: 50% of the pool.
- Footer: input, cached, output, reasoning and call counts.

The personal share is calibrated with `ag-usage/config.json`. The default weekly pool is 1.536B tokens, so the 50% line is 768M. Change it if you get a better calibration.

## Install

### Windows

```powershell
git clone https://github.com/pavlexander/ai-skills.git
cd ai-skills
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

### Linux / macOS

```bash
git clone https://github.com/pavlexander/ai-skills.git
cd ai-skills
chmod +x install.sh
./install.sh
```

Both installers copy the skill into `~/.agents/skills` as `ag-usage` by default. If the target already exists:

- Identical files are detected and left alone.
- Different files prompt before replacing (without a terminal, they ask you to re-run with `-Force` / `--force`).
- Your `config.json` (pool calibration) is always kept, and is ignored when comparing.
- The new copy is built beside the old one and swapped in, so a failed install never leaves you without the skill.

### Options

| Windows | Linux / macOS | Effect |
| --- | --- | --- |
| `-All` | `--all` | Also install into `~/.claude/skills` and `~/.gemini/config/skills` |
| `-Force` | `--force` | Replace without prompting |
| `-Name antigravity-usage` | `--name antigravity-usage` | Install under the descriptive alias |
| `-SkillsDir PATH` | `--skills-dir PATH` (or `AI_SKILLS_DIR`) | Use a custom skills root |

Examples:

```powershell
.\install.ps1 -All
.\install.ps1 -Name antigravity-usage
.\install.ps1 -Force
```

```bash
./install.sh --all
./install.sh --name antigravity-usage
./install.sh --force
```

## Use

1. Open T3 Code's command palette and run **Restart agent session**.
2. Type `$` in the composer and pick `ag-usage` (or `antigravity-usage` if you installed the alias).

## Requirements

- T3 Code with the Antigravity provider signed in.
- Windows uses `scripts/quota.ps1`; macOS and Linux use `scripts/quota.py`.

The skill reads quota and local token counts on your machine. It does not send prompts, files or tokens anywhere.

## Development

```bash
python -m unittest discover -s tests
```
