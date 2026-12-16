"""Tests for ws-automode log markers (mark.py)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_ws_board import ledger, write_ws  # noqa: E402

SCRIPT = ROOT / "skills" / "ws-automode" / "scripts" / "mark.py"
WS = "2026-01-01-demo"


class TestMark(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Path(self.tmp.name)
        write_ws(self.store, WS,
                 units_md=ledger('a  "A"  repo=o/r  branch=a'),
                 units={"a": {"log": "# log\n"}})
        self.log = self.store / WS / "units" / "a" / "log.md"

    def tearDown(self):
        self.tmp.cleanup()

    def run_mark(self, *args):
        env = dict(os.environ, WS_STORE=str(self.store))
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              env=env, cwd=str(self.store),
                              capture_output=True, text=True)

    def test_on_is_idempotent(self):
        self.assertEqual(self.run_mark(f"{WS}:a", "on").returncode, 0)
        r = self.run_mark(f"{WS}:a", "on")
        self.assertTrue(r.stdout.startswith("unchanged"))
        self.assertEqual(self.log.read_text().count("automode=on"), 1)

    def test_shipped_line_format(self):
        self.run_mark(f"{WS}:a", "shipped")
        last = self.log.read_text().splitlines()[-1]
        self.assertRegex(
            last, r"^- \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ  decision  "
                  r"automode=shipped$")

    def test_parked_appends_every_time(self):
        self.run_mark(f"{WS}:a", "parked", "restack", "conflict")
        self.run_mark(f"{WS}:a", "parked", "restack", "conflict")
        text = self.log.read_text()
        self.assertEqual(
            text.count("note  automode parked: restack conflict"), 2)

    def test_parked_multiline_reason_is_one_line(self):
        before = self.log.read_text().splitlines()
        r = self.run_mark(f"{WS}:a", "parked",
                          "verify failed:\n- test_x\n  - boom")
        self.assertEqual(r.returncode, 0, r.stderr)
        after = self.log.read_text().splitlines()
        self.assertEqual(len(after), len(before) + 1)
        self.assertTrue(after[-1].endswith(
            "note  automode parked: verify failed: - test_x - boom"))

    def test_critic_round_appends_every_time(self):
        self.assertEqual(
            self.run_mark(f"{WS}:a", "critic-round").returncode, 0)
        self.run_mark(f"{WS}:a", "critic-round")
        last = self.log.read_text().splitlines()[-1]
        self.assertRegex(
            last, r"^- \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ  note  "
                  r"automode critic round: stored critic.md$")
        self.assertEqual(
            self.log.read_text().count("automode critic round"), 2)

    def test_parked_needs_reason(self):
        r = self.run_mark(f"{WS}:a", "parked")
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith("BAD_ARGS"))

    def test_unknown_marker(self):
        r = self.run_mark(f"{WS}:a", "merged")
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
