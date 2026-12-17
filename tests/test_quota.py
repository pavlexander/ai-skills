"""Tests for ag-usage/scripts/quota.py. Run: python -m unittest discover -s tests"""
import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("quota", ROOT / "ag-usage" / "scripts" / "quota.py")
quota = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(quota)

UTC = timezone.utc
START = datetime(2026, 12, 5, 21, 53, tzinfo=UTC)
END = START + timedelta(days=7)


def iso(moment):
    return moment.isoformat().replace("+00:00", "Z")


def make_t3(home, cache_rows=None, turns=None, threads=None, cache_version=1):
    userdata = Path(home) / "userdata"
    userdata.mkdir(parents=True, exist_ok=True)
    if cache_rows is not None:
        rows = [[int(m.timestamp() * 1000), 0, 1, *vals, rid, 0, 0, 0, []] for m, rid, vals in cache_rows]
        (userdata / "usage-antigravity-cache-v1.json").write_text(json.dumps({
            "version": cache_version, "strings": [],
            "databases": {"a.db": {"c": rows}, "b.db": {"c": rows}},  # same ids twice: must dedupe
        }))
    if turns is not None:
        db = sqlite3.connect(userdata / "statev2.sqlite")
        db.execute("CREATE TABLE orchestration_v2_projection_provider_threads "
                   "(provider_thread_id TEXT, driver TEXT)")
        db.execute("CREATE TABLE orchestration_v2_projection_provider_turns "
                   "(provider_turn_id TEXT, provider_thread_id TEXT, status TEXT, "
                   "started_at TEXT, completed_at TEXT, payload_json TEXT)")
        for thread, driver in (threads or {"pt-ag": "antigravity", "pt-other": "claudeAgent"}).items():
            db.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?, ?)", (thread, driver))
        for index, (thread, status, started, completed, usage) in enumerate(turns):
            payload = {"turnTokenUsage": usage} if usage is not None else {}
            db.execute("INSERT INTO orchestration_v2_projection_provider_turns VALUES (?,?,?,?,?,?)",
                       (f"t{index}", thread, status, started, completed, json.dumps(payload)))
        db.commit()
        db.close()
    return userdata


def usage(inp, cached, out, reasoning=0, status="complete", models=None):
    return {"inputTokens": inp, "cachedInputTokens": cached, "outputTokens": out,
            "reasoningTokens": reasoning, "cacheCreationTokens": 0, "usageStatus": status,
            "models": models or ["gemini-4-neon-xhigh"]}


def pb_varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def pb(*fields):
    """Encode (field, value) pairs: ints as varints, bytes/str as length-delimited."""
    out = b""
    for field, value in fields:
        if isinstance(value, int):
            out += pb_varint(field << 3) + pb_varint(value)
        else:
            raw = value.encode() if isinstance(value, str) else value
            out += pb_varint(field << 3 | 2) + pb_varint(len(raw)) + raw
    return out


def pb_time(moment):
    seconds = int(moment.timestamp())
    return pb((1, seconds), (2, int((moment.timestamp() - seconds) * 1e9)))


def step(moment, response_id, uncached, cached, output, reasoning=0, model=1535):
    """A steps.metadata blob shaped like Antigravity's: 7 = completion time, 9 = usage."""
    call = pb((1, model), (2, uncached), (3, output), (5, cached), (6, 24), (7, response_id),
              (9, reasoning), (10, output - reasoning), (11, response_id))
    return pb((1, pb_time(moment - timedelta(seconds=5))), (3, 2), (7, pb_time(moment)),
              (8, pb_time(moment)), (9, call), (11, model))


def make_conversation(directory, name, steps, models=((1535, "gemini-4-neon"),)):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(directory / name)
    db.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, metadata BLOB)")
    db.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
    for index, metadata in enumerate(steps):
        db.execute("INSERT INTO steps VALUES (?, 15, ?)", (index, metadata))
    for index, (enum, model) in enumerate(models):
        db.execute("INSERT INTO gen_metadata VALUES (?, ?)", (index, pb((1, pb((3, enum), (19, model))))))
    db.commit()
    db.close()
    return directory


def gemini(calls, turns, sources=(), start=START, end=END):
    return quota.personal_usage(calls, turns, start, end, "gemini", sources)


