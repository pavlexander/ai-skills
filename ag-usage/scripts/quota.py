#!/usr/bin/env python3
"""Print Antigravity quota (from `agy usage --json`) plus this PC's own token usage as JSON."""
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Quota is drained by token cost, not raw token count, so usage is weighed in USD-equivalent "cost
# units" at these per-million rates. Calibrated in Dec 2026 with controlled runs on
# gemini-4-neon-medium against `agy usage` readings: 2.88M fresh input tokens moved the weekly pool
# 1.82% (about $3/M against a ~$480 pool); output weighed about 3.5-8x a fresh token (list price is
# 5x); 7.95M cached reads barely moved it (at most ~0.05x a fresh token; two real cards fit 0.03x).
# Cache writes are priced like fresh input. Reasoning is part of output and is not priced again.
DEFAULT_RATES = {"uncachedInput": 3.0, "cachedInput": 0.09, "cacheWrite": 3.0, "output": 15.0}
RATE_KEYS = ("uncachedInput", "cachedInput", "cacheWrite", "output")
DEFAULT_WEEKLY_POOL_USD = 480.0
# The same spend moved the 5-hour bucket 3.45x as much as the weekly one, so a 5-hour pool holds
# about weekly / 3.45 (~$139) unless fiveHourPoolUsd is set.
FIVE_HOUR_DRAIN_RATIO = 3.45
# An earlier, reverted version shipped these values in config.json, and installers keep a user's
# config. They came from a different calibration, so they are treated as unset.
LEGACY_WEEKLY_POOL_USD = 580.0
LEGACY_FIVE_HOUR_POOL_USD = 130.0
LEGACY_CACHED_RATE = 0.15
SUM_KEYS = ("tokens", "uncachedInput", "cachedInput", "cacheWrite", "output", "reasoning")
SSH_ENV_VARS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
WINDOWS_USERS_ROOT = "/mnt/c/Users"
NOT_A_PERSON = {"public", "default", "default user", "all users", "defaultapppool", "wdagutilityaccount"}
# Usage older than this cannot fall in any quota window, so its conversation files are skipped.
LOOKBACK = timedelta(days=8)


def fail(message):
    print(json.dumps({"error": message}))
    raise SystemExit(1)


# ---------------------------------------------------------------------------- discovery

def is_wsl(env=None, proc_version=None):
    """True inside Windows Subsystem for Linux."""
    env = os.environ if env is None else env
    if env.get("WSL_DISTRO_NAME") or env.get("WSL_INTEROP"):
        return True
    if proc_version is None:
        try:
            proc_version = Path("/proc/version").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
    return "microsoft" in proc_version.lower()


def _wsl(env, wsl):
    return is_wsl(env) if wsl is None else wsl


def windows_user_homes(root=WINDOWS_USERS_ROOT):
    """Real user folders under C:\\Users as seen from WSL (no Public/Default, no junctions)."""
    try:
        entries = sorted(Path(root).iterdir())
    except OSError:
        return []
    homes = []
    for entry in entries:
        try:
            if entry.name.lower() in NOT_A_PERSON or entry.is_symlink() or not entry.is_dir():
                continue
        except OSError:
            continue
        homes.append(entry)
    return homes


def userdata_candidates(env=None, home=None, wsl=None, windows_root=WINDOWS_USERS_ROOT):
    """T3 Code data folders worth looking at, best guess first."""
    env = os.environ if env is None else env
    explicit = env.get("T3CODE_HOME")
    if explicit:
        return [Path(explicit).expanduser() / "userdata"]  # an explicit choice is never second-guessed
    home = Path.home() if home is None else Path(home)
    candidates = [home / ".t3" / "userdata"]
    if _wsl(env, wsl):
        # T3 Code often runs on the Windows side while the skill runs in WSL.
        candidates += [user / ".t3" / "userdata" for user in windows_user_homes(windows_root)]
    return candidates


def _last_activity(userdata):
    stamps = []
    for name in ("statev2.sqlite", "statev2.sqlite-wal", "usage-antigravity-cache-v1.json"):
        try:
            stamps.append((userdata / name).stat().st_mtime)
        except OSError:
            pass
    return max(stamps) if stamps else None


