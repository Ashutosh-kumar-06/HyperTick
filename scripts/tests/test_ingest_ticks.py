import unittest

import pyarrow as pa

from scripts.ingest_ticks import _normalize_columns


def table(timestamps, bid=None, ask=None, last=None, volume=None):
    count = len(timestamps)
    return pa.table({
        "timestamp_ns": timestamps,
        "bid": bid or [99.0] * count,
        "ask": ask or [101.0] * count,
        "last": last or [100.0] * count,
        "volume": volume or [10] * count,
    })


class IngestValidationTests(unittest.TestCase):
    def test_explicit_seconds_milliseconds_microseconds_and_nanoseconds(self):
        expected = 1_700_000_000_000_000_000
        for unit, value in (("s", 1_700_000_000), ("ms", 1_700_000_000_000),
                            ("us", 1_700_000_000_000_000), ("ns", expected)):
            with self.subTest(unit=unit):
                normalized = _normalize_columns(table([value]), unit)
                self.assertEqual(normalized["timestamp_ns"][0].as_py(), expected)

    def test_numeric_timestamp_without_explicit_unit_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "require --timestamp-unit"):
            _normalize_columns(table([1_700_000_000]), None)

    def test_nulls_bad_quotes_negative_volume_and_duplicates_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "null"):
            _normalize_columns(table([1, None]), "ns")
        with self.assertRaisesRegex(ValueError, "bid exceeds ask"):
            _normalize_columns(table([1], bid=[102.0], ask=[101.0]), "ns")
        with self.assertRaisesRegex(ValueError, "Volume cannot be negative"):
            _normalize_columns(table([1], volume=[-1]), "ns")
        with self.assertRaisesRegex(ValueError, "Duplicate timestamps"):
            _normalize_columns(table([1, 1]), "ns")

    def test_unordered_and_empty_datasets_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "chronologically ordered"):
            _normalize_columns(table([2, 1]), "ns")
        with self.assertRaisesRegex(ValueError, "empty"):
            _normalize_columns(table([]), "ns")


if __name__ == "__main__":
    unittest.main()
