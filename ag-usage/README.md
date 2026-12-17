# AG usage

Antigravity usage for T3 Code: an interactive card for the 5-hour and weekly quota windows.

Each bar splits the shared pool:

- **Solid colored segment:** this PC's share (sage below 25%, warm amber 25–45%, muted terracotta 45%+).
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

Total tokens are `uncached input + cached input + cache write + output`. Your share is `total tokens / pool tokens`, one token counting as one token. Cached input (usually more than 90% of the total) counts the same as fresh input or output. Antigravity's quota may well weigh cached tokens less, but the local data cannot tell raw-token and cost weighting apart: both fit the pool readings equally well.

Reasoning is a subset of output, so it is shown separately and not added to the total. This matches the number T3 uses.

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

The pool sizes are in `config.json`:

```json
{
  "weeklyPoolTokens": 1536000000
}
```

- **Weekly pool:** 1.536B tokens by default, so the 50% line is 768M. It was estimated from both PCs' combined usage in one week. At that time, usage from turns without usage data was not counted, so the true pool may be larger.
- **5-hour pool:** `weekly * 0.6` unless `fiveHourPoolTokens` is set. Two readings inside the same windows showed the 5-hour bucket draining 1.65 times as fast as the weekly one. That is a single measurement. An old config value equal to `weekly * 5 / 168` (the previous default) is ignored.

To recalibrate the weekly pool, have everyone sharing the pool run the skill at about the same time, then:

```
weeklyPoolTokens ≈ (sum of everyone's "Me" tokens) / (Pool % used / 100)
```

If the shares add up to more than the pool's used %, the pool is larger than configured. If they add up to clearly less, someone's usage is untracked (look for `≥`) or the pool is smaller. Pool % from `agy usage` can differ by about 1 point between calls.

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
