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


def usage(inp, cached, out, reasoning=0, status="complete"):
    return {"inputTokens": inp, "cachedInputTokens": cached, "outputTokens": out,
            "reasoningTokens": reasoning, "cacheCreationTokens": 0, "usageStatus": status}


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
        total, source = quota.personal_usage(None, quota.read_ledger(userdata), START, END)
        self.assertEqual(source, "t3-events")
        self.assertEqual(total["calls"], 2)
        self.assertEqual(total["cachedInput"], 1000)
        self.assertEqual(total["uncachedInput"], 100 + 100)
        self.assertEqual(total["output"], 60)
        self.assertEqual(total["reasoning"], 20)
        self.assertEqual(total["tokens"], 1000 + 200 + 60)  # input (with cached) + output, not cached twice

    def test_merge_adds_only_turns_newer_than_the_cache(self):
        t0 = START + timedelta(days=1)
        cutoff = t0 + timedelta(hours=1)
        userdata = make_t3(
            self.tmp.name,
            cache_rows=[(t0, "r1", (10, 100, 0, 5, 2)), (cutoff, "r2", (10, 100, 0, 5, 2))],
            turns=[
                # already represented in the cache: starts before its newest call
                ("pt-ag", "completed", iso(t0), iso(cutoff + timedelta(minutes=5)), usage(110, 100, 5)),
                # fresh turn the cache has not scanned yet
                ("pt-ag", "completed", iso(cutoff + timedelta(minutes=30)), iso(cutoff + timedelta(hours=1)),
                 usage(1100, 1000, 50)),
            ])
        total, source = quota.personal_usage(quota.read_cache(userdata), quota.read_ledger(userdata), START, END)
        self.assertEqual(source, "cache+t3-events")
        self.assertEqual(total["calls"], 3)  # 2 deduped cache calls + 1 fresh turn
        self.assertEqual(total["tokens"], 2 * (10 + 100 + 5) + (1100 + 50))

    def test_cache_alone_dedupes_and_windows(self):
        inside, outside = START + timedelta(hours=2), END + timedelta(hours=2)
        userdata = make_t3(self.tmp.name, cache_rows=[
            (inside, "a", (1, 2, 3, 4, 5)), (outside, "b", (100, 100, 100, 100, 100))])
        total, source = quota.personal_usage(quota.read_cache(userdata), None, START, END)
        self.assertEqual(source, "cache")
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
        self.assertEqual(quota.personal_usage(None, None, START, END)[1], "none")

    def test_naive_ledger_timestamps_do_not_crash(self):
        userdata = make_t3(self.tmp.name, turns=[
            ("pt-ag", "completed", "2026-12-06T10:00:00", "2026-12-06T10:05:00", usage(100, 40, 10))])
        total, _ = quota.personal_usage(None, quota.read_ledger(userdata), START, END)
        self.assertEqual(total["tokens"], 110)


class Discovery(unittest.TestCase):
    def test_t3_home_and_newest_agy(self):
        with tempfile.TemporaryDirectory() as home:
            old = Path(home) / "tools" / "antigravity-acp" / "x" / "versions" / "1.9.0" / "agy.exe"
            new = Path(home) / "tools" / "antigravity-acp" / "x" / "versions" / "1.10.0" / "agy.exe"
            for path, age in ((old, 100), (new, 0)):
                path.parent.mkdir(parents=True)
                path.write_text("")
                os.chmod(path, 0o755)
                stamp = time.time() - age
                os.utime(path, (stamp, stamp))
            with mock.patch.dict(os.environ, {"T3CODE_HOME": home}), mock.patch("shutil.which", return_value=None):
                self.assertEqual(quota.userdata_dir(), Path(home) / "userdata")
                self.assertEqual(Path(quota.find_agy()), new)  # 1.10.0 beats 1.9.0