def userdata_dir(env=None, home=None, wsl=None, windows_root=WINDOWS_USERS_ROOT):
    """T3 Code's data folder: T3CODE_HOME, else ~/.t3, else (WSL) the most recently used Windows one."""
    candidates = userdata_candidates(env, home, wsl, windows_root)
    best, best_stamp = None, None
    for candidate in candidates:
        stamp = _last_activity(candidate)
        if stamp is not None and (best_stamp is None or stamp > best_stamp):
            best, best_stamp = candidate, stamp
    return best or candidates[0]


def owner_home(userdata):
    """The home folder of a standard <home>/.t3/userdata layout, else None."""
    userdata = Path(userdata)
    if userdata.name == "userdata" and userdata.parent.name == ".t3":
        return userdata.parent.parent
    return None


def data_homes(userdata, home=None):
    """Homes whose ~/.gemini may hold this person's Antigravity conversations: the current home and
    the home that owns the chosen T3 folder (under WSL, the Windows user T3 runs as). Other Windows
    accounts on the same PC are never read: they may belong to someone else sharing the pool."""
    homes = [Path.home() if home is None else Path(home)]
    owner = owner_home(userdata)
    if owner is not None and owner not in homes:
        homes.append(owner)
    return homes


def own_userdata_dirs(userdata, env=None, home=None):
    """The chosen T3 folder plus, when it is elsewhere (WSL picking Windows), this home's own one."""
    env = os.environ if env is None else env
    dirs = [Path(userdata)]
    if not env.get("T3CODE_HOME"):
        local = (Path.home() if home is None else Path(home)) / ".t3" / "userdata"
        if local not in dirs and local.is_dir():
            dirs.append(local)
    return dirs


def conversation_dirs(userdata_dirs, homes):
    """Antigravity's own per-conversation databases: T3's bundled agent, the IDE and the agy CLI."""
    patterns = []
    for userdata in userdata_dirs:
        patterns.append(str(Path(userdata) / "providers" / "antigravity" / "*" / "antigravity-acp" / "conversations"))
    for home in homes:
        patterns.append(str(Path(home) / ".gemini" / "antigravity" / "conversations"))
        patterns.append(str(Path(home) / ".gemini" / "antigravity-cli" / "conversations"))
    found = []
    for pattern in patterns:
        for path in sorted(glob.glob(pattern)):
            if os.path.isdir(path) and path not in found:
                found.append(path)
    return found


def find_agy(env=None, home=None, wsl=None, windows_root=WINDOWS_USERS_ROOT):
    for name in ("agy", "agy.exe"):
        found = shutil.which(name)
        if found:
            return found

    home = Path.home() if home is None else Path(home)
    here = Path(__file__).resolve().parent
    patterns = []
    for userdata in userdata_candidates(env, home, False):
        tools = userdata.parent / "tools" / "antigravity-acp"
        patterns += [str(tools / "*" / "versions" / "*" / "agy.exe"),
                     str(tools / "*" / "versions" / "*" / "agy")]
    patterns += [
        str(home / ".local" / "bin" / "agy"),
        str(home / "AppData" / "Local" / "agy" / "bin" / "agy.exe"),
        str(home / "AppData" / "Local" / "Programs" / "antigravity" / "**" / "agy.exe"),
        "/Applications/Antigravity.app/Contents/Resources/bin/agy",
        str(here.parents[2] / "bin" / "agy") if len(here.parents) > 2 else "",
    ]
    windows_patterns = []
    if _wsl(env, wsl):
        # A Windows agy.exe runs fine from WSL through interop. Fixed depths only: ** over /mnt/c is slow.
        for user in windows_user_homes(windows_root):
            windows_patterns += [
                str(user / ".t3" / "tools" / "antigravity-acp" / "*" / "versions" / "*" / "agy.exe"),
                str(user / "AppData" / "Local" / "agy" / "bin" / "agy.exe"),
                str(user / "AppData" / "Local" / "Programs" / "antigravity" / "bin" / "agy.exe"),
                str(user / "AppData" / "Local" / "Programs" / "antigravity" / "resources" / "bin" / "agy.exe"),
            ]

    def collect(pattern_list):
        candidates = []
        for pattern in pattern_list:
            if not pattern:
                continue
            for path in glob.glob(pattern, recursive=True):
                if os.path.isfile(path) and os.access(path, os.X_OK):
                    candidates.append(path)
        return candidates

    # A native build wins over a Windows one; within each, the newest build wins
    # (plain string order would rank 1.9.0 above 1.10.0).
    for candidates in (collect(patterns), collect(windows_patterns)):
        if candidates:
            return max(candidates, key=os.path.getmtime)
    return None


# ---------------------------------------------------------------------------- config & time

