---
name: ag-usage
description: Show Antigravity quota as a compact usage card (5-hour and weekly), with the shared pool, your own share, and a 50% marker. Use when asked for Antigravity usage, quota, limits, or usage bars.
---

# AG usage bars

Render one card with two rows: 5-hour first, weekly second. The pale part of each bar is the shared pool; the strong part is this PC's share. The black line is 50%.

## Read the quota

Run the script from this skill's directory.

- Windows: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/quota.ps1`
- macOS or Linux: `python3 scripts/quota.py`

The script prints JSON. If it prints an `error`, report that error instead of drawing.

Each window has a `personalSource`. `t3-events` comes from T3's fresh local provider-turn ledger. `cache` comes from the older Antigravity usage cache; if a cache number looks stale, open T3's Usage page once and rerun.

## Pick the values

- Use the group named `Gemini Models`. If it is absent, use the first group.
- `five` is the window with `"window": "5h"`. `weekly` is the window with `"window": "weekly"`.
- If a window is missing, use 0 for its values.
- Pool percent: `round(used * 100, 1)`.
- Your percent: `round(personalShare * 100, 1)`.
- Your fill width: `round(min(personalShare, used, 1) * 100, 1)`.
- Tokens: `round(personal.tokens / 1000000, 1) + "M"`.
- Half over/under: `abs(personal.tokens - poolTokens / 2) / 1000000`, one decimal.
  - If `personalShare >= 0.5`: `"+" + value + "M over half"`.
  - Otherwise: `value + "M under half"`.
- Calls: thousands separator.

## Colors

Tone for each window:

- `personalShare < 0.25`: `#7fa88f`
- `0.25 <= personalShare < 0.45`: `#c99a4a`
- `personalShare >= 0.45`: `#bd6b5b`

Use the tone for the strong fill, percentage text, dot, and pill. The pool tint stays `color-mix(in srgb, #bd6b5b 16%, transparent)`.

## Reset label

Format `weekly.resetsAt` in the user's local time. If it is today, use `Resets today HH:MM`. If tomorrow, `Resets tomorrow HH:MM`. Otherwise, `Resets <weekday> HH:MM`. Use 24-hour time.

## Build the card

Use the template below. If `five.disabled` is true, use the paused 5-hour block. Otherwise use the active block.

