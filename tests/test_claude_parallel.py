"""Unit tests for bin/claude-parallel.

Everything runs against injected fakes — no test ever launches or stops a real
Claude session. Run with: python3 -m unittest discover -s tests -v
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin" / "claude-parallel"

_loader = importlib.machinery.SourceFileLoader("claude_parallel", str(BIN))
_spec = importlib.util.spec_from_loader("claude_parallel", _loader)
assert _spec is not None
cp = importlib.util.module_from_spec(_spec)
_loader.exec_module(cp)


# --- helpers ----------------------------------------------------------------


class FakeRunner:
    """Records calls; returns canned (rc, output) results.

    `responses` maps a claude subcommand ("--bg", "agents", "stop") to either a
    single (rc, out) tuple or a list of tuples consumed in order.
    """

    def __init__(self, responses=None):
        self.calls = []
        self.responses = dict(responses or {})

    def __call__(self, argv, cwd=None, timeout=None):
        self.calls.append({"argv": list(argv), "cwd": cwd})
        key = argv[1]
        resp = self.responses.get(key, (0, "ok"))
        if isinstance(resp, list):
            resp = resp.pop(0) if resp else (0, "ok")
        return resp

    def calls_for(self, key):
        return [c for c in self.calls if c["argv"][1] == key]


def refusing_runner(*_args, **_kwargs):
    raise AssertionError("runner must not be called in this scenario")


def refusing_sleeper(_seconds):
    raise AssertionError("sleeper must not be called in this scenario")


AGENTS_SAMPLE = [
    {
        "pid": 1,
        "cwd": "/mnt/d/labs/fable",
        "kind": "interactive",
        "sessionId": "1cf855ef-dcc7-4495-8783-6c329f886022",
        "name": "fable-22",
        "status": "busy",
    },
    {
        "pid": 2,
        "id": "d58d3f04",
        "cwd": "/mnt/d/labs",
        "kind": "background",
        "sessionId": "d58d3f04-0b21-49e1-85dc-cd767e492686",
        "name": "S2-security",
        "status": "busy",
        "state": "working",
    },
]


class SpecCase(unittest.TestCase):
    """Base: a temp workspace with a valid cwd dir and prompt files."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cwd = self.root / "repo"
        self.cwd.mkdir()
        self.state = self.root / "state"

    def tearDown(self):
        self._tmp.cleanup()

    def prompt_file(self, name="prompt.md", text="# Task\nDo the thing.\n"):
        p = self.root / name
        p.write_text(text, encoding="utf-8")
        return str(p)

    def session(self, name="alpha", **kw):
        base = {"name": name, "cwd": str(self.cwd), "prompt_file": self.prompt_file(f"{name}.md")}
        base.update(kw)
        return base

    def spec_text(self, sessions, **top):
        return json.dumps({"sessions": sessions, **top})

    def spawn(self, spec_text, runner, sleeper=refusing_sleeper, dry_run=False):
        args = cp.make_parser().parse_args(["spawn"] + (["--dry-run"] if dry_run else []))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cp.cmd_spawn(
                args, runner=runner, sleeper=sleeper, sdir=self.state, stdin=io.StringIO(spec_text)
            )
        return rc, out.getvalue(), err.getvalue()

    def cleanup(self, argv_tail, runner):
        args = cp.make_parser().parse_args(["cleanup"] + argv_tail)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cp.cmd_cleanup(args, runner=runner, sdir=self.state)
        return rc, out.getvalue(), err.getvalue()

    def registered_batches(self):
        return cp.load_batches(self.state)


# --- spec parsing -----------------------------------------------------------


