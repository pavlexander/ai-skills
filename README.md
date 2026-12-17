# AI skills

Small, self-contained skills for T3 Code and other Agent Skills harnesses.

## Skills

### ag-usage

Antigravity usage for T3 Code: an interactive card with the 5-hour and weekly windows. Also installable under the descriptive name `antigravity-usage`.

- Reads the live quota with `agy usage --json` and injects raw JSON into a client-side `widget.html` template.
- Shows the 5-hour and weekly windows with remaining %, live local-time countdown, and even-pace indicator.
- Solid colored segment: this PC's share, from Antigravity's own per-call records on this PC (plus T3's usage cache and turn ledger). The share is cost-weighted, because Antigravity drains its quota by token cost: cached reads are nearly free and output weighs about 5× fresh input.
- Hatched segment: the rest of the used pool ("Others/untracked": other people sharing it, your other devices, and anything this PC could not track), with a 50% fair-share divider.
- A `≥` before the share means it is a lower bound (some turns had no usage data, or only T3's usage cache could be read).
- Controls: `Pool` / `My 50%` scale toggle, quota group switcher, one-click Copy text & PNG screenshot buttons, and collapsible token breakdown.

Usage is priced in list-price dollar equivalents: $3 per million fresh input tokens, $0.09 cached, $15 output. The weekly pool is $480 (50% line: $240) and the 5-hour pool is weekly / 3.45 (about $139). These were calibrated in December 2026 with controlled runs on the Gemini Neon model only. Output weights are good to about ±40%, and the cached weight is an upper bound. You can override everything in `ag-usage/config.json`; see [ag-usage/README.md](ag-usage/README.md#calibration) for the evidence and how to recalibrate. Old token-based keys in a kept `config.json` are ignored.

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
- Windows uses `scripts/quota.ps1` (which runs `quota.py` when Python 3 is installed); macOS, Linux and WSL use `scripts/quota.py`.
- Python 3 is strongly recommended on Windows too: without it only T3's usage cache can be read.

The skill reads quota and local token counts on your machine. It does not send prompts, files or tokens anywhere.

## Development

```bash
python -m unittest discover -s tests
```