def _number(value, minimum_exclusive=True):
    """A finite number > 0 (or >= 0), else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    if value < 0 or (minimum_exclusive and value == 0):
        return None
    return value


def read_config():
    """(weekly pool, 5-hour pool, rates per million tokens), all in USD-equivalent cost units.

    Missing, malformed or legacy values fall back to the defaults. The token-based keys of older
    versions (weeklyPoolTokens, fiveHourPoolTokens) are ignored: a token count is not a cost.
    """
    weekly, five_hour, rates = DEFAULT_WEEKLY_POOL_USD, None, dict(DEFAULT_RATES)
    path = Path(__file__).resolve().parent.parent / "config.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        config = None
    if isinstance(config, dict):
        value = _number(config.get("weeklyPoolUsd"))
        if value is not None and value != LEGACY_WEEKLY_POOL_USD:
            weekly = value
        value = _number(config.get("fiveHourPoolUsd"))
        if value is not None and value != LEGACY_FIVE_HOUR_POOL_USD:
            five_hour = value
        custom = config.get("ratesPerMillion")
        if isinstance(custom, dict):
            for key in RATE_KEYS:
                value = _number(custom.get(key), minimum_exclusive=False)
                if value is not None and not (key == "cachedInput" and value == LEGACY_CACHED_RATE):
                    rates[key] = value
    if five_hour is None:
        five_hour = round(weekly / FIVE_HOUR_DRAIN_RATIO, 2)
    return weekly, five_hour, rates


def usage_cost(total, rates):
    """USD-equivalent cost of a usage sum (reasoning is inside output, so it is not priced again)."""
    return sum(total[key] * rates[key] for key in RATE_KEYS) / 1_000_000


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


def model_family(name):
    """Which quota group a model draws from: 'claude-gpt' or 'gemini' (also for unknown models)."""
    return "claude-gpt" if re.search(r"claude|gpt", str(name or ""), re.IGNORECASE) else "gemini"


def group_family(name):
    text = str(name or "").lower()
    if "gemini" in text:
        return "gemini"
    if "claude" in text or "gpt" in text:
        return "claude-gpt"
    return None


# ---------------------------------------------------------------------------- per-call records

def empty_sum():
    return {"tokens": 0, "uncachedInput": 0, "cachedInput": 0, "cacheWrite": 0,
            "output": 0, "reasoning": 0, "calls": 0, "turns": 0}


def add_usage(total, uncached, cached, cache_write, output, reasoning, unit="calls"):
    total["uncachedInput"] += uncached
    total["cachedInput"] += cached
    total["cacheWrite"] += cache_write
    total["output"] += output
    total["reasoning"] += reasoning  # a subset of output, so not part of "tokens"
    total["tokens"] += uncached + cached + cache_write + output
    total[unit] += 1


def finish_sum(total):
    for key in SUM_KEYS:
        total[key] = int(round(total[key]))
    return total


def make_record(record_id, when, values, model):
    return {"id": record_id, "when": when, "values": tuple(values), "family": model_family(model)}


def _varint(data, index):
    result = shift = 0
    while True:
        if index >= len(data) or shift > 63:
            raise ValueError("truncated varint")
        byte = data[index]
        index += 1
        result |= (byte & 0x7F) << shift
        if byte < 0x80:
            return result, index
        shift += 7


def pb_fields(data):
    """First value of each (field, wire type) in one protobuf message: ints for varints, bytes otherwise."""
    fields = {}
    index, size = 0, len(data)
    while index < size:
        key, index = _varint(data, index)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, index = _varint(data, index)
        elif wire == 2:
            length, index = _varint(data, index)
            value = bytes(data[index:index + length])
            index += length
            if index > size:
                raise ValueError("truncated field")
        elif wire == 1:
            value, index = None, index + 8
        elif wire == 5:
            value, index = None, index + 4
        else:
            raise ValueError("unsupported wire type %d" % wire)
        fields.setdefault((field, wire), value)
    return fields


def _pb_time(raw):
    if not raw:
        return None
    fields = pb_fields(raw)
    seconds = fields.get((1, 0))
    if not seconds or not 1e9 < seconds < 1e10:
        return None
    return datetime.fromtimestamp(seconds + (fields.get((2, 0)) or 0) / 1e9, timezone.utc)


def parse_step(metadata):
    """One model call from an Antigravity `steps.metadata` blob, or None for steps that are not calls.

    Layout (matches what T3's Usage page reads): field 7 is the step's completion time (8, then 1, as
    fallbacks); field 9 is the call's usage: 1 model enum, 2 uncached input, 5 cached input, 3 output
    (reasoning included), 9 reasoning, 11 (or 7) the response id.
    """
    top = pb_fields(metadata)
    raw_usage = top.get((9, 2))
    if not raw_usage:
        return None
    usage = pb_fields(raw_usage)
    if not any((key, 0) in usage for key in (2, 3, 5)):
        return None
    when = _pb_time(top.get((7, 2))) or _pb_time(top.get((8, 2))) or _pb_time(top.get((1, 2)))
    if when is None:
        return None
    raw_id = usage.get((11, 2)) or usage.get((7, 2))
    return {
        "id": raw_id.decode("utf-8", "replace") if raw_id else None,
        "when": when,
        "model": usage.get((1, 0)),
        "values": (float(usage.get((2, 0)) or 0), float(usage.get((5, 0)) or 0), 0.0,
                   float(usage.get((3, 0)) or 0), float(usage.get((9, 0)) or 0)),
    }


def _model_names(connection):
    """Model enum -> name (e.g. 1535 -> gemini-4-neon) from a conversation's gen_metadata."""
    names = {}
    try:
        rows = connection.execute("SELECT data FROM gen_metadata").fetchall()
    except sqlite3.Error:
        return names
    for (data,) in rows:
        try:
            meta = pb_fields(pb_fields(data or b"").get((1, 2)) or b"")
        except ValueError:
            continue
        enum, name = meta.get((3, 0)), meta.get((19, 2)) or meta.get((21, 2))
        if enum is not None and name:
            names.setdefault(enum, name.decode("utf-8", "replace"))
    return names


def _open_readonly(path, immutable=False):
    # immutable=1 skips SQLite's locking and shared memory, which is much faster (and sometimes the only
    # thing that works) on /mnt/c under WSL, but it ignores the write-ahead log.
    options = "?immutable=1" if immutable else "?mode=ro"
    return sqlite3.connect(Path(path).as_uri() + options, uri=True, timeout=3)


def _has_wal(path):
    try:
        return os.path.getsize(str(path) + "-wal") > 0
    except OSError:
        return False


def _read_conversation(path):
    """(rows, model names) of one conversation database; None if it cannot be read."""
    query = "SELECT idx, metadata FROM steps"
    # Without pending write-ahead log content the immutable read sees everything.
    for immutable in ((False,) if _has_wal(path) else (True, False)):
        try:
            connection = _open_readonly(path, immutable)
            try:
                return connection.execute(query).fetchall(), _model_names(connection)
            finally:
                connection.close()
        except sqlite3.Error:
            pass
    # Some file systems (e.g. /mnt/c under WSL) refuse SQLite's shared-memory locking. Read a private
    # copy of the database and its write-ahead log instead; conversation files are small.
    try:
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch) / "conversation.db"
            shutil.copyfile(path, copy)
            if os.path.exists(path + "-wal"):
                shutil.copyfile(path + "-wal", str(copy) + "-wal")
            connection = sqlite3.connect(str(copy), timeout=3)
            try:
                return connection.execute(query).fetchall(), _model_names(connection)
            finally:
                connection.close()
    except (OSError, sqlite3.Error):
        return None