class TestParseSpec(SpecCase):
    def test_minimal_valid(self):
        spec = cp.parse_spec(self.spec_text([self.session()]))
        self.assertEqual(len(spec["sessions"]), 1)

    def test_full_valid(self):
        spec = cp.parse_spec(
            self.spec_text(
                [self.session(model="claude-fable-5", permission_mode="plan")],
                permission_mode="acceptEdits",
                model="opus",
                stagger_seconds=60,
                cap=20,
            )
        )
        self.assertEqual(spec["stagger_seconds"], 60)

    def assert_rejects(self, text, fragment):
        with self.assertRaises(cp.SpecError) as ctx:
            cp.parse_spec(text)
        self.assertIn(fragment, str(ctx.exception))

    def test_rejects_bad_json(self):
        self.assert_rejects("{nope", "not valid JSON")

    def test_rejects_non_object(self):
        self.assert_rejects("[1,2]", "JSON object")

    def test_rejects_missing_sessions(self):
        self.assert_rejects("{}", "sessions")

    def test_rejects_empty_sessions(self):
        self.assert_rejects('{"sessions": []}', "non-empty")

    def test_rejects_unknown_top_level_key(self):
        self.assert_rejects(self.spec_text([self.session()], stagger=5), "unknown top-level")

    def test_rejects_unknown_session_key(self):
        self.assert_rejects(self.spec_text([self.session(pane="x")]), "unknown keys")

    def test_rejects_missing_fields(self):
        for key in ("name", "cwd", "prompt_file"):
            s = self.session()
            del s[key]
            self.assert_rejects(self.spec_text([s]), key)

    def test_rejects_duplicate_names(self):
        self.assert_rejects(
            self.spec_text([self.session("same"), self.session("same")]), "duplicate"
        )

    def test_rejects_name_with_control_chars(self):
        self.assert_rejects(self.spec_text([self.session("a\nb")]), "control")

    def test_rejects_name_leading_dash(self):
        self.assert_rejects(self.spec_text([self.session("--name")]), "must not start")

    def test_rejects_overlong_name(self):
        self.assert_rejects(self.spec_text([self.session("x" * 81)]), "longer than")

    def test_allows_spaces_in_name(self):
        cp.parse_spec(self.spec_text([self.session("review PR 42")]))

    def test_rejects_relative_paths(self):
        self.assert_rejects(self.spec_text([self.session(cwd="rel/path")]), "absolute")
        self.assert_rejects(self.spec_text([self.session(prompt_file="rel.md")]), "absolute")

    def test_rejects_bad_permission_mode(self):
        self.assert_rejects(
            self.spec_text([self.session()], permission_mode="yolo"), "permission_mode"
        )
        self.assert_rejects(
            self.spec_text([self.session(permission_mode="yolo")]), "permission_mode"
        )

    def test_rejects_bad_model(self):
        self.assert_rejects(self.spec_text([self.session(model="-rf")]), "invalid model")
        self.assert_rejects(self.spec_text([self.session()], model="a b"), "invalid model")

    def test_rejects_bad_stagger(self):
        self.assert_rejects(self.spec_text([self.session()], stagger_seconds=-1), "stagger")
        self.assert_rejects(self.spec_text([self.session()], stagger_seconds=9999), "stagger")
        self.assert_rejects(self.spec_text([self.session()], stagger_seconds=True), "stagger")

    def test_cap_default_enforced(self):
        sessions = [self.session(f"s{i}") for i in range(cp.DEFAULT_CAP + 1)]
        self.assert_rejects(self.spec_text(sessions), "cap")

    def test_cap_raisable(self):
        sessions = [self.session(f"s{i}") for i in range(cp.DEFAULT_CAP + 1)]
        cp.parse_spec(self.spec_text(sessions, cap=cp.DEFAULT_CAP + 1))

    def test_rejects_bad_cap(self):
        self.assert_rejects(self.spec_text([self.session()], cap=0), "cap")
        self.assert_rejects(self.spec_text([self.session()], cap=True), "cap")


class TestLoadPrompts(SpecCase):
    def test_reads_prompt_text(self):
        spec = cp.parse_spec(self.spec_text([self.session()]))
        self.assertIn("Do the thing", cp.load_prompts(spec)[0])

    def test_rejects_missing_cwd(self):
        spec = cp.parse_spec(self.spec_text([self.session(cwd=str(self.root / "nope"))]))
        with self.assertRaisesRegex(cp.SpecError, "not a directory"):
            cp.load_prompts(spec)

    def test_rejects_missing_prompt_file(self):
        spec = cp.parse_spec(
            self.spec_text([self.session(prompt_file=str(self.root / "nope.md"))])
        )
        with self.assertRaisesRegex(cp.SpecError, "not readable"):
            cp.load_prompts(spec)

    def test_rejects_empty_prompt_file(self):
        spec = cp.parse_spec(
            self.spec_text([self.session(prompt_file=self.prompt_file("e.md", "  \n"))])
        )
        with self.assertRaisesRegex(cp.SpecError, "empty"):
            cp.load_prompts(spec)


