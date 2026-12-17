from datetime import date

from nexrad_worker.cli import parse_args


def test_cli_parses_backfill():
    a = parse_args(["backfill", "--from", "2026-08-01", "--to", "2026-11-15", "--stations", "KOKX,KBOX"])
    assert a.cmd == "backfill" and a.start == date(2026, 8, 1) and a.end == date(2026, 11, 15)
    assert a.stations == ["KOKX", "KBOX"]


def test_cli_parses_live_defaults():
    a = parse_args(["live"])
    assert a.cmd == "live" and a.workers == 3 and a.ignore_season is False
    assert parse_args(["live", "--ignore-season"]).ignore_season is True


def test_cli_parses_bench_and_selftest():
    a = parse_args(["bench", "--station", "KOKX", "--night", "2025-10-01", "--workers", "4"])
    assert a.night == date(2025, 10, 1) and a.workers == 4
    assert parse_args(["selftest", "2025/10/01/KOKX/KOKX20251001_030416_V06"]).key.endswith("_V06")


def test_cli_live_can_limit_stations():
    assert parse_args(["live"]).stations is None
    assert parse_args(["live", "--stations", "kokx,KBOX"]).stations == ["KOKX", "KBOX"]
