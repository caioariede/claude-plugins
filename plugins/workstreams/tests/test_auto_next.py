"""Tests for ws-automode step selection (auto_next.py)."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "skills" / "ws" / "scripts"))
sys.path.insert(0, str(ROOT / "skills" / "ws-automode" / "scripts"))

import ws_store as S  # noqa: E402
import auto_next as A  # noqa: E402
from test_ws_board import mkws, pr  # noqa: E402

SINCE = datetime(2026, 12, 16, tzinfo=timezone.utc)
AFTER = "2026-12-16T10:00:00Z"
BEFORE = "2026-12-01T00:00:00Z"


def unit(slug, *, done=0, total=0, pr_obj=None, repo="o/r", log=None,
         base="main"):
    u = S.Unit(slug=slug, branch=slug, repo=repo)
    u.tasks_done, u.tasks_total = done, total
    u.pr = pr_obj
    u.log = [(BEFORE, "created", f"base={base}")] + list(log or [])
    return u


def on(ts=AFTER):
    return (ts, "decision", A.ON)


def shipped(ts=AFTER):
    return (ts, "decision", A.SHIPPED)


def parked(reason="restack conflict", ts=AFTER):
    return (ts, "note", f"{A.PARKED_PREFIX}: {reason}")


def decide(ws, phases=None, max_new=8):
    phases = phases or {}
    return A.decide(ws, since=SINCE, repo="o/r", max_new=max_new,
                    phase_for=lambda u: phases.get(u.slug, "done"))


class TestHelpers(unittest.TestCase):
    def test_parse_ts_both_formats(self):
        self.assertEqual(A.parse_ts("2026-12-16T10:00:00Z").hour, 10)
        self.assertEqual(A.parse_ts("2026-12-16T10:00Z").hour, 10)
        self.assertIsNone(A.parse_ts("yesterday"))

    def test_parked_reason_only_since(self):
        self.assertEqual(
            A.parked_reason(unit("a", log=[parked("boom")]), SINCE), "boom")
        self.assertIsNone(
            A.parked_reason(unit("a", log=[parked(ts=BEFORE)]), SINCE))

    def test_started_since_counts_created_after(self):
        old = unit("old")
        new = unit("new", log=[(AFTER, "created", "base=main")])
        self.assertEqual(A.started_since(mkws([old, new]), SINCE), ["new"])

    def test_skipped_closure_follows_stack_and_needs(self):
        a = unit("a")
        b = unit("b", base="a")
        c = unit("c")
        c.needs = [S.Need("N1", "b")]
        d = unit("d")
        ws = mkws([a, b, c, d])
        self.assertEqual(A.skipped_closure(ws, {"a"}), {"a", "b", "c"})


class TestDecide(unittest.TestCase):
    def test_restack_first(self):
        drift = unit("a", total=2, done=1, pr_obj=pr(1, base="main"),
                     base="feat-x")
        build = unit("b", total=2, done=0)
        step = decide(mkws([drift, build]))
        self.assertEqual((step.kind, step.unit, step.rule),
                         ("move", "a", "restack"))

    def test_finish_when_not_shipped(self):
        a = unit("a", total=1, done=1, log=[on()])
        b = unit("b", total=2, done=0)
        step = decide(mkws([a, b]))
        self.assertEqual((step.kind, step.unit, step.rule),
                         ("move", "a", "finish"))

    def test_finish_when_extension_pending(self):
        a = unit("a", total=1, done=1, log=[on(), shipped()])
        step = decide(mkws([a]), phases={"a": "critic"})
        self.assertEqual((step.unit, step.rule), ("a", "finish"))

    def test_no_finish_when_shipped_and_done(self):
        a = unit("a", total=1, done=1, log=[on(), shipped()])
        self.assertEqual(decide(mkws([a])).kind, "idle")

    def test_no_finish_without_automode_on(self):
        a = unit("a", total=1, done=1)
        self.assertEqual(decide(mkws([a])).kind, "idle")

    def test_no_finish_when_merged_and_done(self):
        a = unit("a", total=1, done=1, pr_obj=pr(1, "MERGED"), log=[on()])
        self.assertEqual(decide(mkws([a])).kind, "idle")

    def test_resume_building_unit(self):
        a = unit("a", total=2, done=1)
        step = decide(mkws([a]), phases={"a": "loop"})
        self.assertEqual((step.kind, step.unit, step.rule),
                         ("move", "a", "resume"))

    def test_parked_and_dependents_skipped(self):
        a = unit("a", total=2, done=0, log=[parked()])
        b = unit("b", total=2, done=0, base="a")
        step = decide(mkws([a, b]))
        self.assertEqual(step.kind, "idle")
        self.assertEqual(step.parked, [("a", "restack conflict")])

    def test_stale_parked_note_does_not_park(self):
        a = unit("a", total=2, done=0, log=[parked(ts=BEFORE)])
        self.assertEqual(decide(mkws([a])).unit, "a")

    def test_start_planned_with_needs_met(self):
        p = S.PlannedUnit(slug="p", base="main", what="do p")
        step = decide(mkws(planned=[p]))
        self.assertEqual((step.kind, step.unit, step.what),
                         ("start", "p", "do p"))

    def test_planned_with_unmet_need_not_started(self):
        a = unit("a", total=2, done=0, log=[parked()])
        p = S.PlannedUnit(slug="p", base="main", needs=["a"], what="x")
        self.assertEqual(decide(mkws([a], planned=[p])).kind, "idle")

    def test_planned_on_parked_base_not_started(self):
        a = unit("a", total=1, done=1, log=[parked()])
        p = S.PlannedUnit(slug="p", base="a", what="x")
        self.assertEqual(decide(mkws([a], planned=[p])).kind, "idle")

    def test_propose_from_design(self):
        step = decide(mkws(design="~/specs/x-design.md"))
        self.assertEqual(step.kind, "propose")

    def test_cap_suppresses_start_and_propose_not_moves(self):
        new = unit("n", total=2, done=0,
                   log=[(AFTER, "created", "base=main")])
        p = S.PlannedUnit(slug="p", base="main", what="x")
        ws = mkws([new], planned=[p], design="~/specs/x-design.md")
        step = decide(ws, max_new=1)
        self.assertEqual((step.kind, step.unit), ("move", "n"))
        self.assertTrue(step.cap_reached)
        new.tasks_done = 2
        self.assertEqual(decide(ws, max_new=1).kind, "idle")

    def test_spike_moves_ignored(self):
        self.assertEqual(decide(mkws(spikes=[S.Spike(slug="s")])).kind,
                         "idle")

    def test_other_repo_unit_not_moved(self):
        a = unit("a", total=2, done=0, repo="x/y")
        step = decide(mkws([a]))
        self.assertEqual(step.kind, "idle")
        self.assertEqual(step.other_repo, ["a"])

    def test_waiting_open_pr_shipped_and_merged(self):
        open_pr = unit("a", total=1, done=1,
                       pr_obj=pr(1, base="main"))
        no_pr = unit("b", total=1, done=1, log=[on(), shipped()])
        merged = unit("c", total=1, done=1,
                      pr_obj=pr(2, "MERGED", base="main"))
        step = decide(mkws([open_pr, no_pr, merged]))
        self.assertEqual(step.waiting, ["a  pr=#1", "b"])

    def test_waiting_ignores_other_repo(self):
        a = unit("a", total=1, done=1, repo="x/y",
                 pr_obj=pr(1, base="main"))
        self.assertEqual(decide(mkws([a])).waiting, [])

    def test_bases_listed_and_excluded(self):
        open_pr = unit("a", total=1, done=1,
                       pr_obj=pr(1, base="main"))
        no_pr = unit("b", total=1, done=1)
        merged = unit("c", total=1, done=1,
                      pr_obj=pr(2, "MERGED", base="main"))
        park = unit("d", total=1, done=1, log=[parked()])
        building = unit("e", total=2, done=1)
        other = unit("f", total=1, done=1, repo="x/y")
        step = decide(mkws([open_pr, no_pr, merged, park, building,
                            other]))
        self.assertEqual([b.slug for b in step.bases], ["a", "b"])

    def test_bases_stacked_on_listed_unit(self):
        a = unit("a", total=1, done=1, pr_obj=pr(1, base="main"))
        b = unit("b", total=1, done=1, base="a",
                 pr_obj=pr(2, base="a"))
        step = decide(mkws([a, b]))
        self.assertEqual(step.bases,
                         [A.Base("a", "a", None),
                          A.Base("b", "b", "a")])

    def test_bases_stacked_on_unlisted_unit_is_none(self):
        a = unit("a", total=2, done=1)
        b = unit("b", total=1, done=1, base="a",
                 pr_obj=pr(2, base="a"))
        step = decide(mkws([a, b]))
        self.assertEqual(step.bases, [A.Base("b", "b", None)])

    def test_no_finish_when_parked(self):
        a = unit("a", total=1, done=1, log=[on(), parked()])
        self.assertEqual(decide(mkws([a])).kind, "idle")

    def test_no_restack_when_parked(self):
        a = unit("a", total=2, done=1, pr_obj=pr(1, base="main"),
                 base="feat-x", log=[parked()])
        self.assertEqual(decide(mkws([a])).kind, "idle")

    def test_dependents_resolved_by_branch(self):
        a = unit("a", total=2, done=0, log=[parked()])
        a.branch = "a-2"
        b = unit("b", total=2, done=0, base="a-2")
        ws = mkws([a, b])
        self.assertEqual(A.skipped_closure(ws, {"a"}), {"a", "b"})
        self.assertEqual(decide(ws).kind, "idle")

    def test_need_on_parked_followup_skipped(self):
        a = unit("a", total=2, done=0, log=[parked()])
        b = unit("b", total=2, done=0)
        b.needs = [S.Need("N1", "a:F1")]
        c = unit("c", total=2, done=0)
        c.needs = [S.Need("N1", "2026-01-01-demo:a:F1")]
        ws = mkws([a, b, c])
        self.assertEqual(A.skipped_closure(ws, {"a"}),
                         {"a", "b", "c"})

    def test_idle_when_nothing(self):
        self.assertEqual(decide(mkws()).kind, "idle")

    def test_propose_past_dropped_blocker(self):
        d = unit("d", total=2, done=0)
        d.dropped = True
        b = unit("b", total=2, done=0)
        b.needs = [S.Need("N1", "d")]
        ws = mkws([d, b], design="~/specs/x-design.md")
        step = decide(ws, phases={"b": "loop"})
        self.assertEqual(step.kind, "propose")
        self.assertIn("Design: ~/specs/x-design.md",
                      A.render(step).splitlines())


import os  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
from test_ws_board import write_ws  # noqa: E402

SCRIPT = ROOT / "skills" / "ws-automode" / "scripts" / "auto_next.py"


class TestRender(unittest.TestCase):
    def test_move_line(self):
        a = unit("a", total=2, done=0)
        out = A.render(decide(mkws([a]), phases={"a": "loop"}))
        self.assertEqual(out.splitlines()[0], "move a resume")

    def test_workstream_line_follows_step_line(self):
        a = unit("a", total=2, done=0)
        lines = A.render(
            decide(mkws([a]), phases={"a": "loop"})).splitlines()
        self.assertEqual(lines[1], "Workstream: 2026-01-01-demo")

    def test_start_lines(self):
        p = S.PlannedUnit(slug="p", base="main", what="do p")
        lines = A.render(decide(mkws(planned=[p]))).splitlines()
        self.assertEqual(lines[:3], ["start p", "What: do p",
                                     "Workstream: 2026-01-01-demo"])

    def test_propose_blocks_and_bases(self):
        a = unit("a", total=1, done=1, pr_obj=pr(1, base="main"),
                 log=[on(), shipped()])
        b = unit("b", total=1, done=1, pr_obj=pr(2, base="a"), base="a",
                 log=[on(), shipped()])
        m = unit("m", total=1, done=1, pr_obj=pr(3, "MERGED"))
        w = unit("w", total=2, done=0, log=[parked()])
        x = unit("x", total=1, done=1, repo="x/y")
        ws = mkws([a, b, m, w, x], design="~/specs/x-design.md")
        out = A.render(decide(ws))
        lines = out.splitlines()
        self.assertEqual(lines[0], "propose")
        self.assertIn("Design: ~/specs/x-design.md", lines)
        self.assertIn("Bases:", lines)
        self.assertIn("- a  branch=a", lines)
        self.assertIn("- b  branch=b  stacked-on=a", lines)
        last = lines.index("- b  branch=b  stacked-on=a")
        self.assertEqual(lines[last + 1], "Workstream: 2026-01-01-demo")
        self.assertNotIn("- m  branch=m", lines)
        self.assertNotIn("- w  branch=w", lines)
        self.assertNotIn("- x  branch=x", lines)
        self.assertIn("Parked:", lines)
        self.assertIn("- w - restack conflict", lines)
        self.assertIn("- a  pr=#1", lines)
        self.assertIn("OtherRepo:", lines)

    def test_bases_exclude_building(self):
        a = unit("a", total=2, done=1)
        ws = mkws([a], design="~/specs/x-design.md")
        self.assertEqual(decide(ws, phases={"a": "loop"}).bases, [])

    def test_cap_line(self):
        new = unit("n", total=1, done=1,
                   log=[(AFTER, "created", "base=main")])
        out = A.render(decide(mkws([new]), max_new=1))
        self.assertIn("Cap: reached", out.splitlines())


class TestCli(unittest.TestCase):
    def _run(self, store, *args):
        env = dict(os.environ, WS_STORE=str(store))
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], env=env,
            cwd=str(store), capture_output=True, text=True)

    def test_many_workstreams_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp)
            write_ws(store, "2026-01-01-one")
            write_ws(store, "2026-01-01-two")
            r = self._run(store, "--since", AFTER, "--repo", "o/r")
            self.assertEqual(r.returncode, 2)
            self.assertTrue(r.stderr.startswith("MANY_WORKSTREAMS"))

    def test_bad_since_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self._run(Path(tmp), "--since", "nope", "--repo", "o/r")
            self.assertEqual(r.returncode, 2)
            self.assertTrue(r.stderr.startswith("BAD_ARGS"))

    def test_propose_from_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp)
            write_ws(store, "2026-01-01-one", workstream_md=(
                "---\nname: one\ndesign: ~/specs/x-design.md\n---\n"))
            r = self._run(store, "2026-01-01-one", "--since", AFTER,
                          "--repo", "o/r")
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = r.stdout.splitlines()
            self.assertEqual(lines[0], "propose")
            i = lines.index("Bases:")
            self.assertEqual(lines[i + 1],
                             "Workstream: 2026-01-01-one")


if __name__ == "__main__":
    unittest.main()