# --- command construction ---------------------------------------------------


class TestBuildArgv(unittest.TestCase):
    SESSION = {"name": "alpha", "cwd": "/x", "prompt_file": "/x/p.md"}

    def test_default_inherit_has_no_permission_flags(self):
        argv = cp.build_launch_argv(self.SESSION, {}, "do it", "sid-1")
        self.assertEqual(
            argv, ["claude", "--bg", "--session-id", "sid-1", "--name", "alpha", "do it"]
        )

    def test_bypass_emits_both_dangerous_flags(self):
        argv = cp.build_launch_argv(
            self.SESSION, {"permission_mode": "bypassPermissions"}, "p", "sid"
        )
        self.assertIn("--dangerously-skip-permissions", argv)
        self.assertIn("--allow-dangerously-skip-permissions", argv)

    def test_accept_edits_uses_permission_mode_flag(self):
        argv = cp.build_launch_argv(self.SESSION, {"permission_mode": "acceptEdits"}, "p", "sid")
        i = argv.index("--permission-mode")
        self.assertEqual(argv[i + 1], "acceptEdits")

    def test_batch_model_applied(self):
        argv = cp.build_launch_argv(self.SESSION, {"model": "opus"}, "p", "sid")
        self.assertEqual(argv[argv.index("--model") + 1], "opus")

    def test_session_overrides_batch(self):
        s = dict(self.SESSION, model="haiku", permission_mode="plan")
        argv = cp.build_launch_argv(
            s, {"model": "opus", "permission_mode": "bypassPermissions"}, "p", "sid"
        )
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "plan")
        self.assertNotIn("--dangerously-skip-permissions", argv)

    def test_prompt_is_last_arg(self):
        argv = cp.build_launch_argv(self.SESSION, {}, "# Task\nstuff", "sid")
        self.assertEqual(argv[-1], "# Task\nstuff")

    def test_leading_dash_prompt_gets_space_prefix(self):
        argv = cp.build_launch_argv(self.SESSION, {}, "- item one\n- item two", "sid")
        self.assertEqual(argv[-1], " - item one\n- item two")


# --- naming / registry ------------------------------------------------------


class TestBatchIdAndRegistry(SpecCase):
    def test_batch_id_format(self):
        self.assertRegex(cp.new_batch_id(), r"^\d{8}-\d{6}-[0-9a-f]{4}$")

    def test_batch_id_deterministic_parts(self):
        bid = cp.new_batch_id(now=0, token="beef")
        self.assertTrue(bid.endswith("-beef"))

    def test_write_and_load_roundtrip(self):
        batch = {"batch_id": "20260706-010101-aaaa", "created_at": "x", "sessions": []}
        cp.write_batch(self.state, batch)
        self.assertEqual(cp.load_batches(self.state), [batch])

    def test_load_batches_sorted_oldest_first(self):
        for bid in ("20260706-020000-bbbb", "20260706-010000-aaaa"):
            cp.write_batch(self.state, {"batch_id": bid, "sessions": []})
        ids = [b["batch_id"] for b in cp.load_batches(self.state)]
        self.assertEqual(ids, sorted(ids))

    def test_select_most_recent_by_default(self):
        batches = [{"batch_id": "a"}, {"batch_id": "b"}]
        self.assertEqual(cp._select_batches(batches, None, False), [{"batch_id": "b"}])

    def test_select_by_id_and_all(self):
        batches = [{"batch_id": "a"}, {"batch_id": "b"}]
        self.assertEqual(cp._select_batches(batches, "a", False), [{"batch_id": "a"}])
        self.assertEqual(cp._select_batches(batches, None, True), batches)
        self.assertIsNone(cp._select_batches(batches, "zzz", False))


class TestAgentsParsing(unittest.TestCase):
    def test_maps_background_sessions_only(self):
        live = cp.agents_by_session_id(json.dumps(AGENTS_SAMPLE))
        self.assertEqual(list(live), ["d58d3f04-0b21-49e1-85dc-cd767e492686"])
        self.assertEqual(live["d58d3f04-0b21-49e1-85dc-cd767e492686"]["id"], "d58d3f04")

    def test_invalid_json_returns_none(self):
        self.assertIsNone(cp.agents_by_session_id("not json"))
        self.assertIsNone(cp.agents_by_session_id('{"an": "object"}'))