class ParseTime(unittest.TestCase):
    def test_formats(self):
        expect = datetime(2026, 12, 12, 21, 53, 0, 500000, tzinfo=UTC)
        for text in ("2026-12-12T21:53:00.5Z", "2026-12-12T21:53:00.500Z",
                     "2026-12-12T23:53:00.5+02:00", "2026-12-12T21:53:00.5000000Z"):
            self.assertEqual(quota.parse_time(text), expect, text)

    def test_naive_is_utc_and_bad_is_none(self):
        self.assertEqual(quota.parse_time("2026-12-12T21:53:00"), datetime(2026, 12, 12, 21, 53, tzinfo=UTC))
        self.assertIsNone(quota.parse_time("not a time"))
        self.assertIsNone(quota.parse_time(None))
        self.assertIsNone(quota.parse_time(""))


class Usage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_ledger_input_includes_cached_and_filters(self):
        mid = START + timedelta(days=1)
        userdata = make_t3(self.tmp.name, turns=[
            ("pt-ag", "completed", iso(mid), iso(mid), usage(1000, 900, 50, 20)),
            ("pt-ag", "failed", iso(mid), iso(mid), usage(200, 100, 10, status="partial")),
            ("pt-ag", "completed", iso(mid), iso(mid), usage(999, 0, 9, status="unavailable")),
            ("pt-ag", "running", iso(mid), None, usage(5, 0, 5)),
            ("pt-other", "completed", iso(mid), iso(mid), usage(777, 0, 7)),
            ("pt-ag", "completed", iso(START - timedelta(hours=1)), iso(START - timedelta(hours=1)), usage(5, 0, 5)),
        ])
        total, source, skipped = gemini(None, quota.read_ledger(userdata))
        self.assertEqual(source, "t3-events")
        self.assertEqual((total["calls"], total["turns"]), (0, 2))  # ledger rows are turns, not calls
        self.assertEqual(skipped, 1)  # the "unavailable" turn spent quota but has no numbers
        self.assertEqual(total["cachedInput"], 1000)
        self.assertEqual(total["uncachedInput"], 100 + 100)
        self.assertEqual(total["output"], 60)
        self.assertEqual(total["reasoning"], 20)
        self.assertEqual(total["tokens"], 1000 + 200 + 60)  # input (with cached) + output, not cached twice

    def test_merge_adds_only_turns_newer_than_the_newest_call(self):
        t0 = START + timedelta(days=1)
        cutoff = t0 + timedelta(hours=1)
        userdata = make_t3(
            self.tmp.name,
            cache_rows=[(t0, "antigravity:11:r1", (10, 100, 0, 5, 2)), (cutoff, "antigravity:11:r2", (10, 100, 0, 5, 2))],
            turns=[
                # already represented by the calls: starts before the newest one
                ("pt-ag", "completed", iso(t0), iso(cutoff + timedelta(minutes=5)), usage(110, 100, 5)),
                ("pt-ag", "completed", iso(t0), iso(cutoff + timedelta(minutes=6)), usage(1, 0, 1, status="unavailable")),
                # fresh turns nothing else has seen yet
                ("pt-ag", "completed", iso(cutoff + timedelta(minutes=30)), iso(cutoff + timedelta(hours=1)),
                 usage(1100, 1000, 50)),
                ("pt-ag", "completed", iso(cutoff + timedelta(minutes=40)), iso(cutoff + timedelta(hours=2)),
                 usage(1, 0, 1, status="unavailable")),
            ])
        cache = quota.read_cache(userdata)
        total, source, skipped = gemini(quota.merge_calls(cache), quota.read_ledger(userdata), ["cache"])
        self.assertEqual(source, "cache+t3-events")
        self.assertEqual((total["calls"], total["turns"]), (2, 1))  # 2 deduped cache calls + 1 fresh turn
        self.assertEqual(total["tokens"], 2 * (10 + 100 + 5) + (1100 + 50))
        self.assertEqual(skipped, 1)  # only the uncovered unavailable turn

    def test_cache_alone_dedupes_and_windows(self):
        inside, outside = START + timedelta(hours=2), END + timedelta(hours=2)
        userdata = make_t3(self.tmp.name, cache_rows=[
            (inside, "a", (1, 2, 3, 4, 5)), (outside, "b", (100, 100, 100, 100, 100))])
        total, source, skipped = gemini(quota.merge_calls(quota.read_cache(userdata)), None, ["cache"])
        self.assertEqual(source, "cache")
        self.assertIsNone(skipped)  # no ledger: unknown, not zero
        self.assertEqual((total["calls"], total["tokens"], total["reasoning"]), (1, 1 + 2 + 3 + 4, 5))

    def test_unknown_cache_version_is_ignored(self):
        userdata = make_t3(self.tmp.name, cache_rows=[(START, "a", (1, 1, 1, 1, 1))], cache_version=2)
        self.assertIsNone(quota.read_cache(userdata))

    def test_corrupt_cache_and_missing_files(self):
        userdata = Path(self.tmp.name) / "userdata"
        userdata.mkdir()
        (userdata / "usage-antigravity-cache-v1.json").write_text("{not json")
        self.assertIsNone(quota.read_cache(userdata))
        self.assertIsNone(quota.read_ledger(userdata))
        self.assertIsNone(quota.read_conversations([str(userdata)]))
        self.assertEqual(gemini(None, None)[1], "none")

    def test_naive_ledger_timestamps_do_not_crash(self):
        userdata = make_t3(self.tmp.name, turns=[
            ("pt-ag", "completed", "2026-12-06T10:00:00", "2026-12-06T10:05:00", usage(100, 40, 10))])
        total, _, _ = gemini(None, quota.read_ledger(userdata))
        self.assertEqual(total["tokens"], 110)