def read_conversations(directories, since=None):
    """Per-call usage straight from Antigravity's conversation databases.

    These hold every model call, including the turns T3's ledger marks as "unavailable" and the calls
    the usage cache has not scanned yet. Returns None when no database could be read.
    """
    records = {}
    read = 0
    for directory in directories:
        for path in sorted(glob.glob(os.path.join(directory, "*.db"))):
            if since is not None:
                stamps = []
                for name in (path, path + "-wal"):
                    try:
                        stamps.append(os.path.getmtime(name))
                    except OSError:
                        pass
                if not stamps or max(stamps) < since.timestamp():
                    continue  # untouched since before any window we show
            result = _read_conversation(path)
            if result is None:
                continue
            rows, names = result
            read += 1
            for idx, metadata in rows:
                try:
                    call = parse_step(metadata) if metadata else None
                except (ValueError, TypeError, OverflowError, OSError):
                    continue
                if call is None or (since is not None and call["when"] < since):
                    continue
                # Subagent calls can appear in two conversations: the response id dedupes them.
                record_id = call["id"] or "%s#%s" % (path, idx)
                if record_id not in records:
                    records[record_id] = make_record(
                        record_id, call["when"], call["values"], names.get(call["model"], ""))
    if not read:
        return None
    return {"records": list(records.values()), "databases": read}


