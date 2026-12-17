import pytest

from conftest import SPIKE, write_exe
from nexrad_worker.vol2bird import Vol2BirdError, Vol2BirdTimeout, run_vol2bird


def test_timeout_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("RSCRIPT", str(write_exe(tmp_path, "sleep 5")))
    with pytest.raises(Vol2BirdTimeout):
        run_vol2bird(tmp_path / "x", timeout_s=1)


def test_nonzero_exit_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("RSCRIPT", str(write_exe(tmp_path, "echo boom >&2; exit 3")))
    with pytest.raises(Vol2BirdError, match="boom"):
        run_vol2bird(tmp_path / "x")


@pytest.mark.needs_r
def test_real_scan_profile(spike_r_env):
    df = run_vol2bird(SPIKE / "data/KOKX20251001_030416_V06")
    assert len(df) == 25 and df["height"].tolist()[:2] == [0, 200]
    assert 200 < df.loc[0, "dd"] < 260          # southwest-bound fall migration, matches spike


def test_timeout_kills_child_processes_promptly(tmp_path, monkeypatch):
    import time
    monkeypatch.setenv("RSCRIPT", str(write_exe(tmp_path, "sleep 30")))
    t0 = time.monotonic()
    with pytest.raises(Vol2BirdTimeout):
        run_vol2bird(tmp_path / "x", timeout_s=1)
    assert time.monotonic() - t0 < 5


def test_single_thread_libtorch_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    monkeypatch.setenv("RSCRIPT", str(write_exe(tmp_path, 'echo "omp=$OMP_NUM_THREADS mkl=$MKL_NUM_THREADS" >&2; exit 1')))
    with pytest.raises(Vol2BirdError, match="omp=1 mkl=1"):
        run_vol2bird(tmp_path / "x")


def test_thread_count_can_be_overridden(tmp_path, monkeypatch):
    monkeypatch.setenv("OMP_NUM_THREADS", "4")
    monkeypatch.setenv("RSCRIPT", str(write_exe(tmp_path, 'echo "omp=$OMP_NUM_THREADS" >&2; exit 1')))
    with pytest.raises(Vol2BirdError, match="omp=4"):
        run_vol2bird(tmp_path / "x")


def test_header_only_csv_is_a_vol2bird_error(tmp_path, monkeypatch):
    monkeypatch.setenv("RSCRIPT", str(write_exe(tmp_path, ': > "$3"')))   # $3 = out.csv; writes an empty file
    with pytest.raises(Vol2BirdError, match="unreadable"):
        run_vol2bird(tmp_path / "x")


def test_signal_kill_is_not_a_strike(tmp_path, monkeypatch):
    from nexrad_worker.vol2bird import Vol2BirdKilled
    monkeypatch.setenv("RSCRIPT", str(write_exe(tmp_path, "kill -9 $$")))
    with pytest.raises(Vol2BirdKilled) as e:
        run_vol2bird(tmp_path / "x")
    assert not isinstance(e.value, Vol2BirdError)


def test_slot_cap_serializes_processes(tmp_path, monkeypatch):
    import threading
    import time
    out = tmp_path / "out"
    monkeypatch.setenv("VOL2BIRD_SLOT_DIR", str(tmp_path / "slots"))
    monkeypatch.setenv("VOL2BIRD_SLOTS", "1")
    monkeypatch.setenv("RSCRIPT", str(write_exe(tmp_path, f'sleep 1; echo "height" > "$3"; echo x >> {out}')))
    t0 = time.monotonic()
    ts = [threading.Thread(target=run_vol2bird, args=(tmp_path / "x",)) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert time.monotonic() - t0 >= 1.9 and out.read_text().count("x") == 2