class Conversations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_parse_step_reads_usage_by_field_path(self):
        when = START + timedelta(hours=1, microseconds=500000)
        # An id that happens to parse as a protobuf message must still come back as text.
        call = quota.parse_step(step(when, "GUgv-rcDqLvd", 40543, 1200, 620, 413))
        self.assertEqual(call["id"], "GUgv-rcDqLvd")
        self.assertEqual(call["values"], (40543, 1200, 0, 620, 413))
        self.assertEqual(call["model"], 1535)
        self.assertLess(abs((call["when"] - when).total_seconds()), 0.001)
        self.assertIsNone(quota.parse_step(pb((1, pb_time(when)), (3, 4))))  # not a model call
        with self.assertRaises(ValueError):
            quota.parse_step(b"\x0a\xff")  # truncated

    def test_reads_dedupes_and_attributes_by_model(self):
        mid = START + timedelta(days=1)
        a = make_conversation(Path(self.tmp.name) / "t3", "a.db", [
            step(mid, "r1", 100, 1000, 10, 4),
            step(mid + timedelta(minutes=1), "r2", 200, 0, 20),
            step(START - timedelta(days=3), "old", 9, 9, 9),
            b"\x0a\xff",  # corrupt row: skipped, not fatal
            pb((3, 4)),  # user input step: no usage
        ])
        b = make_conversation(Path(self.tmp.name) / "ide", "b.db", [
            step(mid, "r1", 100, 1000, 10, 4),  # the same call seen from a parent conversation
            step(mid + timedelta(minutes=2), "c1", 7, 0, 3, model=1600),
        ], models=((1535, "gemini-4-neon"), (1600, "claude-opus-5-5")))
        read = quota.read_conversations([str(a), str(b), str(Path(self.tmp.name) / "missing")],
                                        since=START - timedelta(days=1))
        self.assertEqual(read["databases"], 2)
        self.assertEqual(sorted(r["id"] for r in read["records"]), ["c1", "r1", "r2"])

        total, source, skipped = gemini(quota.merge_calls(read), None, ["conversations"])
        self.assertEqual(source, "conversations")
        self.assertEqual((total["calls"], total["tokens"], total["reasoning"]), (2, 1110 + 220, 4))
        claude, _, _ = quota.personal_usage(quota.merge_calls(read), None, START, END, "claude-gpt")
        self.assertEqual((claude["calls"], claude["tokens"]), (1, 10))

    def test_conversations_win_over_cache_and_cover_unavailable_turns(self):
        mid = START + timedelta(days=1)
        conv = make_conversation(Path(self.tmp.name) / "conv", "a.db", [
            step(mid, "r1", 100, 1000, 10),
            step(mid + timedelta(minutes=10), "r2", 300, 3000, 30),  # newer than the cache's last scan
        ])
        # The cache saw r1 (with a wrong, later time) and a call whose conversation file is gone.
        userdata = make_t3(self.tmp.name, cache_rows=[
            (mid + timedelta(hours=2), "antigravity:11:r1", (100, 1000, 0, 10, 0)),
            (mid - timedelta(hours=1), "antigravity:11:gone", (1, 1, 0, 1, 0)),
        ], turns=[
            # T3 lost the usage of this turn, but its call r2 is in the conversation database
            ("pt-ag", "completed", iso(mid + timedelta(minutes=5)), iso(mid + timedelta(minutes=11)),
             usage(0, 0, 0, status="unavailable")),
        ])
        calls = quota.merge_calls(quota.read_conversations([str(conv)]), quota.read_cache(userdata))
        total, source, skipped = gemini(calls, quota.read_ledger(userdata), ["conversations", "cache"])
        self.assertEqual(source, "conversations+cache")
        self.assertEqual(total["calls"], 3)
        self.assertEqual(total["tokens"], 1110 + 3330 + 3)
        self.assertEqual(skipped, 0)
        # Not double counted outside the window either: r1 keeps its true time.
        early, _, _ = gemini(calls, None, start=mid + timedelta(hours=1))
        self.assertEqual(early["calls"], 0)


class Discovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def touch(self, path, age=0):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        os.chmod(path, 0o755)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def test_t3_home_and_newest_agy(self):
        home = self.root / "t3home"
        old = self.touch(home / "tools" / "antigravity-acp" / "x" / "versions" / "1.9.0" / "agy.exe", 100)
        new = self.touch(home / "tools" / "antigravity-acp" / "x" / "versions" / "1.10.0" / "agy.exe")
        env = {"T3CODE_HOME": str(home)}
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(quota.userdata_dir(env=env), home / "userdata")
            self.assertEqual(Path(quota.find_agy(env=env, home=self.root / "nobody", wsl=False)), new)
        self.assertNotEqual(old, new)

    def test_is_wsl(self):
        self.assertTrue(quota.is_wsl({"WSL_DISTRO_NAME": "Ubuntu"}, ""))
        self.assertTrue(quota.is_wsl({}, "Linux version 6.6.87.2-microsoft-standard-WSL2"))
        self.assertFalse(quota.is_wsl({}, "Linux version 6.8.0-45-generic (buildd@lcy02)"))

    def test_wsl_picks_most_recently_used_t3_folder(self):
        linux_home = self.root / "home" / "me"
        users = self.root / "Users"
        (linux_home / ".t3" / "userdata").mkdir(parents=True)  # exists, but T3 never ran here
        self.touch(users / "Alice" / ".t3" / "userdata" / "statev2.sqlite", 3600)
        self.touch(users / "Bob" / ".t3" / "userdata" / "usage-antigravity-cache-v1.json", 60)
        self.touch(users / "Public" / ".t3" / "userdata" / "statev2.sqlite")  # not a person
        (users / "Default").mkdir()
        args = dict(env={}, home=linux_home, wsl=True, windows_root=str(users))
        self.assertEqual(quota.userdata_candidates(**args), [
            linux_home / ".t3" / "userdata", users / "Alice" / ".t3" / "userdata", users / "Bob" / ".t3" / "userdata"])
        self.assertEqual(quota.userdata_dir(**args), users / "Bob" / ".t3" / "userdata")

        # Fresh Linux-side T3 data wins over older Windows data.
        self.touch(linux_home / ".t3" / "userdata" / "statev2.sqlite-wal")
        self.assertEqual(quota.userdata_dir(**args), linux_home / ".t3" / "userdata")
        # Outside WSL, and with T3CODE_HOME, Windows folders are never considered.
        self.assertEqual(quota.userdata_candidates(env={}, home=linux_home, wsl=False, windows_root=str(users)),
                         [linux_home / ".t3" / "userdata"])
        self.assertEqual(quota.userdata_candidates(env={"T3CODE_HOME": str(self.root / "x")}, home=linux_home,
                                                   wsl=True, windows_root=str(users)), [self.root / "x" / "userdata"])

    def test_wsl_conversation_dirs_and_windows_agy(self):
        linux_home = self.root / "home" / "me"
        users = self.root / "Users"
        userdata = users / "Bob" / ".t3" / "userdata"
        conv = userdata / "providers" / "antigravity" / "abc" / "antigravity-acp" / "conversations"
        ide = users / "Bob" / ".gemini" / "antigravity" / "conversations"
        cli = linux_home / ".gemini" / "antigravity-cli" / "conversations"
        for path in (conv, ide, cli):
            path.mkdir(parents=True)
        # Another Windows account with its own Antigravity data must not be counted as this person's.
        alice = users / "Alice" / ".gemini" / "antigravity" / "conversations"
        alice_t3 = users / "Alice" / ".t3" / "userdata" / "providers" / "antigravity" / "x" / "antigravity-acp" / "conversations"
        for path in (alice, alice_t3):
            path.mkdir(parents=True)
        homes = quota.data_homes(userdata, home=linux_home)
        self.assertEqual(homes, [linux_home, users / "Bob"])
        dirs = quota.own_userdata_dirs(userdata, env={}, home=linux_home)
        self.assertEqual(dirs, [userdata])  # no Linux-side T3 folder here
        self.assertEqual(quota.conversation_dirs(dirs, homes), [str(conv), str(cli), str(ide)])
        (linux_home / ".t3" / "userdata").mkdir(parents=True)
        self.assertEqual(quota.own_userdata_dirs(userdata, env={}, home=linux_home),
                         [userdata, linux_home / ".t3" / "userdata"])
        self.assertEqual(quota.own_userdata_dirs(userdata, env={"T3CODE_HOME": "x"}, home=linux_home), [userdata])

        exe = self.touch(users / "Bob" / ".t3" / "tools" / "antigravity-acp" / "win32-x64" / "versions" / "v1" / "agy.exe")
        with mock.patch("shutil.which", return_value=None):
            found = quota.find_agy(env={}, home=linux_home, wsl=True, windows_root=str(users))
            self.assertEqual(Path(found), exe)
            # A native Linux agy is preferred over the Windows one.
            native = self.touch(linux_home / ".local" / "bin" / "agy", 1000)
            found = quota.find_agy(env={}, home=linux_home, wsl=True, windows_root=str(users))
            self.assertEqual(Path(found), native)
            self.assertIsNone(quota.find_agy(env={}, home=self.root / "empty", wsl=False))


