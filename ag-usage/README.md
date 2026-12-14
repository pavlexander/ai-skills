# AG usage

Antigravity usage for T3 Code: a compact card with the 5-hour and weekly windows.

Each bar has two layers:

- The pale layer is the shared pool's usage, read from `agy usage --json`.
- The strong layer is your own share of the pool, estimated from this PC's token history.
- The black line marks 50% of the pool.

The strong layer uses a soft green, amber or terracotta tone. The footer breaks down your tokens: input, cached, output, reasoning and calls.

## Calculation

Total tokens are `uncached input + cached input + cache write + output`.

Reasoning is a subset of output, so it is shown separately and not added to the total. This matches the number T3 uses.

## Where your numbers come from

Two local sources are merged, so the card is current without opening T3's Usage page:

- **Usage cache** (`usage-antigravity-cache-v1.json`): per-call records, as fresh as T3's last scan.
- **Provider-turn ledger** (`statev2.sqlite`): written when each Antigravity turn ends. Turns that started after the cache's newest call are added on top. Failed and interrupted turns count when they recorded usage. The ledger's input figure already includes cached tokens, so the script subtracts them to avoid counting them twice.

Only the Gemini quota group gets your own usage; other groups show the shared pool only. `T3CODE_HOME` is honoured if T3 Code's data folder is not `~/.t3`. When a merged window mixes the two sources, `calls` counts cache calls plus ledger turns.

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
- When Python 3 is installed, Windows uses `quota.py` too, so it can read T3's fresh provider-turn ledger. Without Python it falls back to the usage cache; open T3's Usage page once to refresh that cache.

## Install

From the public repo:

```powershell
git clone https://github.com/pavlexander/ai-skills.git
cd ai-skills
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

```bash
git clone https://github.com/pavlexander/ai-skills.git
cd ai-skills
./install.sh
```

The default install name is `ag-usage`. For the descriptive alias, use:

```powershell
.\install.ps1 -Name antigravity-usage
```

```bash
./install.sh --name antigravity-usage
```

To install into `.agents`, `.claude` and `.gemini/config` at once, add `-All` or `--all`.

## Manual install

Copy the whole `ag-usage` folder into the skills folder of the agent you use:

| Agent | Folder |
| --- | --- |
| Codex, OpenCode, Cursor | `%USERPROFILE%\.agents\skills\` |
| Claude Code | `%USERPROFILE%\.claude\skills\` |
| Antigravity | `%USERPROFILE%\.gemini\config\skills\` |

On macOS and Linux, the same paths start at `~`.

Then open the T3 Code command palette and run **Restart agent session**. Type `$` in the composer and pick `ag-usage`.

## Use

Invoke the skill. It renders the card. Each person runs it against their own Antigravity account, so the numbers stay personal.
