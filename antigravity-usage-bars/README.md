# Antigravity usage bars

A T3 Code skill that shows Antigravity quota as one compact card: 5-hour first, weekly second.

Each bar has two layers:

- The pale layer is the shared pool's usage, read from `agy usage --json`.
- The strong layer is your own share of the pool, estimated from this PC's token history.
- The black line marks 50% of the pool.

The strong layer uses a soft green, amber or terracotta tone. The footer breaks down your tokens: input, cached, output, reasoning and calls.

## Calculation

Total tokens are `uncached input + cached input + cache write + output`.

Reasoning is a subset of output, so it is shown separately and not added to the total. This matches the number T3 uses.

## Calibration

The pool size is in `config.json`:

```json
{
  "weeklyPoolTokens": 1536000000,
  "fiveHourPoolTokens": 45714286
}
```

The default weekly pool is 1.536B, calibrated from a full week's combined usage of both PCs. That makes the 50% line 768M. Change it if you get a better calibration.

The 5-hour pool defaults to one week's even pace: `weeklyPoolTokens * 5 / 168`.

## Requirements

- T3 Code with the Antigravity provider signed in. The skill reads quota with `agy usage --json`.
- Windows uses `scripts/quota.ps1`; macOS and Linux use `scripts/quota.py`.

## Install by copying

Copy the whole `antigravity-usage-bars` folder into the skills folder of the agent you use:

| Agent | Folder |
| --- | --- |
| Codex, OpenCode, Cursor | `%USERPROFILE%\.agents\skills\` |
| Claude Code | `%USERPROFILE%\.claude\skills\` |
| Antigravity | `%USERPROFILE%\.gemini\config\skills\` |

On macOS and Linux, the same paths start at `~`.

Then open the T3 Code command palette and run **Restart agent session**. Type `$` in the composer and pick `antigravity-usage-bars`.

## Install from a git repo

Put this folder in a GitHub repo, then either:

```
npx skills add OWNER/REPO -g
```

or, if your T3 Code build has **Settings → Skills → Add skills**, paste the repo there.

## Use

Invoke the skill. It renders the card. Each person runs it against their own Antigravity account, so the numbers stay personal.