class Config(unittest.TestCase):
    def run_config(self, payload, raw=None):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            scripts.mkdir()
            if payload is not None or raw is not None:
                (Path(tmp) / "config.json").write_text(raw if raw is not None else json.dumps(payload))
            with mock.patch.object(quota, "__file__", str(scripts / "quota.py")):
                return quota.read_config()

    def defaults(self, weekly=480.0, five=None, **rates):
        return (weekly, five if five is not None else round(weekly / 3.45, 2), {**quota.DEFAULT_RATES, **rates})

    def test_defaults_and_five_hour_derivation(self):
        self.assertEqual(quota.DEFAULT_RATES, {"uncachedInput": 3.0, "cachedInput": 0.09, "cacheWrite": 3.0, "output": 15.0})
        self.assertEqual(self.run_config(None), (480.0, 139.13, quota.DEFAULT_RATES))
        self.assertEqual(self.run_config(None, raw="{not json"), self.defaults())
        self.assertEqual(self.run_config(None, raw="[1, 2]"), self.defaults())
        # Setting only the weekly pool scales the 5-hour one with it.
        self.assertEqual(self.run_config({"weeklyPoolUsd": 690}), self.defaults(690.0, 200.0))
        self.assertEqual(self.run_config({"weeklyPoolUsd": 690, "fiveHourPoolUsd": 150}), self.defaults(690.0, 150.0))

    def test_old_token_keys_are_ignored(self):
        # Configs kept by the installers from token-based versions: a token count is not a cost.
        for payload in ({"weeklyPoolTokens": 1536000000},
                        {"weeklyPoolTokens": 1536000000, "fiveHourPoolTokens": 45714286},
                        {"weeklyPoolTokens": 1000, "fiveHourPoolTokens": 77}):
            self.assertEqual(self.run_config(payload), self.defaults(), payload)

    def test_values_from_the_reverted_cost_version_are_ignored(self):
        legacy = {"weeklyPoolUsd": 580, "fiveHourPoolUsd": 130, "ratesPerMillion": {
            "uncachedInput": 3, "cachedInput": 0.15, "cacheWrite": 3, "output": 15}}
        self.assertEqual(self.run_config(legacy), self.defaults())

    def test_new_keys_honored_and_bad_values_fall_back(self):
        self.assertEqual(self.run_config({"weeklyPoolUsd": 500, "ratesPerMillion": {"output": 20, "cachedInput": 0}}),
                         self.defaults(500.0, output=20.0, cachedInput=0.0))  # a zero rate is allowed
        self.assertEqual(self.run_config({"weeklyPoolUsd": -5, "fiveHourPoolUsd": 0,
                                          "ratesPerMillion": {"output": "x", "uncachedInput": -1, "cacheWrite": True}}),
                         self.defaults())
        self.assertEqual(self.run_config({"weeklyPoolUsd": "520.5", "ratesPerMillion": "cheap"}), self.defaults(520.5))

    def test_shipped_config_uses_the_built_in_calibration(self):
        shipped = json.loads((ROOT / "ag-usage" / "config.json").read_text(encoding="utf-8"))
        self.assertIn("ratesPerMillion", shipped)
        self.assertEqual(self.run_config(shipped), self.defaults())


