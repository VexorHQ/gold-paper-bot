import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import exness_adapter as ea

HERE = os.path.join(os.path.dirname(__file__), "..")

def _read(name):
    with open(os.path.join(HERE, name)) as f:
        return f.read()

def test_stale_status_keeps_last_sync_and_marks_error():
    prev = {"connected": True, "balance": 5000000, "equity": 4100000,
            "last_sync": "2026-12-22T08:17:50Z", "sync_seq": 123}
    out = ea.stale_status(prev, "account summary unavailable", now_ms=999000)
    assert out["balance"] == 5000000
    assert out["last_sync"] == prev["last_sync"]
    assert out["sync_seq"] == 123
    assert out["sync_error"] == "account summary unavailable"
    assert out["sync_error_at"] == 999000
    assert out["status_attempted_at"] == 999000
    assert "sync_error" not in prev

def test_stale_snapshot_is_published_not_silent():
    src = _read("exness_adapter.py")
    assert "publish_dashboard(prev)" in src
    assert "publish_dashboard(status)" in src

def test_dashboard_publish_waits_puback():
    src = _read("mqtt_control.py")
    assert "0x33" in src
    assert "PUBACK timeout" in src

def test_web_stops_extrapolation_when_sync_stale():
    src = _read("index.html")
    assert "accountExtrapolationOk" in src
    assert "x.sync_error" in src
    assert "age<=30" in src
    assert "t.recv_ms<lastSyncMs-2000" in src
    assert "errAt<=lastErrAt" in src

def test_web_labels_not_hardcoded_modal():
    src = _read("index.html")
    assert "5000000" not in src
    assert "Floating vs balance" in src
    assert "semua riwayat" in src
