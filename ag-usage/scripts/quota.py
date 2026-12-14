#!/usr/bin/env python3
"""Print Antigravity quota (from `agy usage --json`) plus this PC's own token usage as JSON."""
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Antigravity charges quota in proportion to token cost ("Quota is consumed proportionally to
# the cost of the tokens"), so a cached token weighs far less than a fresh one. Usage is
# therefore measured in USD-equivalent cost at these list prices (per million tokens).
DEFAULT_RATES = {"uncachedInput": 3.0, "cachedInput": 0.15, "cacheWrite": 3.0, "output": 15.0}
# Pool sizes in the same USD-equivalent unit. The weekly pool is calibrated from one fully used
# week of two accounts (about $342 + $238). The 5-hour pool is an estimate: it can never be
# smaller than what one PC alone spent while Google reported the pool less used.
DEFAULT_WEEKLY_POOL_USD = 580.0
DEFAULT_FIVE_HOUR_POOL_USD = 130.0
SUM_KEYS = ("tokens", "uncachedInput", "cachedInput", "cacheWrite", "output", "reasoning")
SSH_ENV_VARS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")


def fail(message):
    print(json.dumps({"error": message}))
    raise SystemExit(1)


def userdata_dir():
    """T3 Code's data folder; T3CODE_HOME relocates the base folder."""
    home = os.environ.get("T3CODE_HOME")
    base = Path(home).expanduser() if home else Path.home() / ".t3"
    return base / "userdata"


def find_agy():
    for name in ("agy", "agy.exe"):
        found = shutil.which(name)
        if found:
            return found

    home = Path.home()
    here = Path(__file__).resolve().parent
    tools = userdata_dir().parent / "tools" / "antigravity-acp"
    patterns = [
        str(tools / "*" / "versions" / "*" / "agy.exe"),
        str(tools / "*" / "versions" / "*" / "agy"),
        str(home / ".local" / "bin" / "agy"),
        str(home / "AppData" / "Local" / "Programs" / "antigravity" / "**" / "agy.exe"),
        "/Applications/Antigravity.app/Contents/Resources/bin/agy",
        str(here.parents[2] / "bin" / "agy") if len(here.parents) > 2 else "",
    ]

    candidates = []
    for pattern in patterns:
        if not pattern:
            continue
        for path in glob.glob(pattern, recursive=True):
            if os.path.isfile(path) and os.access(path, os.X_OK):
                candidates.append(path)
    if not candidates:
        return None
    # Newest build wins; plain string order would rank 1.9.0 above 1.10.0.
    return max(candidates, key=os.path.getmtime)


def read_config():
    """Returns (weekly pool USD, 5-hour pool USD, rates). Bad or missing values fall back to defaults."""
    weekly = DEFAULT_WEEKLY_POOL_USD
    five_hour = DEFAULT_FIVE_HOUR_POOL_USD
    rates = dict(DEFAULT_RATES)
    path = Path(__file__).resolve().parent.parent / "config.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return weekly, five_hour, rates
    if not isinstance(config, dict):
        return weekly, five_hour, rates

    def positive(value, default):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    weekly = positive(config.get("weeklyPoolUsd"), weekly)
    five_hour = positive(config.get("fiveHourPoolUsd"), five_hour)
    custom = config.get("ratesPerMillion")
    if isinstance(custom, dict):
        for key in rates:
            rates[key] = positive(custom.get(key), rates[key])
    return weekly, five_hour, rates


_FRACTION = re.compile(r"\.(\d+)")


def parse_time(value):
    """Parse an ISO-8601 time to an aware datetime. Naive values are treated as UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 1e11 else value
        return datetime.fromtimestamp(seconds, timezone.utc)

    text = str(value).strip().replace("Z", "+00:00").replace("z", "+00:00")
    # fromisoformat before Python 3.11 only accepts 3 or 6 fractional digits.
    text = _FRACTION.sub(lambda m: "." + (m.group(1) + "000000")[:6], text, count=1)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def to_iso(moment):
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def empty_sum():
    return {"tokens": 0, "uncachedInput": 0, "cachedInput": 0, "cacheWrite": 0,
            "output": 0, "reasoning": 0, "calls": 0, "cost": 0.0}


def add_usage(total, uncached, cached, cache_write, output, reasoning):
    total["uncachedInput"] += uncached
    total["cachedInput"] += cached
    total["cacheWrite"] += cache_write
    total["output"] += output
    total["reasoning"] += reasoning  # a subset of output, so not part of "tokens"
    total["tokens"] += uncached + cached + cache_write + output
    total["calls"] += 1


def finish_sum(total, rates=None):
    """Round the token sums and price them: `cost` is the USD-equivalent quota weight."""
    rates = rates or DEFAULT_RATES
    cost = sum(total[key] * rates[key] for key in ("uncachedInput", "cachedInput", "cacheWrite", "output"))
    total["cost"] = round(cost / 1_000_000, 4)
    for key in SUM_KEYS:
        total[key] = int(round(total[key]))
    return total


def read_cache(userdata):
    """Antigravity usage cache written by T3's Usage page. Fast, but only as fresh as the last scan."""
    try:
        cache = json.loads((userdata / "usage-antigravity-cache-v1.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(cache, dict) or cache.get("version") != 1:
        return None  # unknown layout: do not guess at column meanings

    seen = set()
    records = []
    for database in (cache.get("databases") or {}).values():
        for row in (database or {}).get("c") or []:
            try:
                record_id = str(row[8])
                moment = parse_time(row[0])
                values = [float(row[index]) for index in (3, 4, 5, 6, 7)]
            except (IndexError, TypeError, ValueError):
                continue
            if record_id in seen or moment is None:
                continue
            seen.add(record_id)
            records.append((moment, *values))  # uncached, cached, cacheWrite, output, reasoning

    newest = max((record[0] for record in records), default=None)
    return {"records": records, "newest": newest}


def read_ledger(userdata):
    """T3's provider-turn ledger: written when each Antigravity turn ends, so it is fresher than the cache."""
    path = userdata / "statev2.sqlite"
    if not path.exists():
        return None

    query = (
        "SELECT t.status, t.started_at, t.completed_at, t.payload_json "
        "FROM orchestration_v2_projection_provider_turns t "
        "JOIN orchestration_v2_projection_provider_threads p "
        "ON p.provider_thread_id = t.provider_thread_id "
        "WHERE p.driver = 'antigravity'"
    )
    try:
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
        try:
            rows = connection.execute(query).fetchall()
        finally:
            connection.close()
    except sqlite3.Error:
        return None

    turns = []
    for status, started_at, completed_at, payload in rows:
        # Failed and interrupted turns still spend quota, so keep them when usage was captured.
        if status not in ("completed", "failed", "interrupted"):
            continue
        try:
            usage = json.loads(payload).get("turnTokenUsage")
        except (TypeError, ValueError, AttributeError):
            continue
        if not isinstance(usage, dict) or usage.get("usageStatus") == "unavailable":
            continue

        started = parse_time(started_at)
        finished = parse_time(completed_at) or started
        if finished is None:
            continue

        def number(key):
            value = usage.get(key)
            return float(value) if isinstance(value, (int, float)) else 0.0

        cached = number("cachedInputTokens")
        # Unlike the cache, the ledger's inputTokens already includes cached tokens.
        uncached = max(number("inputTokens") - cached, 0.0)
        turns.append({
            "started": started or finished,
            "when": finished,
            "values": (uncached, cached, number("cacheCreationTokens"),
                       number("outputTokens"), number("reasoningTokens")),
        })
    return turns


def personal_usage(cache, turns, start, end, rates=None):
    """This PC's usage in [start, end): the cache, plus ledger turns the cache has not seen yet."""
    total = empty_sum()
    sources = []
    cutoff = None

    if cache is not None:
        cutoff = cache["newest"]
        for moment, *values in cache["records"]:
            if start <= moment < end:
                add_usage(total, *values)
        sources.append("cache")

    if turns is not None:
        added = False
        for turn in turns:
            if not (start <= turn["when"] < end):
                continue
            # A turn that began before the cache's newest call is (mostly) already in the cache.
            if cutoff is not None and turn["started"] <= cutoff:
                continue
            add_usage(total, *turn["values"])
            added = True
        if added:
            sources.append("t3-events")

    return finish_sum(total, rates), "+".join(sources) or "none"


def dig(data, *keys):
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _is_antigravity_shell(env):
    """Antigravity agent subshells set a dummy loopback SSH_CONNECTION that makes `agy usage` think it is remote."""
    if env.get("ANTIGRAVITY_AGENT"):
        return True
    ssh_conn = str(env.get("SSH_CONNECTION") or "").strip()
    return ssh_conn.startswith("127.0.0.1 0 ") or ssh_conn.startswith("::1 0 ")


def _run_agy_once(exe, strip_ssh=False):
    env = None
    if strip_ssh:
        env = {k: v for k, v in os.environ.items() if k not in SSH_ENV_VARS}
    try:
        return subprocess.run(
            [exe, "usage", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            env=env,
        )
    except subprocess.TimeoutExpired:
        fail("agy usage timed out after 60 seconds.")
    except OSError as error:
        fail("Could not run agy usage: %s" % error)


def run_agy(exe):
    has_ssh = any(key in os.environ for key in SSH_ENV_VARS)
    strip_first = has_ssh and _is_antigravity_shell(os.environ)
    proc = _run_agy_once(exe, strip_ssh=strip_first)
    if proc.returncode != 0 and has_ssh and not strip_first:
        proc = _run_agy_once(exe, strip_ssh=True)

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        suffix = (": " + detail[0]) if detail else ""
        fail("agy usage exited with code %s%s" % (proc.returncode, suffix))

    text = proc.stdout
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        fail("agy usage did not return JSON. Sign in to Antigravity and try again.")
    try:
        return json.loads(text[start:end + 1])
    except ValueError as error:
        fail("Could not parse agy usage output: %s" % error)


def main():
    weekly_pool, five_hour_pool, rates = read_config()
    exe = find_agy()
    if not exe:
        fail("agy not found. Install Antigravity or enable the Antigravity provider in T3 Code.")

    data = run_agy(exe)
    raw_groups = dig(data, "command", "data", "groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        fail("agy usage returned no quota groups. Sign in to Antigravity and try again.")

    userdata = userdata_dir()
    cache = read_cache(userdata)
    turns = read_ledger(userdata)

    # Local token history only covers Gemini usage: attribute it to the Gemini group(s),
    # or to the first group if none is named that way.
    gemini = {i for i, g in enumerate(raw_groups) if "gemini" in str((g or {}).get("name", "")).lower()}
    attributed = gemini or {0}

    now = datetime.now(timezone.utc)
    groups = []
    for index, group in enumerate(raw_groups):
        windows = []
        for bucket in (group or {}).get("buckets") or []:
            five = bucket.get("window") == "5h"
            try:
                remaining = min(max(float(bucket.get("remaining_fraction", 0)), 0.0), 1.0)
            except (TypeError, ValueError):
                remaining = 0.0
            disabled = bool(bucket.get("disabled", False))
            reset = bucket.get("reset_time")
            capacity = five_hour_pool if five else weekly_pool

            used = 1 - remaining
            personal = finish_sum(empty_sum(), rates)
            personal_source = "none"
            personal_share = estimate = 0.0
            window_start = window_end = None

            if not disabled:
                end = parse_time(reset) or now
                start = end - (timedelta(hours=5) if five else timedelta(days=7))
                window_start, window_end = to_iso(start), to_iso(end)
                if index in attributed:
                    personal, personal_source = personal_usage(cache, turns, start, end, rates)
                    estimate = personal["cost"] / capacity
                    # One PC cannot have used more than the whole pool shows as used.
                    personal_share = round(min(estimate, used), 6)

            windows.append({
                "window": bucket.get("window", ""),
                "remaining": remaining,
                "used": used,
                "disabled": disabled,
                "resetsAt": reset,
                "windowStart": window_start,
                "windowEnd": window_end,
                "poolUsd": capacity,
                "personalShare": personal_share,
                "personalEstimate": round(estimate, 6),
                "personalCapped": estimate > used + 1e-9,
                "personalSource": personal_source,
                "personal": personal,
            })
        groups.append({"name": (group or {}).get("name", ""), "windows": windows})

    print(json.dumps({
        "checkedAt": to_iso(now),
        "weeklyPoolUsd": weekly_pool,
        "fiveHourPoolUsd": five_hour_pool,
        "ratesPerMillion": rates,
        "usageSource": len(cache["records"]) if cache is not None else 0,
        "groups": groups,
    }))


if __name__ == "__main__":
    main()