class Main(unittest.TestCase):
    def test_only_gemini_group_gets_personal_usage(self):
        reset = iso(datetime.now(UTC) + timedelta(days=1))
        agy = {"command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"window": "weekly", "remaining_fraction": 0.4, "reset_time": reset},
                {"window": "5h", "remaining_fraction": 0.0, "disabled": True}]},
            {"name": "Claude and GPT models", "buckets": [
                {"window": "weekly", "remaining_fraction": 1.5, "reset_time": reset}]}]}}}
        with tempfile.TemporaryDirectory() as home:
            when = datetime.now(UTC) - timedelta(hours=3)
            make_t3(home, turns=[("pt-ag", "completed", iso(when), iso(when), usage(1000, 600, 40))])
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"T3CODE_HOME": home}), \
                    mock.patch.object(quota, "find_agy", return_value="agy"), \
                    mock.patch.object(quota, "run_agy", return_value=agy), \
                    contextlib.redirect_stdout(out):
                quota.main()
        result = json.loads(out.getvalue())
        gemini, claude = result["groups"]
        weekly, five = gemini["windows"]
        self.assertEqual(weekly["personal"]["tokens"], 1040)
        self.assertEqual(weekly["personalSource"], "t3-events")
        self.assertTrue(five["disabled"])
        self.assertEqual(five["personal"]["tokens"], 0)
        self.assertEqual(claude["windows"][0]["personal"]["tokens"], 0)
        self.assertEqual(claude["windows"][0]["remaining"], 1.0)  # clamped

    def run_weekly(self, remaining):
        reset = iso(datetime.now(UTC) + timedelta(days=1))
        agy = {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
            {"window": "weekly", "remaining_fraction": remaining, "reset_time": reset}]}]}}}
        with tempfile.TemporaryDirectory() as home:
            when = datetime.now(UTC) - timedelta(hours=3)
            # 1M uncached ($3) + 9M cached ($1.35) + 1M output ($15) = $19.35 of list-price cost
            make_t3(home, turns=[("pt-ag", "completed", iso(when), iso(when),
                                  usage(10_000_000, 9_000_000, 1_000_000))])
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"T3CODE_HOME": home}), \
                    mock.patch.object(quota, "find_agy", return_value="agy"), \
                    mock.patch.object(quota, "run_agy", return_value=agy), \
                    contextlib.redirect_stdout(out):
                quota.main()
        return json.loads(out.getvalue())["groups"][0]["windows"][0]

    def test_share_is_cost_weighted_not_raw_tokens(self):
        weekly = self.run_weekly(remaining=0.4)
        self.assertAlmostEqual(weekly["personal"]["cost"], 19.35)
        self.assertEqual(weekly["poolUsd"], quota.DEFAULT_WEEKLY_POOL_USD)
        # 11M tokens against a $580 pool is 3.3%; counting every token equally would give far more.
        self.assertAlmostEqual(weekly["personalShare"], 19.35 / 580, places=5)
        self.assertFalse(weekly["personalCapped"])

    def test_share_never_exceeds_what_the_pool_shows_as_used(self):
        weekly = self.run_weekly(remaining=0.99)  # pool only 1% used, but the estimate says 3.3%
        self.assertAlmostEqual(weekly["personalShare"], 0.01, places=5)
        self.assertAlmostEqual(weekly["personalEstimate"], 19.35 / 580, places=5)
        self.assertTrue(weekly["personalCapped"])
        self.assertLessEqual(weekly["personalShare"], weekly["used"] + 1e-9)

    def test_config_overrides_and_bad_values(self):
        weekly, five, rates = quota.read_config()
        self.assertEqual((weekly, five), (quota.DEFAULT_WEEKLY_POOL_USD, quota.DEFAULT_FIVE_HOUR_POOL_USD))
        self.assertEqual(rates, quota.DEFAULT_RATES)
        for text, expect in (('{"weeklyPoolUsd": 100, "ratesPerMillion": {"output": 20}}', (100.0, 20.0)),
                             ('{"weeklyPoolUsd": -5, "ratesPerMillion": {"output": "x"}}', (580.0, 15.0)),
                             ("not json", (580.0, 15.0)),
                             ('{"weeklyPoolTokens": 1536000000}', (580.0, 15.0))):  # legacy keys ignored
            with mock.patch.object(Path, "read_text", return_value=text):
                weekly, _, rates = quota.read_config()
            self.assertEqual((weekly, rates["output"]), expect, text)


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