def read_cache(userdata):
    """Antigravity usage cache written by T3's Usage page. Fast, but only as fresh as the last scan."""
    try:
        cache = json.loads((userdata / "usage-antigravity-cache-v1.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(cache, dict) or cache.get("version") != 1:
        return None  # unknown layout: do not guess at column meanings

    strings = cache.get("strings") if isinstance(cache.get("strings"), list) else []
    records = {}
    for database in (cache.get("databases") or {}).values():
        for row in (database or {}).get("c") or []:
            try:
                # "antigravity:11:<response id>": the bare id matches the conversation databases.
                record_id = str(row[8]).split(":")[-1]
                moment = parse_time(row[0])
                values = [float(row[index]) for index in (3, 4, 5, 6, 7)]  # uncached, cached, write, output, reasoning
            except (IndexError, TypeError, ValueError):
                continue
            if record_id in records or moment is None:
                continue
            model = row[1]
            model = strings[model] if isinstance(model, int) and 0 <= model < len(strings) else ""
            records[record_id] = make_record(record_id, moment, values, model)

    records = list(records.values())
    return {"records": records, "newest": max((r["when"] for r in records), default=None)}


def merge_calls(*sources):
    """Union of per-call records by response id; earlier sources win."""
    merged = {}
    for source in sources:
        for record in (source or {}).get("records") or []:
            merged.setdefault(record["id"], record)
    return list(merged.values())


# ---------------------------------------------------------------------------- T3 ledger

def read_ledger(userdata):
    """T3's provider-turn ledger: written when each Antigravity turn ends. Usage is per turn, not per call."""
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
    rows = None
    # T3 keeps this database open; on /mnt/c under WSL the normal read-only open fails with a disk
    # I/O error, so fall back to an immutable read (it misses turns still in the write-ahead log).
    for immutable in (False, True):
        try:
            connection = _open_readonly(path, immutable)
            try:
                rows = connection.execute(query).fetchall()
            finally:
                connection.close()
            break
        except sqlite3.Error:
            continue
    if rows is None:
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
        if not isinstance(usage, dict):
            continue

        started = parse_time(started_at)
        finished = parse_time(completed_at) or started
        if finished is None:
            continue

        def number(key):
            value = usage.get(key)
            return float(value) if isinstance(value, (int, float)) else 0.0

        models = usage.get("models") if isinstance(usage.get("models"), list) else []
        cached = number("cachedInputTokens")
        # Unlike the cache, the ledger's inputTokens already includes cached tokens.
        uncached = max(number("inputTokens") - cached, 0.0)
        turns.append({
            "started": started or finished,
            "when": finished,
            # T3 could not capture usage for these turns; they still spent quota.
            "unavailable": usage.get("usageStatus") == "unavailable",
            "family": model_family(" ".join(str(m) for m in models)),
            "values": (uncached, cached, number("cacheCreationTokens"),
                       number("outputTokens"), number("reasoningTokens")),
        })
    return turns


# ---------------------------------------------------------------------------- totals

def personal_usage(calls, turns, start, end, family="gemini", sources=()):
    """This PC's usage in [start, end) for one quota family.

    `calls` are per-call records (conversation databases and/or the usage cache). Ledger `turns` only
    fill the gap after the newest known call. Returns (total, source label, skipped turns), where
    skipped turns ended in the window after the newest known call but have no usage data: the total
    is then a lower bound. Skipped is None when the ledger could not be read at all.
    """
    total = empty_sum()
    labels = list(sources)
    newest = None
    for record in calls or []:
        if newest is None or record["when"] > newest:
            newest = record["when"]
        if record["family"] == family and start <= record["when"] < end:
            add_usage(total, *record["values"])

    skipped = None
    if turns is not None:
        skipped = 0
        added = False
        for turn in turns:
            if turn["family"] != family or not (start <= turn["when"] < end):
                continue
            # A turn that began before the newest known call is (mostly) already counted.
            if newest is not None and turn["started"] <= newest:
                continue
            if turn["unavailable"]:
                skipped += 1
                continue
            add_usage(total, *turn["values"], unit="turns")
            added = True
        if added:
            labels.append("t3-events")

    return finish_sum(total), "+".join(labels) or "none", skipped


# ---------------------------------------------------------------------------- agy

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


# ---------------------------------------------------------------------------- main

def window_bounds(bucket, now):
    """[start, end) of a quota bucket's current window, or None when it is paused."""
    if not isinstance(bucket, dict) or bucket.get("disabled"):
        return None
    end = parse_time(bucket.get("reset_time")) or now
    return end - (timedelta(hours=5) if bucket.get("window") == "5h" else timedelta(days=7)), end


def main():
    weekly_pool, five_hour_pool, rates = read_config()
    exe = find_agy()
    if not exe:
        fail("agy not found. Install Antigravity or enable the Antigravity provider in T3 Code.")

    data = run_agy(exe)
    raw_groups = dig(data, "command", "data", "groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        fail("agy usage returned no quota groups. Sign in to Antigravity and try again.")

    now = datetime.now(timezone.utc)
    starts = [bounds[0] for group in raw_groups for bucket in (group or {}).get("buckets") or []
              for bounds in [window_bounds(bucket, now)] if bounds]
    since = max(min(starts, default=now - LOOKBACK), now - LOOKBACK)
    userdata = userdata_dir()
    directories = conversation_dirs(own_userdata_dirs(userdata), data_homes(userdata))
    conversations = read_conversations(directories, since=since)
    cache = read_cache(userdata)
    turns = read_ledger(userdata)
    calls = merge_calls(conversations, cache)
    sources = [name for name, found in (("conversations", conversations), ("cache", cache)) if found is not None]
    seen_families = {record["family"] for record in calls} | {turn["family"] for turn in turns or []}

    # Each group gets the calls of its own models. If no group is named after Gemini, the first one
    # takes the Gemini calls (they are nearly all of the local history).
    families = {i: group_family((g or {}).get("name")) for i, g in enumerate(raw_groups)}
    if "gemini" not in families.values():
        families[0] = "gemini"
    # A non-Gemini group with no local calls at all shows the pool only, rather than "0% yours".
    families = {i: f for i, f in families.items() if f == "gemini" or f in seen_families}

    groups = []
    for index, group in enumerate(raw_groups):
        family = families.get(index)
        windows = []
        for bucket in (group or {}).get("buckets") or []:
            try:
                remaining = min(max(float(bucket.get("remaining_fraction", 0)), 0.0), 1.0)
            except (TypeError, ValueError):
                remaining = 0.0
            disabled = bool(bucket.get("disabled", False))
            reset = bucket.get("reset_time")
            capacity = five_hour_pool if bucket.get("window") == "5h" else weekly_pool  # USD-equivalent

            personal = finish_sum(empty_sum())
            personal_source = "none"
            personal_share = cost = 0.0
            skipped = None
            window_start = window_end = None

            bounds = window_bounds(bucket, now)
            if bounds:
                start, end = bounds
                window_start, window_end = to_iso(start), to_iso(end)
                if family is not None:
                    personal, personal_source, skipped = personal_usage(
                        calls, turns, start, end, family, sources)
                    cost = usage_cost(personal, rates)
                    # Not capped here: the card caps the shown share at the pool's used fraction.
                    personal_share = round(cost / capacity, 6) if capacity > 0 else 0.0
            personal["cost"] = round(cost, 4)

            # Lower bound: turns without usage data, or only the cache (as old as T3's last scan).
            lower_bound = personal_source != "none" and (
                bool(skipped) or ("conversations" not in personal_source and turns is None))
            windows.append({
                "window": bucket.get("window", ""),
                "remaining": remaining,
                "used": 1 - remaining,
                "disabled": disabled,
                "resetsAt": reset,
                "windowStart": window_start,
                "windowEnd": window_end,
                "poolUsd": capacity,
                "personalShare": personal_share,
                "personalSource": personal_source,
                "personalLowerBound": lower_bound,
                "skippedTurns": skipped,
                "personal": personal,
            })
        groups.append({"name": (group or {}).get("name", ""), "windows": windows})

    print(json.dumps({
        "checkedAt": to_iso(now),
        "weeklyPoolUsd": weekly_pool,
        "fiveHourPoolUsd": five_hour_pool,
        "ratesPerMillion": rates,
        "usageSource": len(calls),
        "usageSources": {
            "conversationDatabases": conversations["databases"] if conversations else 0,
            "conversationCalls": len(conversations["records"]) if conversations else 0,
            "cacheCalls": len(cache["records"]) if cache else 0,
            "ledgerTurns": len(turns) if turns is not None else None,
        },
        "groups": groups,
    }))


if __name__ == "__main__":
    main()
