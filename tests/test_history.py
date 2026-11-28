"""Tests for Delios historical import helpers."""
import math
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "custom_components"))
# history module is importable as delios.history if custom_components is a package;
# fall back to direct file load.
import importlib.util

spec = importlib.util.spec_from_file_location(
    "delios_history", ROOT / "custom_components" / "delios" / "history.py"
)
history = importlib.util.module_from_spec(spec)
spec.loader.exec_module(history)


class AlignStartTest(unittest.TestCase):
    def test_hourly(self):
        dt = datetime(2026, 1, 2, 3, 45, 30)
        self.assertEqual(history.align_start(dt, 0), datetime(2026, 1, 2, 3, 0, 0))

    def test_daily(self):
        dt = datetime(2026, 1, 2, 3, 45, 30)
        self.assertEqual(history.align_start(dt, 1), datetime(2026, 1, 2, 0, 0, 0))

    def test_monthly(self):
        dt = datetime(2026, 1, 15, 3, 45, 30)
        self.assertEqual(history.align_start(dt, 2), datetime(2026, 1, 1, 0, 0, 0))


class BucketStartsTest(unittest.TestCase):
    def test_hourly_count(self):
        dt = datetime(2026, 1, 2, 3, 0, 0)
        starts = history.bucket_starts(dt, 3, 0)
        self.assertEqual(
            starts,
            [
                datetime(2026, 1, 2, 3, 0, 0),
                datetime(2026, 1, 2, 4, 0, 0),
                datetime(2026, 1, 2, 5, 0, 0),
            ],
        )

    def test_daily_count(self):
        dt = datetime(2026, 1, 2, 3, 0, 0)
        starts = history.bucket_starts(dt, 2, 1)
        self.assertEqual(
            starts, [datetime(2026, 1, 2, 0, 0, 0), datetime(2026, 1, 3, 0, 0, 0)]
        )

    def test_monthly_rollover(self):
        dt = datetime(2026, 11, 15, 0, 0, 0)
        starts = history.bucket_starts(dt, 3, 2)
        self.assertEqual(
            starts,
            [
                datetime(2026, 11, 1, 0, 0, 0),
                datetime(2026, 12, 1, 0, 0, 0),
                datetime(2027, 1, 1, 0, 0, 0),
            ],
        )


class SplitNetSeriesTest(unittest.TestCase):
    def test_split(self):
        imp, exp = history.split_net_series([2.0, -3.0, 0.0, None, "bad", float("nan")])
        self.assertEqual(imp, [2.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        self.assertEqual(exp, [0.0, 3.0, 0.0, 0.0, 0.0, 0.0])

    def test_empty(self):
        self.assertEqual(history.split_net_series(None), ([], []))
        self.assertEqual(history.split_net_series([]), ([], []))


class BuildStatisticsTest(unittest.TestCase):
    def test_cumulative(self):
        values = [1.0, 2.0, 0.5]
        rows = history.build_statistics(values, datetime(2026, 1, 1, 0, 0, 0), 0, "sensor.x", baseline=10.0)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["sum"], 11.0)
        self.assertEqual(rows[1]["sum"], 13.0)
        self.assertEqual(rows[2]["sum"], 13.5)
        self.assertEqual(rows[0]["state"], 11.0)
        self.assertEqual(rows[0]["start"], datetime(2026, 1, 1, 0, 0, 0))
        self.assertEqual(rows[0]["end"], datetime(2026, 1, 1, 1, 0, 0))

    def test_none_values_treated_zero(self):
        rows = history.build_statistics([None, 2.0], datetime(2026, 1, 1, 0, 0, 0), 0, "sensor.x")
        self.assertEqual(rows[0]["sum"], 0.0)
        self.assertEqual(rows[1]["sum"], 2.0)

    def test_baseline_clamped_by_caller(self):
        # baseline passed through unchanged
        rows = history.build_statistics([1.0], datetime(2026, 1, 1, 0, 0, 0), 0, "sensor.x", baseline=5.0)
        self.assertEqual(rows[0]["sum"], 6.0)


class BuildMetadataTest(unittest.TestCase):
    def test_metadata(self):
        m = history.build_metadata("sensor.delios_grid_import_energy")
        self.assertEqual(m["statistic_id"], "sensor.delios_grid_import_energy")
        self.assertEqual(m["source"], "recorder")
        self.assertTrue(m["has_sum"])
        self.assertFalse(m["has_mean"])
        self.assertEqual(m["unit_of_measurement"], "kWh")


if __name__ == "__main__":
    unittest.main()
