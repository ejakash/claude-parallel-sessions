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
    """Records calls; returns canned (rc, stdout, stderr) results.

    `responses` maps a claude subcommand/flag ("--bg", "--version", "agents",
    "stop") to either a single (rc, stdout, stderr) tuple or a list of tuples
    consumed in order.
    """

    DEFAULTS = {"--version": (0, "2.1.201 (Claude Code)", "")}

    def __init__(self, responses=None):
        self.calls = []
        self.responses = {**self.DEFAULTS, **(responses or {})}

    def __call__(self, argv, cwd=None, timeout=None):
        self.calls.append({"argv": list(argv), "cwd": cwd})
        resp = self.responses.get(argv[1], (0, "ok", ""))
        if isinstance(resp, list):
            resp = resp.pop(0) if resp else (0, "ok", "")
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
        with contextlib.redirect_stderr(io.StringIO()):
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

    def test_rejects_malformed_permission_mode(self):
        self.assert_rejects(
            self.spec_text([self.session()], permission_mode="-yolo"), "permission_mode"
        )
        self.assert_rejects(
            self.spec_text([self.session(permission_mode="a b")]), "permission_mode"
        )

    def test_unknown_but_wellformed_mode_passes_with_warning(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cp.parse_spec(self.spec_text([self.session()], permission_mode="futureMode"))
        self.assertIn("passing through", err.getvalue())

    def test_rejects_bad_model(self):
        self.assert_rejects(self.spec_text([self.session(model="-rf")]), "invalid model")
        self.assert_rejects(self.spec_text([self.session()], model="a b"), "invalid model")

    def test_rejects_model_with_trailing_newline(self):
        self.assert_rejects(self.spec_text([self.session()], model="opus\n"), "invalid model")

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

    def test_cap_has_hard_ceiling(self):
        self.assert_rejects(
            self.spec_text([self.session()], cap=cp.MAX_CAP + 1), "must not exceed"
        )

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
        self.assertNotIn("--permission-mode", argv)

    def test_other_modes_use_permission_mode_flag(self):
        for mode in ("acceptEdits", "plan", "dontAsk"):
            argv = cp.build_launch_argv(self.SESSION, {"permission_mode": mode}, "p", "sid")
            self.assertEqual(argv[argv.index("--permission-mode") + 1], mode)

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


# --- naming / registry / helpers ---------------------------------------------


class TestBatchIdAndRegistry(SpecCase):
    def test_batch_id_format(self):
        self.assertRegex(cp.new_batch_id(), r"^\d{8}-\d{6}-[0-9a-f]{4}$")

    def test_write_and_load_roundtrip(self):
        batch = {"batch_id": "20260706-010101-aaaa", "created_at": "x", "sessions": []}
        cp.write_batch(self.state, batch)
        self.assertEqual(self.registered_batches(), [batch])

    def test_load_batches_skips_malformed_files(self):
        cp.write_batch(self.state, {"batch_id": "20260706-010101-aaaa", "sessions": []})
        (self.state / "junk.json").write_text("[]", encoding="utf-8")
        (self.state / "junk2.json").write_text("{not json", encoding="utf-8")
        (self.state / "junk3.json").write_text(
            '{"batch_id": "x", "sessions": [{"no_sid": 1}]}', encoding="utf-8"
        )
        batches = self.registered_batches()
        self.assertEqual([b["batch_id"] for b in batches], ["20260706-010101-aaaa"])

    def test_select_single_batch_by_default(self):
        batches = [{"batch_id": "a"}]
        self.assertEqual(cp._select_batches(batches, None, False), batches)

    def test_select_requires_id_when_multiple(self):
        batches = [{"batch_id": "a"}, {"batch_id": "b"}]
        self.assertIsNone(cp._select_batches(batches, None, False))

    def test_select_by_id_and_all(self):
        batches = [{"batch_id": "a"}, {"batch_id": "b"}]
        self.assertEqual(cp._select_batches(batches, "a", False), [{"batch_id": "a"}])
        self.assertEqual(cp._select_batches(batches, None, True), batches)
        self.assertIsNone(cp._select_batches(batches, "zzz", False))

    def test_first_line_prefers_stderr(self):
        self.assertEqual(cp.first_line(1, "stdout msg", "stderr msg\nmore"), "stderr msg")
        self.assertEqual(cp.first_line(1, "stdout msg", ""), "stdout msg")
        self.assertEqual(cp.first_line(3, "", "  "), "exit 3")


class TestAgentsParsing(unittest.TestCase):
    def test_maps_background_sessions_only(self):
        live = cp.agents_by_session_id(json.dumps(AGENTS_SAMPLE))
        self.assertEqual(list(live), ["d58d3f04-0b21-49e1-85dc-cd767e492686"])
        self.assertEqual(live["d58d3f04-0b21-49e1-85dc-cd767e492686"]["id"], "d58d3f04")

    def test_invalid_json_returns_none(self):
        self.assertIsNone(cp.agents_by_session_id("not json"))
        self.assertIsNone(cp.agents_by_session_id('{"an": "object"}'))

    def test_schema_drift_returns_none_not_empty(self):
        # A future CLI renaming sessionId/kind must degrade to blind mode,
        # never read as "every session is gone".
        drifted = json.dumps([{"session_id": "x", "type": "background"}])
        self.assertIsNone(cp.agents_by_session_id(drifted))

    def test_empty_list_means_no_background_sessions(self):
        self.assertEqual(cp.agents_by_session_id("[]"), {})

    def test_interactive_only_list_gives_empty_map(self):
        self.assertEqual(cp.agents_by_session_id(json.dumps([AGENTS_SAMPLE[0]])), {})


class TestPreflight(unittest.TestCase):
    def test_ok_version(self):
        runner = FakeRunner()
        self.assertIsNone(cp.preflight(runner))

    def test_missing_claude(self):
        runner = FakeRunner({"--version": (127, "", "claude: not found on PATH")})
        self.assertIn("failed", cp.preflight(runner))

    def test_too_old(self):
        runner = FakeRunner({"--version": (0, "2.1.100 (Claude Code)", "")})
        self.assertIn("too old", cp.preflight(runner))

    def test_unparseable_version_proceeds(self):
        runner = FakeRunner({"--version": (0, "development build", "")})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(cp.preflight(runner))
        self.assertIn("could not parse", err.getvalue())


class TestRunCommand(unittest.TestCase):
    def test_child_stdin_is_devnull(self):
        # `cat` with inherited stdin would hang or echo the test runner's pipe;
        # with DEVNULL it exits immediately with no output.
        rc, out, err = cp.run_command(["cat"], timeout=10)
        self.assertEqual((rc, out, err), (0, "", ""))

    def test_missing_binary(self):
        # Exact errno varies by platform (FileNotFoundError, or PermissionError
        # from unreadable PATH entries under WSL); both must map to rc 127.
        rc, _out, err = cp.run_command(["definitely-not-a-real-binary-xyz"], timeout=5)
        self.assertEqual(rc, 127)
        self.assertIn("definitely-not-a-real-binary-xyz", err)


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

    def test_preflight_failure_exits_1_before_launching(self):
        runner = FakeRunner({"--version": (0, "2.0.0 (Claude Code)", "")})
        rc, _, err = self.spawn(self.spec_text([self.session("a")]), runner=runner)
        self.assertEqual(rc, 1)
        self.assertIn("too old", err)
        self.assertEqual(runner.calls_for("--bg"), [])
        self.assertEqual(self.registered_batches(), [])

    def test_successful_batch(self):
        runner = FakeRunner({"--bg": (0, "started", "")})
        rc, out, err = self.spawn(
            self.spec_text([self.session("a"), self.session("b")]), runner=runner
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(runner.calls_for("--bg")), 2)
        self.assertEqual(runner.calls_for("--bg")[0]["cwd"], str(self.cwd))
        self.assertRegex(out, r"a  session=[0-9a-f]{8}  ok")
        self.assertIn("cleanup", err)
        batches = self.registered_batches()
        self.assertEqual(len(batches), 1)
        self.assertEqual([s["name"] for s in batches[0]["sessions"]], ["a", "b"])
        for s in batches[0]["sessions"]:
            self.assertRegex(s["session_id"], r"^[0-9a-f-]{36}$")

    def test_session_id_passed_to_launch_matches_registry(self):
        runner = FakeRunner()
        self.spawn(self.spec_text([self.session("a")]), runner=runner)
        launch = runner.calls_for("--bg")[0]["argv"]
        sid = launch[launch.index("--session-id") + 1]
        self.assertEqual(self.registered_batches()[0]["sessions"][0]["session_id"], sid)

    def test_stagger_sleeps_once_after_first_success(self):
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
        runner = FakeRunner({"--bg": (1, "", "boom: no such flag")})
        rc, out, err = self.spawn(
            self.spec_text([self.session("a"), self.session("b")]), runner=runner
        )
        self.assertEqual(rc, 2)
        self.assertEqual(len(runner.calls_for("--bg")), 1)
        self.assertIn("FAILED", out)
        self.assertIn("aborting batch", err)
        self.assertEqual(self.registered_batches(), [])

    def test_environmental_failure_mid_batch_aborts(self):
        runner = FakeRunner({"--bg": [(0, "ok", ""), (124, "", "timed out"), (0, "ok", "")]})
        rc, out, err = self.spawn(
            self.spec_text([self.session("a"), self.session("b"), self.session("c")]),
            runner=runner,
        )
        self.assertEqual(rc, 2)
        self.assertEqual(len(runner.calls_for("--bg")), 2)  # c never attempted
        self.assertIn("aborting batch", err)
        names = [s["name"] for s in self.registered_batches()[0]["sessions"]]
        self.assertEqual(names, ["a"])

    def test_per_session_failure_mid_batch_continues(self):
        runner = FakeRunner({"--bg": [(0, "ok", ""), (1, "", "boom"), (0, "ok", "")]})
        rc, out, _ = self.spawn(
            self.spec_text([self.session("a"), self.session("b"), self.session("c")]),
            runner=runner,
        )
        self.assertEqual(rc, 2)
        self.assertIn("b  FAILED", out)
        names = [s["name"] for s in self.registered_batches()[0]["sessions"]]
        self.assertEqual(names, ["a", "c"])

    def test_registry_never_contains_unlaunched_sessions_on_success_path(self):
        runner = FakeRunner()
        self.spawn(self.spec_text([self.session("a")]), runner=runner)
        batch = self.registered_batches()[0]
        self.assertNotIn("launch_output", batch["sessions"][0])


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
        return (
            0,
            json.dumps(
                [
                    {"kind": "background", "sessionId": sid, "id": sid[:8], "status": "busy"}
                    for sid in session_ids
                ]
            ),
            "",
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

    def test_id_plus_all_is_rejected(self):
        self.seed_batch("20260706-010101-aaaa", [])
        rc, _, err = self.cleanup(["20260706-010101-aaaa", "--all"], runner=refusing_runner)
        self.assertEqual(rc, 1)
        self.assertIn("not both", err)

    def test_bare_cleanup_requires_single_batch(self):
        self.seed_batch("20260706-010000-aaaa", ["11111111-1111-1111-1111-111111111111"])
        self.seed_batch("20260706-020000-bbbb", ["22222222-2222-2222-2222-222222222222"])
        rc, _, err = self.cleanup([], runner=refusing_runner)
        self.assertEqual(rc, 1)
        self.assertIn("multiple batches", err)
        self.assertEqual(len(self.registered_batches()), 2)  # nothing touched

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
            {"agents": self.agents_json_for([live_sid]), "stop": (0, "stopped", "")}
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
            {"agents": self.agents_json_for([mine, other]), "stop": (0, "ok", "")}
        )
        rc, _, _ = self.cleanup([], runner=runner)
        self.assertEqual(rc, 0)
        stopped = [c["argv"][2] for c in runner.calls_for("stop")]
        self.assertEqual(stopped, [mine[:8]])

    def test_stop_not_found_is_treated_as_gone(self):
        sid = "11111111-1111-1111-1111-111111111111"
        self.seed_batch("20260706-010101-aaaa", [sid])
        runner = FakeRunner(
            {"agents": self.agents_json_for([sid]), "stop": (1, "", "No session found")}
        )
        rc, out, _ = self.cleanup([], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("gone     s0", out)
        self.assertEqual(self.registered_batches(), [])

    def test_failed_stop_keeps_registry(self):
        sid = "11111111-1111-1111-1111-111111111111"
        self.seed_batch("20260706-010101-aaaa", [sid])
        runner = FakeRunner(
            {"agents": self.agents_json_for([sid]), "stop": (1, "", "internal error")}
        )
        rc, out, err = self.cleanup([], runner=runner)
        self.assertEqual(rc, 2)
        self.assertIn("FAILED", out)
        self.assertIn("registry kept", err)
        self.assertEqual(len(self.registered_batches()), 1)

    def test_agents_unavailable_tries_full_uuid_then_short(self):
        sid = "11111111-1111-1111-1111-111111111111"
        self.seed_batch("20260706-010101-aaaa", [sid])
        runner = FakeRunner(
            {"agents": (1, "", "no tty"), "stop": [(1, "", "internal error"), (0, "ok", "")]}
        )
        rc, _, err = self.cleanup([], runner=runner)
        self.assertEqual(rc, 0)
        self.assertIn("blind", err)
        self.assertEqual([c["argv"][2] for c in runner.calls_for("stop")], [sid, sid[:8]])
        self.assertEqual(self.registered_batches(), [])

    def test_agents_stderr_noise_does_not_corrupt_json(self):
        # A warning on stderr alongside valid stdout JSON must not push
        # cleanup into blind mode.
        sid = "11111111-1111-1111-1111-111111111111"
        self.seed_batch("20260706-010101-aaaa", [sid])
        agents_rc, agents_json, _ = self.agents_json_for([sid])
        runner = FakeRunner(
            {
                "agents": (agents_rc, agents_json, "warning: update available"),
                "stop": (0, "ok", ""),
            }
        )
        rc, out, err = self.cleanup([], runner=runner)
        self.assertEqual(rc, 0)
        self.assertNotIn("blind", err)
        self.assertIn("stopped  s0", out)

    def test_all_flag_targets_every_batch(self):
        sids = [
            "11111111-1111-1111-1111-111111111111",
            "22222222-2222-2222-2222-222222222222",
        ]
        self.seed_batch("20260706-010000-aaaa", [sids[0]])
        self.seed_batch("20260706-020000-bbbb", [sids[1]])
        runner = FakeRunner({"agents": self.agents_json_for(sids), "stop": (0, "ok", "")})
        rc, _, _ = self.cleanup(["--all"], runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual(len(runner.calls_for("stop")), 2)
        self.assertEqual(self.registered_batches(), [])


if __name__ == "__main__":
    unittest.main()
