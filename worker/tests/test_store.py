from datetime import date

from conftest import OUR_BUCKET
from nexrad_worker.scans import parse_key
from nexrad_worker.store import Store

REF = parse_key("2025/10/02/KOKX/KOKX20251002_030416_V06")
ND = date(2025, 10, 1)


def test_keys_are_versioned(env):
    st = env.store
    assert st.profile_key(REF, ND) == "v=1/profiles/station=KOKX/date=2025-10-01/KOKX20251002_030416_V06.parquet"
    assert st.fivemin_key("KOKX", ND) == "v=1/fivemin/station=KOKX/date=2025-10-01/part.parquet"
    assert st.nightly_key("KOKX", ND) == "v=1/nightly/station=KOKX/date=2025-10-01.parquet"
    assert st.failed_key(REF, ND) == "v=1/failed/station=KOKX/date=2025-10-01/KOKX20251002_030416_V06.json"


def test_other_version_prefix(env):
    assert Store(env.s3, OUR_BUCKET, version="v=bench").nightly_key("KOKX", ND).startswith("v=bench/")


def test_list_nightly_modified_after(env):
    from datetime import UTC, datetime, timedelta
    env.store.put_nightly({"station": "KOKX", "date": ND, "reflectivity": 1.0})
    keys = env.store.list_nightly(None)
    assert [k for k, _ in keys] == ["v=1/nightly/station=KOKX/date=2025-10-01.parquet"]
    assert env.store.list_nightly(datetime.now(UTC) + timedelta(hours=1)) == []
