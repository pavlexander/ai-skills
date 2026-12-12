#!/usr/bin/env python3
import glob
import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

DEFAULT_WEEKLY_POOL_TOKENS = 1_536_000_000
DEFAULT_FIVE_HOUR_POOL_TOKENS = 45_714_286


def find_agy():
    found = shutil.which("agy") or shutil.which("agy.exe")
    if found:
        return found

    here = os.path.dirname(os.path.abspath(__file__))
    patterns = [
        os.path.expanduser("~/.t3/tools/antigravity-acp/*/versions/*/agy.exe"),
        os.path.expanduser("~/.t3/tools/antigravity-acp/*/versions/*/agy"),
        os.path.expanduser("~/.local/bin/agy"),
        "/Applications/Antigravity.app/Contents/Resources/bin/agy",
        os.path.join(here, "..", "..", "..", "bin", "agy"),
    ]

    for pattern in patterns:
        for path in sorted(glob.glob(pattern), reverse=True):
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return None


def fail(message):
    print(json.dumps({"error": message}))
    raise SystemExit(1)


def read_config():
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(base, "config.json")
    if not os.path.exists(path):
        return DEFAULT_WEEKLY_POOL_TOKENS, DEFAULT_FIVE_HOUR_POOL_TOKENS

    with open(path, encoding="utf-8") as handle:
        config = json.load(handle)

    weekly = int(config.get("weeklyPoolTokens", DEFAULT_WEEKLY_POOL_TOKENS))
    five_hour = int(config.get("fiveHourPoolTokens") or round(weekly * 5 / 168))
    return weekly, five_hour


def parse_time(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def read_records():
    path = os.path.expanduser("~/.t3/userdata/usage-antigravity-cache-v1.json")
    if not os.path.exists(path):
        return None

    with open(path, encoding="utf-8") as handle:
        cache = json.load(handle)

    seen = set()
    records = []
    for database in cache.get("databases", {}).values():
        for row in database.get("c", []):
            record_id = str(row[8])
            if record_id in seen:
                continue
            seen.add(record_id)
            uncached = float(row[3])
            cached = float(row[4])
            cache_write = float(row[5])
            output = float(row[6])
            reasoning = float(row[7])
            records.append({
                "t": float(row[0]),
                "uncachedInput": uncached,
                "cachedInput": cached,
                "cacheWrite": cache_write,
                "output": output,
                "reasoning": reasoning,
                "total": uncached + cached + cache_write + output,
            })
    return records


def empty_sum():
    return {
        "tokens": 0,
        "uncachedInput": 0,
        "cachedInput": 0,
        "cacheWrite": 0,
        "output": 0,
        "reasoning": 0,
        "calls": 0,
    }


def sum_window(records, start, end):
    result = empty_sum()
    if records is None:
        return result

    start_ms = start.timestamp() * 1000
    end_ms = end.timestamp() * 1000
    for record in records:
        if start_ms <= record["t"] < end_ms:
            result["tokens"] += record["total"]
            result["uncachedInput"] += record["uncachedInput"]
            result["cachedInput"] += record["cachedInput"]
            result["cacheWrite"] += record["cacheWrite"]
            result["output"] += record["output"]
            result["reasoning"] += record["reasoning"]
            result["calls"] += 1

    for key in ("tokens", "uncachedInput", "cachedInput", "cacheWrite", "output", "reasoning"):
        result[key] = int(result[key])
    return result


def main():
    weekly_pool, five_hour_pool = read_config()
    exe = find_agy()
    if not exe:
        fail("agy not found. Install Antigravity or enable the Antigravity provider in T3 Code.")

    try:
        proc = subprocess.run(
            [exe, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception as error:
        fail("Could not run agy usage: %s" % error)

    if proc.returncode != 0:
        fail("agy usage exited with code %s" % proc.returncode)

    text = proc.stdout
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        fail("agy usage did not return JSON. Sign in to Antigravity and try again.")

    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError as error:
        fail("Could not parse agy usage output: %s" % error)

    records = read_records()
    groups = []

    for group in data.get("command", {}).get("data", {}).get("groups", []):
        windows = []
        for bucket in group.get("buckets", []):
            remaining = float(bucket.get("remaining_fraction", 0))
            disabled = bool(bucket.get("disabled", False))
            reset = bucket.get("reset_time")
            capacity = five_hour_pool if bucket.get("window") == "5h" else weekly_pool

            personal = empty_sum()
            personal_share = 0.0
            window_start = None
            window_end = None

            if not disabled:
                window_end_dt = parse_time(reset) or datetime.now(timezone.utc)
                window_start_dt = window_end_dt - (timedelta(hours=5) if bucket.get("window") == "5h" else timedelta(days=7))
                window_start = window_start_dt.isoformat().replace("+00:00", "Z")
                window_end = window_end_dt.isoformat().replace("+00:00", "Z")
                personal = sum_window(records, window_start_dt, window_end_dt)
                if capacity > 0:
                    personal_share = round(personal["tokens"] / capacity, 6)

            windows.append({
                "window": bucket.get("window", ""),
                "remaining": remaining,
                "used": 1 - remaining,
                "disabled": disabled,
                "resetsAt": reset,
                "windowStart": window_start,
                "windowEnd": window_end,
                "poolTokens": capacity,
                "personalShare": personal_share,
                "personal": personal,
            })
        groups.append({"name": group.get("name", ""), "windows": windows})

    print(json.dumps({
        "checkedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "weeklyPoolTokens": weekly_pool,
        "fiveHourPoolTokens": five_hour_pool,
        "usageSource": len(records) if records is not None else 0,
        "groups": groups,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
