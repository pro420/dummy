import csv
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path

import ai_usage_tracker as t


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = t.UsageStore(":memory:")
        self.today = date.today()

    def tearDown(self):
        self.store.close()

    def test_add_and_totals(self):
        d = self.today.isoformat()
        self.store.add(day=d, tool="Claude", prompts=5, minutes=30, cost=1.5)
        self.store.add(day=d, tool="chatgpt", prompts=3, input_tokens=100, output_tokens=50)
        tot = self.store.totals(d, d)
        self.assertEqual(tot["sessions"], 2)
        self.assertEqual(tot["prompts"], 8)
        self.assertEqual(tot["input_tokens"] + tot["output_tokens"], 150)
        self.assertAlmostEqual(tot["cost"], 1.5)

    def test_summary_by_tool_normalises_case(self):
        d = self.today.isoformat()
        self.store.add(day=d, tool="Claude", prompts=1)
        self.store.add(day=d, tool="claude ", prompts=2)
        rows = self.store.summary(d, d, "tool")
        self.assertEqual([(r["key"], r["prompts"]) for r in rows], [("claude", 3)])

    def test_delete(self):
        i = self.store.add(day=self.today.isoformat(), tool="x")
        self.assertTrue(self.store.delete(i))
        self.assertFalse(self.store.delete(i))

    def test_streak(self):
        for n in (0, 1, 2, 4):
            self.store.add(day=(self.today - timedelta(days=n)).isoformat(), tool="x")
        self.assertEqual(self.store.streak(self.today), 3)

    def test_streak_counts_from_yesterday(self):
        self.store.add(day=(self.today - timedelta(days=1)).isoformat(), tool="x")
        self.assertEqual(self.store.streak(self.today), 1)

    def test_budget_over_limit(self):
        d = self.today.isoformat()
        self.store.set_setting("daily_cost", "1")
        self.store.add(day=d, tool="x", cost=2)
        self.assertTrue(any("OVER LIMIT" in w for w in t.budget_warnings(self.store, d)))


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            t.main(["--db", str(self.db), *args])
        return buf.getvalue()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "u.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_log_today_export_import_roundtrip(self):
        self.run_cli("log", "claude", "--prompts", "4", "--minutes", "20", "--note", "code")
        self.assertIn("claude", self.run_cli("today"))
        out_csv = Path(self.tmp.name) / "out.csv"
        self.run_cli("export", str(out_csv))
        rows = list(csv.DictReader(out_csv.open()))
        self.assertEqual(rows[0]["tool"], "claude")
        self.assertEqual(rows[0]["prompts"], "4")
        self.run_cli("import", str(out_csv))
        self.assertIn("2 sessions", self.run_cli("summary", "--by", "tool"))

    def test_invalid_date_rejected(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()):
            import contextlib
            with contextlib.redirect_stderr(io.StringIO()):
                t.main(["--db", str(self.db), "log", "x", "--date", "nope"])


if __name__ == "__main__":
    unittest.main()
