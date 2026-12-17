from datetime import UTC, date, datetime

from conftest import KOKX, put
from nexrad_worker.scans import list_scans, parse_key, scans_for_night


def test_parse_key_rejects_mdm_and_other():
    assert parse_key("2025/10/01/KOKX/KOKX20251001_030416_V06").time == datetime(2025, 10, 1, 3, 4, 16, tzinfo=UTC)
    assert parse_key("2025/10/01/KOKX/KOKX20251001_030416_V06").station == "KOKX"
    assert parse_key("2025/10/01/KOKX/KOKX20251001_030416_V06_MDM") is None
    assert parse_key("2025/10/01/KOKX/KOKX20251001_030416_V08") is None


def test_list_dedupes_and_skips_mdm(public_bucket):
    put(public_bucket, ["2025/10/01/KOKX/KOKX20251001_030416_V06", "2025/10/01/KOKX/KOKX20251001_030416_V06_MDM",
                        "2025/10/01/KOKX/KOKX20251001_031255_V06"])
    assert [r.name for r in list_scans(public_bucket, "KOKX", date(2025, 10, 1))] == \
        ["KOKX20251001_030416_V06", "KOKX20251001_031255_V06"]


def test_scans_for_night_spans_utc_midnight(public_bucket):
    put(public_bucket, ["2025/10/01/KOKX/KOKX20251001_120000_V06",   # daytime before: out
                        "2025/10/01/KOKX/KOKX20251001_230000_V06",   # in
                        "2025/10/02/KOKX/KOKX20251002_030000_V06",   # in
                        "2025/10/02/KOKX/KOKX20251002_150000_V06"])  # daytime after: out
    assert [r.time.hour for r in scans_for_night(public_bucket, KOKX, date(2025, 10, 1))] == [23, 3]
