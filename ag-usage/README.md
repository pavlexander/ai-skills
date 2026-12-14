# AG usage

Antigravity usage for T3 Code: an interactive card for the 5-hour and weekly quota windows.

Each bar splits the shared pool cleanly:

- **Solid colored segment:** this PC's share (sage below 25%, warm amber 25–45%, muted terracotta 45%+).
- **Hatched segment:** the rest of the shared pool (`other` users), read from `agy usage --json`.
- **Empty track & bold `% left`:** remaining pool quota.
- **Center line & top triangle:** your 50% fair-share boundary and the even-pace marker for elapsed window time.

Interactive controls run client-side in `widget.html` directly from the raw JSON output of `quota.py` / `quota.ps1`:

- **Group switcher** (`Gemini` / `Claude & GPT`) when multiple quota groups are present.
- **Scale toggle** (`Pool` vs `My 50%` allowance view).
- **Collapsible token breakdown** showing input, cached reads, cache hit rate, output, reasoning, calls, and data source.
- **Copy & PNG buttons** to copy either a compact text summary or a crisp 2× Retina PNG screenshot of the card straight to your clipboard (with an inline save/copy fallback if an iframe blocks image clipboard writes).
- **Live countdown** formatted in your local timezone.

## Calculation

Antigravity charges quota in proportion to token cost, so a cached token weighs far less than a fresh one. Your share is therefore measured as **USD-equivalent cost** at list prices (per million tokens: $3 uncached input, $0.15 cached input, $15 output), not as a raw token count.

`share = cost / pool`, and it is **capped at the pool's reported usage**: one PC cannot have used more than the whole pool shows as used. When the cap kicks in, the source tag reads `... · capped`: your estimated cost is more than the pool reports, so the pool size in `config.json` is probably too small (or the pool was just reset and the numbers lag).

Token totals (`uncached input + cached input + cache write + output`) are still shown in the breakdown. Reasoning is a subset of output, so it is shown separately and not added again.

The two views: **Pool** shows the whole shared pool (your slice, other users' slice, what is left, with a line at 50%). **My 50%** zooms the bar to your own allowance, so full width means you have used all of your half.

## Where your numbers come from

Two local sources are merged, so the card is current without opening T3's Usage page:

- **Usage cache** (`usage-antigravity-cache-v1.json`): per-call records, as fresh as T3's last scan.
- **Provider-turn ledger** (`statev2.sqlite`): written when each Antigravity turn ends. Turns that started after the cache's newest call are added on top. Failed and interrupted turns count when they recorded usage. The ledger's input figure already includes cached tokens, so the script subtracts them to avoid counting them twice.

Only the Gemini quota group gets your own usage; other groups show the shared pool only. `T3CODE_HOME` is honoured if T3 Code's data folder is not `~/.t3`. When a merged window mixes the two sources, `calls` counts cache calls plus ledger turns.

## Calibration

The pool size is in `config.json`:

```json
{
  "weeklyPoolUsd": 580,
  "fiveHourPoolUsd": 130,
  "ratesPerMillion": { "uncachedInput": 3, "cachedInput": 0.15, "cacheWrite": 3, "output": 15 }
}
```

- **Weekly pool, $580:** calibrated from one fully used week of two accounts (about $342 and $238 of list-price cost). The 50% line is $290.
- **5-hour pool, $130:** an estimate. Google reports only a percentage, so the true size is unknown; this is the smallest value that never puts your usage above what the pool shows as used. If you see `capped` often on the 5-hour bar, raise it. Calibrate by comparing both PCs while the 5-hour window is active.
- **Rates:** the list prices used to weigh tokens.

Old configs with `weeklyPoolTokens` still work: those keys are ignored and the defaults above apply.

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
