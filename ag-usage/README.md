# AG usage

Antigravity usage for T3 Code: an interactive card for the 5-hour and weekly quota windows.

Each bar splits the shared pool:

- **Solid colored segment:** this PC's cost-weighted share (sage below 25%, warm amber 25–45%, muted terracotta 45%+).
- **Hatched segment, "Others/untracked":** the pool's used % (from `agy usage --json`) minus this PC's share. That covers other people sharing the pool, your other devices, and any usage this PC could not track. It is not necessarily one other person.
- **Empty track & bold `% left`:** remaining pool quota.
- **Center line & top triangle:** your 50% fair-share boundary and the even-pace marker for elapsed window time.
- **`≥` before your share:** the share is a lower bound. Either some turns had no usage data (the count shows in the source tag and in a note) or only T3's usage cache could be read.

Interactive controls run client-side in `widget.html` directly from the raw JSON output of `quota.py` / `quota.ps1`:

- **Group switcher** (`Gemini` / `Claude & GPT`) when multiple quota groups are present.
- **Scale toggle** (`Pool` vs `My 50%` allowance view).
- **Collapsible token breakdown** showing input, cached reads, cache hit rate, output, reasoning, calls, and data source.
- **Copy & PNG buttons** to copy either a compact text summary or a crisp 2× Retina PNG screenshot of the card straight to your clipboard (with an inline save/copy fallback if an iframe blocks image clipboard writes).
- **Live countdown** formatted in your local timezone.

## Calculation

Antigravity drains its quota by token **cost**, not by token count. So your share is cost-weighted:

```
cost  = (uncached input × $3 + cached input × $0.09 + cache write × $3 + output × $15) / 1,000,000
share = cost / pool          (weekly pool $480, 5-hour pool $480 / 3.45 ≈ $139)
```

The `$` amounts are list-price equivalents ("cost units"), not money anyone is billed. A cached token is nearly free, and an output token weighs about five fresh input tokens. Reasoning is a subset of output, so it is not priced again.

The card shows the share, `You $…`, the `Cap $…` of the My 50% view and the over/under-half pill in these cost units. The share is capped at the pool's used % in every view. The token breakdown stays in plain tokens: total tokens are `uncached input + cached input + cache write + output` (reasoning shown separately), the number T3 uses. `quota.py` reports both: `personal.cost` and `personalShare` next to the raw token fields.

## Where your numbers come from

`quota.py` merges three local sources and counts each model call once (by response id):

- **Antigravity's conversation databases** (main source): Antigravity stores every model call with its token usage in one SQLite file per conversation. The script reads T3's bundled agent (`<T3 home>/userdata/providers/antigravity/*/antigravity-acp/conversations`), the Antigravity IDE (`~/.gemini/antigravity/conversations`) and the agy CLI (`~/.gemini/antigravity-cli/conversations`). These are the files T3's Usage page scans. They are always current and include turns T3 itself could not measure.
- **Usage cache** (`usage-antigravity-cache-v1.json`): T3's scan of those files, as fresh as the last time the Usage page was opened. It keeps calls whose conversation file was deleted.
- **Provider-turn ledger** (`statev2.sqlite`): written when each T3 Antigravity turn ends. It only fills the gap after the newest known call, and its rows are counted as `turns`, not `calls`. Some turns are marked "unavailable" (no usage captured). If such a turn is not covered by a per-call record, it is counted in `skippedTurns` and the share is flagged as a lower bound.

Calls are attributed to quota groups by model: Claude and GPT models to the Claude/GPT group, everything else to Gemini.

`T3CODE_HOME` is honoured if T3 Code's data folder is not `~/.t3`.

### WSL

Run the bash command from `SKILL.md` in WSL. The script finds data on either side:

- T3 data: `T3CODE_HOME`, then `~/.t3/userdata`, then `/mnt/c/Users/<you>/.t3/userdata`. The folder used most recently wins.
- Conversations: read from the chosen T3 folder, your Linux home, and the Windows home that owns the chosen T3 folder. Other Windows accounts on the same PC are never read.
- agy: a Linux `agy` is preferred. Otherwise the Windows `agy.exe` (T3's bundled copy or an Antigravity install) runs through WSL interop.

Reading Windows files over `/mnt/c` is slow, so expect 10–20 seconds.

### Windows without Python

`quota.ps1` hands off to `quota.py` when Python 3 is installed. Without Python it can read only the usage cache, so the share stops at T3's last scan and is always marked `≥`. Install Python 3 for full numbers. Otherwise open T3's Usage page before running the skill, which refreshes the cache.

## Calibration

The weights and pool sizes were measured in December 2026 with controlled runs on `gemini-4-neon-medium`, the other user paused, reading the pool with `agy usage --json`:

- 60 conversations with 2.88M fresh input tokens and almost no output moved the weekly pool 1.82% (5-hour: 6.28%). That fits $3/M against a ~$480 weekly pool. Counting raw tokens predicted 0.19%.
- ~320k output tokens (plus 141k fresh) moved it about 1.5%: output weighs about 3.5–8× a fresh token. $15/M (5×, the list-price ratio) is used, so output weights are only good to about ±40%.
- 7.95M cached reads moved it by less than the reading noise: at most ~0.05× a fresh token. $0.09/M (0.03×) is an upper-bound estimate that also makes two real cards add up.
- The 5-hour bucket moved 3.45× as much as the weekly one for the same spend, so the 5-hour pool is weekly / 3.45.
- Check against two real cards taken together (pool 59.8% used): the weights give 40% + 20% ≈ 60%, with one user about 2× the other, as observed. Raw tokens said 32.6% + 28.0%.

Only the Neon model was tested. Other models may drain the pool at other rates. Readings flap by about ±0.4% after heavy use.

### Recalibrate

Everything is in `config.json`. A `null` (or missing) value uses the built-in calibration above:

```json
{
  "weeklyPoolUsd": null,
  "fiveHourPoolUsd": null,
  "ratesPerMillion": { "uncachedInput": null, "cachedInput": null, "cacheWrite": null, "output": null }
}
```

Have everyone sharing the pool run the skill at about the same time (Copy gives the `$` amounts), then:

```
weeklyPoolUsd ≈ (sum of everyone's weekly "Me" $) / (Pool % used / 100)
```

If someone's card says `capped`, use their `uncapped $` amount (or `personal.cost` from the script's JSON): the capped amount is limited by the configured pool, so it cannot correct it.

Set `weeklyPoolUsd` to that. `fiveHourPoolUsd` follows as weekly / 3.45 unless you set it too. If the shares add up to more than the pool's used %, the pool is larger than configured. If they add up to clearly less, someone's usage is untracked (look for `≥`) or the pool is smaller. To change a weight, set its rate in `ratesPerMillion` (a rate of 0 is allowed). Change the pool first: a wrong pool shifts everyone equally, a wrong weight shifts heavy-cache and heavy-output users differently.

Old keys are harmless. The installers never overwrite `config.json`, so an older install may still contain:

- `weeklyPoolTokens` / `fiveHourPoolTokens` (token-based versions): ignored, since a token count is not a cost.
- `weeklyPoolUsd: 580`, `fiveHourPoolUsd: 130`, `cachedInput: 0.15` (a short-lived earlier cost version): these exact values are treated as unset.

## Requirements

- T3 Code (or the Antigravity IDE or agy CLI) with Antigravity signed in. The skill reads quota with `agy usage --json`.
- Windows uses `scripts/quota.ps1`; macOS, Linux and WSL use `scripts/quota.py`.
- Python 3 for full numbers; see above.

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

The installers never overwrite an existing `config.json`. To update a copy from an older version, `git pull` and re-run the installer with `-Force` / `--force`.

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