class Cost(unittest.TestCase):
    def test_cost_weights_and_reasoning_not_double_counted(self):
        total = {"uncachedInput": 1_000_000, "cachedInput": 10_000_000, "cacheWrite": 1_000_000,
                 "output": 1_000_000, "reasoning": 800_000}
        self.assertAlmostEqual(quota.usage_cost(total, quota.DEFAULT_RATES), 3 + 0.9 + 3 + 15)

    def test_two_real_cards_fit_the_pool(self):
        # Both people's weekly cards taken together (pool 59.8% used). Raw tokens said 32.6% + 28.0%
        # and the user ~1.16x the friend; cost weighting gives ~2x and shares summing to the pool.
        def share(fresh, cached, output):
            total = {"uncachedInput": fresh * 1e6, "cachedInput": cached * 1e6, "cacheWrite": 0, "output": output * 1e6}
            return quota.usage_cost(total, quota.DEFAULT_RATES) / quota.DEFAULT_WEEKLY_POOL_USD
        user, friend = share(23.5, 471.7, 5.3), share(9.7, 418.9, 1.9)
        self.assertAlmostEqual(user, 0.40, delta=0.01)
        self.assertAlmostEqual(friend, 0.20, delta=0.01)
        self.assertAlmostEqual(user + friend, 0.598, delta=0.01)
        self.assertAlmostEqual(user / friend, 2.0, delta=0.1)


class Ps1Parity(unittest.TestCase):
    """quota.ps1's no-Python fallback must use the same calibration as quota.py."""

    def test_same_defaults_and_legacy_values(self):
        text = (ROOT / "ag-usage" / "scripts" / "quota.ps1").read_text(encoding="utf-8")
        rates = quota.DEFAULT_RATES
        expected = [
            "$WeeklyPoolUsd = %r" % quota.DEFAULT_WEEKLY_POOL_USD,
            "$FiveHourDrainRatio = %r" % quota.FIVE_HOUR_DRAIN_RATIO,
            "uncachedInput = %r; cachedInput = %r; cacheWrite = %r; output = %r" % tuple(
                rates[k] for k in ("uncachedInput", "cachedInput", "cacheWrite", "output")),
            "$LegacyWeeklyPoolUsd = %r" % quota.LEGACY_WEEKLY_POOL_USD,
            "$LegacyFiveHourPoolUsd = %r" % quota.LEGACY_FIVE_HOUR_POOL_USD,
            "$LegacyCachedRate = %r" % quota.LEGACY_CACHED_RATE,
            "poolUsd", "cost ", "weeklyPoolUsd", "fiveHourPoolUsd", "ratesPerMillion",
        ]
        for snippet in expected:
            self.assertIn(snippet, text)
        self.assertNotIn("PoolTokens", text.replace("weeklyPoolTokens, fiveHourPoolTokens", ""))