```html
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  :root {
    --ink: var(--foreground, #1f2937);
    --muted: var(--muted-foreground, #6b7280);
    --card-bg: var(--card, #ffffff);
    --line: var(--border, #e5e7eb);
    --track: var(--secondary, #eef0f2);
    --pool-tint: color-mix(in srgb, #bd6b5b 16%, transparent);
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; background: transparent; }
  body {
    color: var(--ink);
    font-family: var(--font-sans, ui-sans-serif, system-ui, sans-serif);
    font-size: 13px;
    line-height: 1.4;
  }
  .card {
    background: var(--card-bg);
    border: 1px solid var(--line);
    border-radius: 16px;
    padding: 16px;
  }
  .row { align-items: baseline; display: flex; gap: 12px; justify-content: space-between; }
  .title { font-size: 14px; font-weight: 650; }
  .sub { color: var(--muted); font-size: 11px; }
  .label { font-size: 12px; font-weight: 600; }
  .value { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
  .pct { font-size: 14px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .bar {
    background: var(--track);
    border-radius: 999px;
    height: 10px;
    overflow: hidden;
    position: relative;
  }
  .fill { border-radius: 999px; bottom: 0; left: 0; position: absolute; top: 0; }
  .mark {
    background: var(--ink);
    border-radius: 2px;
    bottom: -3px;
    left: 50%;
    opacity: .5;
    position: absolute;
    top: -3px;
    width: 2px;
  }
  .legend { color: var(--muted); display: flex; flex-wrap: wrap; font-size: 11px; gap: 12px; }
  .dot { border-radius: 50%; display: inline-block; height: 7px; margin-right: 5px; vertical-align: 1px; width: 7px; }
  .pill {
    align-items: center;
    border-radius: 999px;
    display: inline-flex;
    font-size: 11px;
    font-weight: 600;
    gap: 6px;
    padding: 4px 8px;
  }
  .pill-tone { background: var(--tone-soft); color: var(--tone); }
  .pill-muted { background: var(--track); color: var(--muted); }
  .breakdown { display: flex; flex-wrap: wrap; gap: 6px 14px; }
  .breakdown span { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
  .breakdown b { color: var(--ink); font-weight: 600; }
</style>
</head>
<body>
<div class="card">
  <div class="row">
    <div class="title">Antigravity usage</div>
    <div class="sub">{{RESET_LABEL}}</div>
  </div>

  {{FIVE_HOUR_BLOCK}}

  <div style="margin-top: 14px; --tone: {{WEEKLY_TONE}}; --tone-soft: color-mix(in srgb, {{WEEKLY_TONE}} 18%, transparent);">
    <div class="row">
      <span class="label">Weekly</span>
      <span class="value"><span class="pct" style="color: var(--tone);">{{WEEKLY_PCT}}%</span> yours</span>
    </div>
    <div class="bar" style="height: 14px; margin-top: 8px;">
      <div class="fill" style="background: var(--pool-tint); width: {{WEEKLY_POOL_PCT}}%;"></div>
      <div class="fill" style="background: var(--tone); width: {{WEEKLY_YOU_PCT}}%;"></div>
      <div class="mark"></div>
    </div>
    <div class="row" style="margin-top: 8px;">
      <div class="legend">
        <span><span class="dot" style="background: var(--tone);"></span>You {{WEEKLY_YOU_TOKENS}}</span>
        <span><span class="dot" style="background: var(--pool-tint);"></span>Pool {{WEEKLY_POOL_PCT}}% used</span>
      </div>
      <span class="pill pill-tone">{{WEEKLY_HALF_PILL}}</span>
    </div>
  </div>

  <div class="breakdown" style="border-top: 1px solid var(--line); margin-top: 14px; padding-top: 10px;">
    <span><b>{{INPUT_TOKENS}}</b> input</span>
    <span><b>{{CACHED_TOKENS}}</b> cached</span>
    <span><b>{{OUTPUT_TOKENS}}</b> output <span style="opacity: .65;">({{REASONING_TOKENS}} reasoning)</span></span>
    <span><b>{{CALLS}}</b> calls</span>
  </div>
</div>
</body>
</html>
```

Paused 5-hour block (`five.disabled` is true):

```html
<div style="margin-top: 14px;">
  <div class="row">
    <span class="label">5-hour</span>
    <span class="pill pill-muted">Paused</span>
  </div>
  <div class="bar" style="margin-top: 8px;">
    <div class="mark"></div>
  </div>
  <div class="sub" style="margin-top: 6px;">Weekly limit reached, so the 5-hour window is paused.</div>
</div>
```

Active 5-hour block:

```html
<div style="margin-top: 14px; --tone: {{FIVE_TONE}}; --tone-soft: color-mix(in srgb, {{FIVE_TONE}} 18%, transparent);">
  <div class="row">
    <span class="label">5-hour</span>
    <span class="value"><span class="pct" style="color: var(--tone);">{{FIVE_PCT}}%</span> yours</span>
  </div>
  <div class="bar" style="margin-top: 8px;">
    <div class="fill" style="background: var(--pool-tint); width: {{FIVE_POOL_PCT}}%;"></div>
    <div class="fill" style="background: var(--tone); width: {{FIVE_YOU_PCT}}%;"></div>
    <div class="mark"></div>
  </div>
  <div class="legend" style="margin-top: 8px;">
    <span><span class="dot" style="background: var(--tone);"></span>You {{FIVE_YOU_TOKENS}}</span>
    <span><span class="dot" style="background: var(--pool-tint);"></span>Pool {{FIVE_POOL_PCT}}% used</span>
  </div>
</div>
```

## Render

Call `html_render` with the filled document, title `Antigravity usage`, and height `280`. Do not add extra commentary in the chat.
