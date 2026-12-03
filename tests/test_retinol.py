"""Retinol logging tests use temporary databases, never personal records."""

import re
from contextlib import closing
from datetime import date

import pytest

from app import create_app
from db import get_connection


@pytest.fixture
def retinol_app(tmp_path):
    return create_app({
        "TESTING": True,
        "DATABASE": tmp_path / "test.db",
        "BACKUP_DIR": tmp_path / "backups",
    })


def test_home_uses_night_routine_and_standalone_form_remains_available(retinol_app):
    client = retinol_app.test_client()
    home = client.get("/")
    assert b'href="/retinol"' not in home.data
    assert b'action="/night/start"' in home.data
    response = client.get("/retinol")
    assert response.status_code == 200
    assert f'value="{date.today().isoformat()}"'.encode() in response.data
    assert response.data.count(b'type="checkbox"') == 3
    assert b"checked" not in response.data
    assert b"No retinol usage logged yet." in response.data


@pytest.mark.parametrize("locations,flags", [
    (["face"], (1, 0, 0)),
    (["neck"], (0, 1, 0)),
    (["body"], (0, 0, 1)),
    (["face", "neck", "body"], (1, 1, 1)),
])
def test_locations_persist_after_restart_without_refresh_duplicates(retinol_app, locations, flags):
    client = retinol_app.test_client()
    response = client.post("/retinol", data={"date": "2026-12-01", "locations": locations})
    assert response.status_code == 302
    assert b"Retinol usage saved." in client.get(response.location).data
    restarted = create_app(dict(retinol_app.config))
    response = restarted.test_client().get("/retinol")
    assert response.status_code == 200
    assert b'datetime="2026-12-01"' in response.data
    labels = ", ".join(location.title() for location in locations)
    assert f"<p>{labels}</p>".encode() in response.data
    assert client.get("/retinol").status_code == 200
    with closing(get_connection(retinol_app.config["DATABASE"])) as conn:
        rows = conn.execute("SELECT * FROM retinol_logs").fetchall()
        assert len(rows) == 1
        assert rows[0]["date"] == "2026-12-01"
        assert tuple(rows[0][key] for key in ("face", "neck", "body")) == flags
        assert rows[0]["created_at"]
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM activity_logs").fetchone()[0] == 0


@pytest.mark.parametrize("updates", [
    {"date": ""}, {"date": "2026-02-30"}, {"date": "20261201"},
    {"locations": []}, {"locations": ["face", "unknown"]},
])
def test_invalid_entries_show_errors_without_saving_and_retain_valid_selections(retinol_app, updates):
    values = {"date": "2026-12-01", "locations": ["face", "body"]}
    values.update(updates)
    response = retinol_app.test_client().post("/retinol", data=values)
    assert response.status_code == 400
    assert b'role="alert"' in response.data
    assert b"Retinol usage saved." not in response.data
    assert f'value="{values["date"]}"'.encode() in response.data
    for location in values["locations"]:
        if location != "unknown":
            assert re.search(
                fr'value="{location}"\s+checked'.encode(), response.data,
            )
    with closing(get_connection(retinol_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM retinol_logs").fetchone()[0] == 0


def test_usage_sorts_by_recorded_date_then_latest_entry(retinol_app):
    client = retinol_app.test_client()
    for day, locations in [
        ("2026-12-01", ["face"]), ("2026-11-30", ["body"]), ("2026-12-01", ["neck", "body"]),
    ]:
        assert client.post("/retinol", data={"date": day, "locations": locations}).status_code == 302
    entries = re.findall(
        rb'<article class="card">.*?<time datetime="([^"]+)".*?<p>([^<]+)</p>',
        client.get("/retinol").data, re.DOTALL,
    )
    assert entries == [
        (b"2026-12-01", b"Neck, Body"),
        (b"2026-12-01", b"Face"),
        (b"2026-11-30", b"Body"),
    ]


def test_failed_save_is_logged_and_retains_selections_and_existing_entries(retinol_app, caplog):
    client = retinol_app.test_client()
    assert client.post("/retinol", data={"date": "2026-11-30", "locations": ["neck"]}).status_code == 302
    with closing(get_connection(retinol_app.config["DATABASE"])) as conn:
        conn.execute(
            """CREATE TRIGGER reject_retinol BEFORE INSERT ON retinol_logs
               BEGIN SELECT RAISE(ABORT, 'Retinol storage unavailable'); END"""
        )
        conn.commit()
    response = client.post("/retinol", data={"date": "2026-12-01", "locations": ["face", "body"]})
    assert response.status_code == 500
    assert b"Could not save this entry" in response.data
    assert b"Retinol usage saved." not in response.data
    assert b'value="2026-12-01"' in response.data
    for location in ("face", "body"):
        assert re.search(fr'value="{location}"\s+checked'.encode(), response.data)
    assert b'datetime="2026-11-30"' in response.data
    assert "Retinol log save failed" in caplog.text
    with closing(get_connection(retinol_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM retinol_logs").fetchone()[0] == 1


def test_startup_adds_new_table_without_changing_existing_catalog(retinol_app):
    with closing(get_connection(retinol_app.config["DATABASE"])) as conn:
        conn.execute("DROP TABLE retinol_logs")
        conn.execute(
            """INSERT INTO exercises (id, type, focus, name)
               VALUES (1, 'strength', 'Back', 'Existing exercise')"""
        )
        conn.commit()
        original = dict(conn.execute("SELECT * FROM exercises WHERE id = 1").fetchone())
    restarted = create_app(dict(retinol_app.config))
    assert restarted.test_client().get("/retinol").status_code == 200
    with closing(get_connection(retinol_app.config["DATABASE"])) as conn:
        assert dict(conn.execute("SELECT * FROM exercises WHERE id = 1").fetchone()) == original
        assert conn.execute("SELECT COUNT(*) FROM retinol_logs").fetchone()[0] == 0