# --- spawn behavior ---------------------------------------------------------


class TestSpawn(SpecCase):
    def test_dry_run_never_launches(self):
        rc, out, _ = self.spawn(
            self.spec_text([self.session("a"), self.session("b")], stagger_seconds=60),
            runner=refusing_runner,
            dry_run=True,
        )
        self.assertEqual(rc, 0)
        self.assertIn("dry run", out)
        self.assertIn("--session-id", out)
        self.assertNotIn("Do the thing", out)  # prompt text replaced by placeholder
        self.assertEqual(self.registered_batches(), [])

    def test_spec_error_exits_1(self):
        rc, _, err = self.spawn("{}", runner=refusing_runner)
        self.assertEqual(rc, 1)
        self.assertIn("sessions", err)

    def test_successful_batch(self):
        runner = FakeRunner({"--bg": (0, "started")})
        rc, out, err = self.spawn(
            self.spec_text([self.session("a"), self.session("b")]), runner=runner
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(runner.calls_for("--bg")), 2)
        self.assertEqual(runner.calls[0]["cwd"], str(self.cwd))
        self.assertRegex(out, r"a  session=[0-9a-f]{8}  ok")
        self.assertIn("cleanup: claude-parallel cleanup", err)
        batches = self.registered_batches()
        self.assertEqual(len(batches), 1)
        self.assertEqual([s["name"] for s in batches[0]["sessions"]], ["a", "b"])
        # every registered session id is a full uuid
        for s in batches[0]["sessions"]:
            self.assertRegex(s["session_id"], r"^[0-9a-f-]{36}$")

    def test_stagger_sleeps_once_after_first_launch(self):
        sleeps = []
        runner = FakeRunner()
        rc, _, _ = self.spawn(
            self.spec_text(
                [self.session("a"), self.session("b"), self.session("c")], stagger_seconds=45
            ),
            runner=runner,
            sleeper=sleeps.append,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(sleeps, [45])

    def test_no_stagger_for_single_session(self):
        rc, _, _ = self.spawn(
            self.spec_text([self.session("a")], stagger_seconds=45),
            runner=FakeRunner(),
            sleeper=refusing_sleeper,
        )
        self.assertEqual(rc, 0)

    def test_first_launch_failure_aborts_batch(self):
        runner = FakeRunner({"--bg": (1, "boom: no such flag")})
        rc, out, err = self.spawn(
            self.spec_text([self.session("a"), self.session("b")]), runner=runner
        )
        self.assertEqual(rc, 2)
        self.assertEqual(len(runner.calls_for("--bg")), 1)
        self.assertIn("FAILED", out)
        self.assertIn("aborting batch", err)
        self.assertEqual(self.registered_batches(), [])

    def test_mid_batch_failure_registers_successes(self):
        runner = FakeRunner({"--bg": [(0, "ok"), (1, "boom"), (0, "ok")]})
        rc, out, _ = self.spawn(
            self.spec_text([self.session("a"), self.session("b"), self.session("c")]),
            runner=runner,
        )
        self.assertEqual(rc, 2)
        self.assertIn("b  FAILED", out)
        names = [s["name"] for s in self.registered_batches()[0]["sessions"]]
        self.assertEqual(names, ["a", "c"])


# --- cleanup behavior ---------------------------------------------------------


class TestCleanup(SpecCase):
    def seed_batch(self, bid, session_ids):
        cp.write_batch(
            self.state,
            {
                "batch_id": bid,
                "created_at": "x",
                "sessions": [
                    {"name": f"s{i}", "session_id": sid} for i, sid in enumerate(session_ids)
                ],
            },
        )

    def agents_json_for(self, session_ids):
        return json.dumps(
            [
                {"kind": "background", "sessionId": sid, "id": sid[:8], "status": "busy"}
                for sid in session_ids
            ]
        )

    def test_no_batches_exits_1(self):
        rc, _, err = self.cleanup([], runner=refusing_runner)
        self.assertEqual(rc, 1)
        self.assertIn("no registered batches", err)

    def test_unknown_batch_id_exits_1(self):
        self.seed_batch("20260706-010101-aaaa", [])
        rc, _, err = self.cleanup(["nope"], runner=refusing_runner)
        self.assertEqual(rc, 1)
        self.assertIn("unknown batch", err)

    def test_dry_run_never_calls_runner(self):
        self.seed_batch("20260706-010101-aaaa", ["11111111-1111-1111-1111-111111111111"])
        rc, out, _ = self.cleanup(["--dry-run"], runner=refusing_runner)
        self.assertEqual(rc, 0)
        self.assertIn("would stop", out)
        self.assertEqual(len(self.registered_batches()), 1)

    def test_stops_live_reports_gone_deletes_registry(self):
        live_sid = "11111111-1111-1111-1111-111111111111"
        gone_sid = "22222222-2222-2222-2222-222222222222"
        self.seed_batch("20260706-010101-aaaa", [live_sid, gone_sid])
        runner = FakeRunner(
            {"agents": (0, self.agents_json_for([live_sid])), "stop": (0, "stopped")}
        )
        rc, out, _ = self.cleanup([], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("stopped  s0", out)
        self.assertIn("gone     s1", out)
        stop_calls = runner.calls_for("stop")
        self.assertEqual([c["argv"][2] for c in stop_calls], [live_sid[:8]])
        self.assertEqual(self.registered_batches(), [])

    def test_never_stops_sessions_outside_registry(self):
        mine = "11111111-1111-1111-1111-111111111111"
        other = "99999999-9999-9999-9999-999999999999"  # someone else's bg session
        self.seed_batch("20260706-010101-aaaa", [mine])
        runner = FakeRunner(
            {"agents": (0, self.agents_json_for([mine, other])), "stop": (0, "ok")}
        )
        rc, _, _ = self.cleanup([], runner=runner)
        self.assertEqual(rc, 0)
        stopped = [c["argv"][2] for c in runner.calls_for("stop")]
        self.assertEqual(stopped, [mine[:8]])

    def test_failed_stop_keeps_registry(self):
        sid = "11111111-1111-1111-1111-111111111111"
        self.seed_batch("20260706-010101-aaaa", [sid])
        runner = FakeRunner({"agents": (0, self.agents_json_for([sid])), "stop": (1, "nope")})
        rc, out, err = self.cleanup([], runner=runner)
        self.assertEqual(rc, 2)
        self.assertIn("FAILED", out)
        self.assertIn("registry kept", err)
        self.assertEqual(len(self.registered_batches()), 1)

    def test_agents_unavailable_attempts_blind_stop(self):
        sid = "11111111-1111-1111-1111-111111111111"
        self.seed_batch("20260706-010101-aaaa", [sid])
        runner = FakeRunner({"agents": (1, "no tty"), "stop": (0, "ok")})
        rc, _, err = self.cleanup([], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("blind", err)
        self.assertEqual([c["argv"][2] for c in runner.calls_for("stop")], [sid[:8]])

    def test_default_targets_most_recent_batch_only(self):
        old_sid = "11111111-1111-1111-1111-111111111111"
        new_sid = "22222222-2222-2222-2222-222222222222"
        self.seed_batch("20260706-010000-aaaa", [old_sid])
        self.seed_batch("20260706-020000-bbbb", [new_sid])
        runner = FakeRunner(
            {"agents": (0, self.agents_json_for([old_sid, new_sid])), "stop": (0, "ok")}
        )
        rc, _, _ = self.cleanup([], runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual([c["argv"][2] for c in runner.calls_for("stop")], [new_sid[:8]])
        self.assertEqual(len(self.registered_batches()), 1)  # old batch untouched

    def test_all_flag_targets_every_batch(self):
        sids = [
            "11111111-1111-1111-1111-111111111111",
            "22222222-2222-2222-2222-222222222222",
        ]
        self.seed_batch("20260706-010000-aaaa", [sids[0]])
        self.seed_batch("20260706-020000-bbbb", [sids[1]])
        runner = FakeRunner({"agents": (0, self.agents_json_for(sids)), "stop": (0, "ok")})
        rc, _, _ = self.cleanup(["--all"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual(len(runner.calls_for("stop")), 2)
        self.assertEqual(self.registered_batches(), [])


if __name__ == "__main__":
    unittest.main()
