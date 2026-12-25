"""
Observations logged without a known time: the PiFinder logs them with the
system clock and an uncertain-time mark, the web pages show and list them,
and the user corrects the date and the time there.
"""

import datetime
import json
from types import SimpleNamespace

import pytest
import pytz

from PiFinder import obslog
from PiFinder import server as server_module
from PiFinder import web_observations
from PiFinder.db.observations_db import ObservationsDatabase
from PiFinder.observing_nights import TIME_CORRECTED, TIME_UNCERTAIN

pytestmark = pytest.mark.unit

BRUSSELS = "Europe/Brussels"
LOCATION = SimpleNamespace(lat=51.05, lon=3.72, timezone=BRUSSELS)


def _epoch(year, month, day, hour, minute=0, zone=BRUSSELS):
    naive = datetime.datetime(year, month, day, hour, minute)  # noqa: DTZ001
    return pytz.timezone(zone).localize(naive).timestamp()


class _UnmappedObservationsDatabase(ObservationsDatabase):
    """Without the objects DB, which unit tests do not have."""

    def _resolve_object_id(self, catalog, sequence):
        return None

    def _resolve_listings(self, object_id):
        return []


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "observations.db"


@pytest.fixture
def obs_db(db_path):
    db = _UnmappedObservationsDatabase(db_path)
    yield db
    db.close()


class SharedState:
    def __init__(self, local_datetime=None, location=LOCATION):
        self._local_datetime = local_datetime
        self._location = location

    def local_datetime(self):
        return self._local_datetime

    def location(self):
        return self._location


def _log(monkeypatch, db_path, shared_state, notes=None):
    monkeypatch.setattr(
        obslog,
        "ObservationsDatabase",
        lambda: _UnmappedObservationsDatabase(db_path),
    )
    session = obslog.Observation_session(shared_state, "run-1")
    return session.log_object("M", 31, None, notes or {"schema_ver": 3})


# --- Logging on the PiFinder ------------------------------------------------


def test_no_time_logs_with_the_system_clock_and_marks_it(monkeypatch, db_path):
    before = datetime.datetime.now(datetime.timezone.utc).timestamp()
    result = _log(monkeypatch, db_path, SharedState(local_datetime=None))
    after = datetime.datetime.now(datetime.timezone.utc).timestamp()

    assert result
    db = _UnmappedObservationsDatabase(db_path)
    (log,) = db.get_uncertain_logs()
    assert before <= log["epoch"] <= after
    assert json.loads(log["notes"])[TIME_UNCERTAIN] is True
    db.close()


def test_known_time_is_not_marked(monkeypatch, db_path):
    now = datetime.datetime(2026, 12, 20, 21, 0, tzinfo=datetime.timezone.utc)
    assert _log(monkeypatch, db_path, SharedState(local_datetime=now))
    db = _UnmappedObservationsDatabase(db_path)
    assert db.get_uncertain_logs() == []
    (night,) = db.get_nights()
    assert night["uncertain"] == 0
    db.close()


def test_no_location_still_logs(monkeypatch, db_path):
    assert _log(monkeypatch, db_path, SharedState(local_datetime=None, location=None))
    db = _UnmappedObservationsDatabase(db_path)
    (log,) = db.get_uncertain_logs()
    assert log["timezone"] is None and log["lat"] is None
    db.close()


def test_the_caller_notes_are_not_changed(monkeypatch, db_path):
    notes = {"schema_ver": 3}
    _log(monkeypatch, db_path, SharedState(local_datetime=None), notes)
    assert notes == {"schema_ver": 3}


# --- The database -----------------------------------------------------------


def _uncertain_entry(db, epoch, sequence=31):
    db.create_obs_session(epoch, 51.05, 3.72, BRUSSELS, "run-1")
    return db.log_object(
        "run-1", epoch, "M", sequence, None, {"schema_ver": 3, TIME_UNCERTAIN: True}
    )


def test_nights_count_the_uncertain_times(obs_db):
    epoch = _epoch(2026, 12, 18, 21)
    _uncertain_entry(obs_db, epoch)
    obs_db.log_object("run-1", epoch + 600, "M", 42, None, {"schema_ver": 3})
    (night,) = obs_db.get_nights()
    assert night["uncertain"] == 1
    assert web_observations.night_summary([night])["uncertain_count"] == 1


