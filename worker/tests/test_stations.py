from nexrad_worker.stations import load_stations


def test_load_stations_conus_list():
    st = {s.id: s for s in load_stations()}
    assert 140 <= len(st) <= 145
    assert st["KOKX"].tz == "America/New_York"
    assert abs(st["KOKX"].lat - 40.86555) < 0.01
    assert not any(i.startswith(("PA", "PH", "TJ", "PG")) for i in st)  # AK/HI/PR/GU prefixes
