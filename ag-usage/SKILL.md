---
name: ag-usage
description: Show Antigravity quota as an interactive usage card (5-hour and weekly) with your cost-weighted share, shared pool usage, remaining %, pace, and a 50% marker. Use when asked for Antigravity usage, quota, limits, or usage bars.
---

# AG usage card

Render the interactive Antigravity usage card using the static `widget.html` template beside this `SKILL.md`. All formatting, percentages, local reset times, live countdowns, even-pace markers, and controls run client-side in `widget.html` directly from the raw JSON returned by the quota script.

Do not modify the quota JSON, recalculate numbers, or rewrite the HTML by hand. The share is cost-weighted (list-price $ equivalents, from `ratesPerMillion` and the pool sizes in `config.json`), not a raw token ratio; see `README.md#calibration`.

## 1. Collect quota and build the card file

Resolve `<skill folder>` to the absolute path of the folder containing this `SKILL.md` (your working directory is usually the project, not the skill). Run the platform command below:

**Windows (PowerShell):**

```powershell
$s = '<skill folder>'
$json = (& powershell -NoProfile -ExecutionPolicy Bypass -File "$s\scripts\quota.ps1") -join "`n"
if ($LASTEXITCODE -ne 0 -or -not $json.Trim() -or $json -match '^\s*\{\s*"error"\s*:') { $json; exit 1 }
$out = Join-Path ([System.IO.Path]::GetTempPath()) 'ag-usage-card.html'
$tpl = [System.IO.File]::ReadAllText("$s\widget.html", [System.Text.Encoding]::UTF8)
$safe = $json.Replace('</', '<\/')
[System.IO.File]::WriteAllText($out, $tpl.Replace('/*__QUOTA_JSON__*/null', $safe), (New-Object System.Text.UTF8Encoding($false)))
$out
```

**macOS, Linux or WSL (bash):**

```bash
S='<skill folder>'
JSON="$(python3 "$S/scripts/quota.py")" || { printf '%s\n' "$JSON"; exit 1; }
OUT="${TMPDIR:-/tmp}"; OUT="${OUT%/}/ag-usage-card.html"
printf '%s' "$JSON" | python3 -c 'import pathlib, sys; tpl = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"); data = sys.stdin.read().replace("</", "<\\/"); pathlib.Path(sys.argv[2]).write_text(tpl.replace("/*__QUOTA_JSON__*/null", data, 1), encoding="utf-8")' "$S/widget.html" "$OUT"
printf '%s\n' "$OUT"
```

If the command fails or prints a JSON `error`, report that error message to the user instead of rendering.

## 2. Render

Call `html_render` with:

- `path`: the absolute HTML file path printed above
- `title`: `Antigravity usage`
- `height`: `280`

Do not add extra commentary in the chat.