def test_correction_sets_the_time_and_the_mark(obs_db):
    observation_id = _uncertain_entry(obs_db, _epoch(1970, 1, 1, 1))
    corrected = _epoch(2026, 12, 18, 22, 15)

    assert obs_db.set_observation_time(observation_id, corrected)

    assert obs_db.get_uncertain_logs() == []
    log = obs_db.get_log(observation_id)
    assert log["epoch"] == corrected
    assert log["night_key"] == "2026-12-18"
    notes = json.loads(log["notes"])
    assert TIME_UNCERTAIN not in notes and notes[TIME_CORRECTED] is True
    assert notes["schema_ver"] == 3


def test_correction_of_an_unknown_observation(obs_db):
    assert obs_db.set_observation_time(999, _epoch(2026, 12, 18, 22)) is False


# --- The web pages ----------------------------------------------------------


def test_form_epoch_uses_the_session_timezone():
    assert web_observations.form_epoch("2026-12-18", "22:15", BRUSSELS) == _epoch(
        2026, 12, 18, 22, 15
    )
    # Summer time in Brussels is UTC+2.
    assert web_observations.form_epoch("2026-07-18", "23:00", BRUSSELS) == _epoch(
        2026, 7, 18, 23
    )
    assert web_observations.form_epoch("2026-12-18", "22:15", None) == _epoch(
        2026, 12, 18, 22, 15, zone="UTC"
    )


@pytest.mark.parametrize(
    "date_text, time_text",
    [
        ("", "22:15"),
        ("2026-12-18", ""),
        ("18/12/2026", "22:15"),
        ("2026-02-30", "1:00"),
    ],
)
def test_form_epoch_refuses_an_invalid_entry(date_text, time_text):
    assert web_observations.form_epoch(date_text, time_text, BRUSSELS) is None


def test_decorated_log_has_the_marks_and_no_chip_for_them():
    (uncertain, corrected) = web_observations.decorate_logs(
        [
            {"notes": json.dumps({TIME_UNCERTAIN: True}), "session_uid": "a"},
            {"notes": json.dumps({TIME_CORRECTED: True}), "session_uid": "a"},
        ]
    )
    assert uncertain["time_uncertain"] and not uncertain["time_corrected"]
    assert corrected["time_corrected"] and not corrected["time_uncertain"]
    assert uncertain["notes"]["chips"] == [] and corrected["notes"]["chips"] == []


@pytest.fixture
def client(monkeypatch, db_path):
    monkeypatch.setattr(
        server_module,
        "ObservationsDatabase",
        lambda: _UnmappedObservationsDatabase(db_path),
    )
    server = server_module.Server()
    server.app.testing = True
    test_client = server.app.test_client()
    with test_client.session_transaction() as session:
        session["authenticated"] = True
    return test_client


def test_uncertain_page_lists_and_corrects(client, db_path):
    db = _UnmappedObservationsDatabase(db_path)
    observation_id = _uncertain_entry(db, _epoch(1970, 1, 1, 1))
    db.close()

    nights = client.get("/observations").get_data(as_text=True)
    assert "/observations/uncertain" in nights
    page = client.get("/observations/uncertain").get_data(as_text=True)
    assert f'id="obs-{observation_id}"' in page
    assert 'type="date"' in page and 'type="time"' in page

    response = client.post(
        f"/observations/log/{observation_id}/time",
        data={"date": "2026-12-18", "time": "22:15"},
    )
    assert response.status_code == 302

    db = _UnmappedObservationsDatabase(db_path)
    assert db.get_log(observation_id)["epoch"] == _epoch(2026, 12, 18, 22, 15)
    db.close()
    page = client.get("/observations/uncertain").get_data(as_text=True)
    assert f'id="obs-{observation_id}"' not in page
    night = client.get("/observations/night/2026-12-18").get_data(as_text=True)
    assert "time corrected" in night


def test_invalid_correction_keeps_the_time(client, db_path):
    db = _UnmappedObservationsDatabase(db_path)
    epoch = _epoch(1970, 1, 1, 1)
    observation_id = _uncertain_entry(db, epoch)
    db.close()

    response = client.post(
        f"/observations/log/{observation_id}/time",
        data={"date": "not a date", "time": "22:15"},
    )
    assert response.status_code == 302
    assert f"error={observation_id}" in response.headers["Location"]
    page = client.get(response.headers["Location"]).get_data(as_text=True)
    assert "Enter a valid date and time." in page

    db = _UnmappedObservationsDatabase(db_path)
    assert db.get_log(observation_id)["epoch"] == epoch
    db.close()