class Main(unittest.TestCase):
    def run_main(self, home, agy, homes=None):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"T3CODE_HOME": home}), \
                mock.patch.object(quota, "find_agy", return_value="agy"), \
                mock.patch.object(quota, "run_agy", return_value=agy), \
                mock.patch.object(quota, "data_homes", return_value=homes or []), \
                contextlib.redirect_stdout(out):
            quota.main()
        return json.loads(out.getvalue())

    def test_groups_get_their_own_models_and_lower_bound_is_flagged(self):
        reset = iso(datetime.now(UTC) + timedelta(days=1))
        agy = {"command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"window": "weekly", "remaining_fraction": 0.4, "reset_time": reset},
                {"window": "5h", "remaining_fraction": 0.0, "disabled": True}]},
            {"name": "Claude and GPT models", "buckets": [
                {"window": "weekly", "remaining_fraction": 1.5, "reset_time": reset}]}]}}}
        with tempfile.TemporaryDirectory() as home:
            when = datetime.now(UTC) - timedelta(hours=3)
            make_t3(home, turns=[
                ("pt-ag", "completed", iso(when), iso(when), usage(1000, 600, 40)),
                ("pt-ag", "completed", iso(when), iso(when), usage(0, 0, 0, status="unavailable")),
                ("pt-ag", "completed", iso(when), iso(when), usage(10, 0, 5, models=["claude-opus-5-5"])),
            ])
            result = self.run_main(home, agy)
        gemini_group, claude = result["groups"]
        weekly, five = gemini_group["windows"]
        self.assertEqual(weekly["personal"]["tokens"], 1040)
        self.assertEqual(weekly["personal"]["turns"], 1)
        self.assertEqual(weekly["personalSource"], "t3-events")
        self.assertEqual(weekly["skippedTurns"], 1)
        self.assertTrue(weekly["personalLowerBound"])
        self.assertTrue(five["disabled"])
        self.assertEqual(five["personal"]["tokens"], 0)
        self.assertEqual(claude["windows"][0]["personal"]["tokens"], 15)
        self.assertEqual(claude["windows"][0]["remaining"], 1.0)  # clamped
        self.assertIsNotNone(result["usageSources"]["ledgerTurns"])

    def test_group_without_local_calls_shows_pool_only(self):
        reset = iso(datetime.now(UTC) + timedelta(days=1))
        agy = {"command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [{"window": "weekly", "remaining_fraction": 0.9, "reset_time": reset}]},
            {"name": "Claude and GPT models", "buckets": [{"window": "weekly", "remaining_fraction": 0.8, "reset_time": reset}]}]}}}
        with tempfile.TemporaryDirectory() as home:
            when = datetime.now(UTC) - timedelta(hours=3)
            make_t3(home, turns=[("pt-ag", "completed", iso(when), iso(when), usage(10, 0, 5))])
            result = self.run_main(home, agy)
        gemini_group, claude = result["groups"]
        self.assertEqual(gemini_group["windows"][0]["personalSource"], "t3-events")
        self.assertEqual(claude["windows"][0]["personalSource"], "none")
        self.assertFalse(claude["windows"][0]["personalLowerBound"])

    def test_conversations_make_the_share_complete(self):
        reset = datetime.now(UTC) + timedelta(days=1)
        agy = {"command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [{"window": "weekly", "remaining_fraction": 0.5, "reset_time": iso(reset)}]}]}}}
        with tempfile.TemporaryDirectory() as home:
            when = datetime.now(UTC) - timedelta(hours=3)
            make_t3(home, turns=[("pt-ag", "completed", iso(when - timedelta(minutes=1)), iso(when),
                                  usage(0, 0, 0, status="unavailable"))])
            make_conversation(Path(home) / "userdata" / "providers" / "antigravity" / "h" / "antigravity-acp" / "conversations",
                              "c.db", [step(when, "r1", 100, 900, 50)])
            result = self.run_main(home, agy)
        weekly = result["groups"][0]["windows"][0]
        self.assertEqual(weekly["personalSource"], "conversations")
        self.assertEqual((weekly["personal"]["tokens"], weekly["personal"]["calls"]), (1050, 1))
        self.assertEqual(weekly["skippedTurns"], 0)
        self.assertFalse(weekly["personalLowerBound"])
        self.assertEqual(result["usageSources"]["conversationDatabases"], 1)

    def test_share_is_cost_weighted_and_tokens_stay_raw(self):
        reset = iso(datetime.now(UTC) + timedelta(hours=2))
        agy = {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
            {"window": "weekly", "remaining_fraction": 0.5, "reset_time": iso(datetime.now(UTC) + timedelta(days=1))},
            {"window": "5h", "remaining_fraction": 0.9, "reset_time": reset}]}]}}}
        defaults = (480.0, 139.13, dict(quota.DEFAULT_RATES))
        with tempfile.TemporaryDirectory() as home, mock.patch.object(quota, "read_config", return_value=defaults):
            when = datetime.now(UTC) - timedelta(hours=1)
            # 2M fresh ($6) + 40M cached ($3.60) + 1M output ($15, 0.5M of it reasoning) = $24.60
            make_conversation(Path(home) / "userdata" / "providers" / "antigravity" / "h" / "antigravity-acp" / "conversations",
                              "c.db", [step(when, "r1", 2_000_000, 40_000_000, 1_000_000, 500_000)])
            result = self.run_main(home, agy)
        self.assertEqual((result["weeklyPoolUsd"], result["fiveHourPoolUsd"]), (480.0, 139.13))
        self.assertEqual(result["ratesPerMillion"], quota.DEFAULT_RATES)
        self.assertNotIn("weeklyPoolTokens", result)
        weekly, five = result["groups"][0]["windows"]
        for window, pool in ((weekly, 480.0), (five, 139.13)):
            self.assertEqual(window["poolUsd"], pool)
            self.assertAlmostEqual(window["personal"]["cost"], 24.6)
            self.assertAlmostEqual(window["personalShare"], 24.6 / pool, places=6)
            # Raw counts are kept for the token breakdown.
            self.assertEqual(window["personal"]["tokens"], 43_000_000)
            self.assertEqual(window["personal"]["cachedInput"], 40_000_000)
            self.assertEqual(window["personal"]["reasoning"], 500_000)


