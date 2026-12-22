"""query_history must report the last value logged before the window (`before`).

SQL Logger writes a row only on change, so a value that has sat still since
before the window has no in-window rows.  Uses a real temp-file sqlite DB.
"""
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "Domio.indigoPlugin" / "Contents" / "Server Plugin"))

from history_db import HistoryDB, _local_walltime_epoch_to_utc  # noqa: E402

FMT = "%Y-%m-%d %H:%M:%S"


def _ago(**kw):
    return (datetime.now() - timedelta(**kw)).replace(microsecond=0)


def _true_epoch(dt):
    return int(dt.timestamp())


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "history.sqlite")
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE "device_history_1" '
                 '(id INTEGER PRIMARY KEY, ts TEXT, "setpoint" REAL, "onstate" INTEGER)')
    conn.commit()
    conn.close()
    return HistoryDB("sqlite", Mock(), sqlite_path=path)


def _insert(db, rows):
    conn = sqlite3.connect(db.sqlite_path)
    for dt, setpoint, onstate in rows:
        conn.execute('INSERT INTO "device_history_1" (ts, setpoint, onstate) VALUES (?, ?, ?)',
                     (dt.strftime(FMT), setpoint, onstate))
    conn.commit()
    conn.close()


def test_value_before_window_none_inside(db):
    t = _ago(hours=5)
    _insert(db, [(t, 19.5, None)])
    r = db.query_history(1, "setpoint", "1h")
    assert r["points"] == []
    assert r["before"] == {"t": _true_epoch(t), "v": 19.5}
    assert r["current"] is None and r["min"] is None and r["max"] is None


def test_value_before_and_inside(db):
    old, new = _ago(hours=5), _ago(minutes=20)
    _insert(db, [(_ago(hours=9), 17.0, None), (old, 19.5, None), (new, 21.0, None)])
    r = db.query_history(1, "setpoint", "1h")
    assert [p["v"] for p in r["points"]] == [21.0]
    assert r["before"] == {"t": _true_epoch(old), "v": 19.5}  # newest before window
    assert r["min"] == r["max"] == r["current"] == 21.0  # in-window only


def test_nothing_before_is_null(db):
    _insert(db, [(_ago(minutes=10), 20.0, None)])
    r = db.query_history(1, "setpoint", "1h")
    assert r["before"] is None
    assert len(r["points"]) == 1


def test_empty_table_has_before_key_null(db):
    r = db.query_history(1, "setpoint", "1h")
    assert r["points"] == [] and r["before"] is None


def test_bool_column(db):
    t = _ago(hours=3)
    _insert(db, [(t, None, 1)])
    r = db.query_history(1, "onstate", "1h")
    assert r["before"] == {"t": _true_epoch(t), "v": 1.0}


def test_bucketed_range_returns_before(db):
    t = _ago(hours=10)
    _insert(db, [(t, 18.25, None), (_ago(hours=1), 20.0, None)])
    r = db.query_history(1, "setpoint", "6h")
    assert r["before"] == {"t": _true_epoch(t), "v": 18.25}
    assert len(r["points"]) == 1


def test_null_values_before_window_are_skipped(db):
    good = _ago(hours=8)
    _insert(db, [(good, 18.0, None), (_ago(hours=6), None, 1), (_ago(hours=5), None, 1)])
    r = db.query_history(1, "setpoint", "1h")
    assert r["before"] == {"t": _true_epoch(good), "v": 18.0}


def test_epoch_matches_local_walltime_correction(db):
    t = _ago(hours=4)
    _insert(db, [(t, 1.0, None)])
    as_if_utc = int(t.replace(tzinfo=__import__("datetime").timezone.utc).timestamp())
    assert db.query_history(1, "setpoint", "1h")["before"]["t"] == _local_walltime_epoch_to_utc(as_if_utc)


def test_before_failure_is_reported_not_swallowed(db, monkeypatch):
    """A failed lookup must not look like 'no earlier value', and must not
    discard the in-window points that were found."""
    _insert(db, [(_ago(hours=5), 19.5, None), (_ago(minutes=10), 21.0, None)])

    def boom(*a, **k):
        raise RuntimeError("db went away")
    monkeypatch.setattr(db, "_query_before", boom)
    r = db.query_history(1, "setpoint", "1h")
    assert r["before"] is None
    assert "db went away" in r["before_error"]
    assert [p["v"] for p in r["points"]] == [21.0]


def test_before_failure_on_empty_window_still_reports_error(db, monkeypatch):
    monkeypatch.setattr(db, "_query_before", Mock(side_effect=RuntimeError("nope")))
    r = db.query_history(1, "setpoint", "1h")
    assert r["points"] == [] and r["before"] is None and "nope" in r["before_error"]


def test_non_numeric_before_value_reports_error_not_crash(db):
    conn = sqlite3.connect(db.sqlite_path)
    conn.execute('ALTER TABLE "device_history_1" ADD COLUMN "label" TEXT')
    conn.execute('INSERT INTO "device_history_1" (ts, label) VALUES (?, ?)',
                 (_ago(hours=5).strftime(FMT), "heating"))
    conn.commit()
    conn.close()
    r = db.query_history(1, "label", "1h")
    assert r["before"] is None
    assert "before_error" in r


def test_no_before_error_key_on_success(db):
    _insert(db, [(_ago(hours=5), 19.5, None)])
    assert "before_error" not in db.query_history(1, "setpoint", "1h")