class RunAgy(unittest.TestCase):
    def test_strips_ssh_upfront_in_antigravity_shell(self):
        seen_envs = []

        def fake_run(cmd, **kwargs):
            seen_envs.append(kwargs.get("env"))
            return mock.Mock(returncode=0, stdout='{"command":{"data":{"groups":[]}}}', stderr="")

        with mock.patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1", "SSH_CONNECTION": "127.0.0.1 0 127.0.0.1 0"}, clear=False), \
                mock.patch("subprocess.run", side_effect=fake_run):
            result = quota.run_agy("agy")
        self.assertEqual(result, {"command": {"data": {"groups": []}}})
        self.assertEqual(len(seen_envs), 1)
        self.assertIsNotNone(seen_envs[0])
        self.assertNotIn("SSH_CONNECTION", seen_envs[0])

    def test_retries_without_ssh_on_non_antigravity_failure(self):
        seen_envs = []

        def fake_run(cmd, **kwargs):
            seen_envs.append(kwargs.get("env"))
            if len(seen_envs) == 1:
                return mock.Mock(returncode=1, stdout="", stderr="Error: Please sign in")
            return mock.Mock(returncode=0, stdout='{"ok": true}', stderr="")

        env = {k: v for k, v in os.environ.items() if k != "ANTIGRAVITY_AGENT"}
        env["SSH_CONNECTION"] = "203.0.113.5 51234 10.0.0.2 22"
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("subprocess.run", side_effect=fake_run):
            result = quota.run_agy("agy")
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(seen_envs), 2)
        self.assertIsNone(seen_envs[0])  # first call inherited env
        self.assertNotIn("SSH_CONNECTION", seen_envs[1])  # retry stripped SSH

    def test_error_includes_stderr_detail(self):
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k not in quota.SSH_ENV_VARS}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="Please sign in\nmore")), \
                contextlib.redirect_stdout(out), \
                self.assertRaises(SystemExit) as ctx:
            quota.run_agy("agy")
        self.assertEqual(ctx.exception.code, 1)
        payload = json.loads(out.getvalue())
        self.assertIn("Please sign in", payload["error"])


if __name__ == "__main__":
    unittest.main()
