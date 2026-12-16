"""PT tests use synthetic exercises and temporary databases."""
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime

import pytest
from flask import template_rendered

from app import create_app, pt, tracking
from app.night import generate_stretches
from db import SCHEMA, get_connection, init_db
from import_data import save_exercises


@pytest.fixture
def pt_app(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 16, 11)

    monkeypatch.setattr(pt, "datetime", Clock)
    monkeypatch.setattr(tracking, "datetime", Clock)
    return create_app({
        "TESTING": True, "DATABASE": tmp_path / "test.db",
        "BACKUP_DIR": tmp_path / "backups",
    })


def player(client, location):
    response = client.get(location)
    assert response.status_code == 200
    encoded = re.search(
        rb'<script id="workout-data" type="application/json">(.*?)</script>',
        response.data, re.DOTALL,
    )[1]
    return json.loads(encoded)["items"]


def test_starts_all_nine_standing_then_table_then_floor_and_resumes(pt_app):
    client = pt_app.test_client()
    assert b"Start PT" in client.get("/").data
    start = client.post("/pt/start")
    items = player(client, start.location)
    assert [item["name"] for item in items] == [
        "Standing calf stretch on wall", "Single leg heel raise",
        "Single leg stance on foam pad", "Dumbbell squat",
        "Hip flexors stretch (Kendall)", "Double knee to chest",
        "Partial crunches", "Hip abduction", "Bridge with mini band",
    ]
    assert [item["on_floor"] for item in items] == [0] * 5 + [1] * 4
    assert all(item["block"] == "pt" for item in items)
    assert "Daily" in items[0]["dose"]
    assert "2-3 sets; 10 reps" in items[1]["dose"]
    assert "3-4x/week" in items[1]["dose"]
    assert "10 lb" in items[3]["dose"]
    assert "hold 1 second" in items[6]["dose"]
    assert "hold 2 seconds" in items[7]["dose"]
    assert "both left and right" in items[7]["dose"]
    assert "Blue" in items[8]["equipment"]
    assert "hold 3 seconds" in items[8]["dose"]
    assert [(items[i]["seconds"], items[i]["timer_reps"], items[i]["per_side"])
            for i in (0, 2, 4, 5)] == [
        (30, 2, 1), (30, 2, 1), (30, 3, 1), (30, 2, 0),
    ]
    assert client.post(items[0]["save_url"], json={"status": "done"}).status_code == 200
    assert client.post("/pt/start").location == start.location
    assert player(client, start.location)[0]["status"] == "done"
    restarted = create_app(pt_app.config).test_client()
    assert restarted.post("/pt/start").location == start.location
    assert player(restarted, start.location)[0]["status"] == "done"
    with closing(get_connection(pt_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM exercises").fetchone()[0] == 9


def test_reuses_catalog_identity_without_overwriting_and_snapshots_survive_edits(pt_app):
    with closing(get_connection(pt_app.config["DATABASE"])) as conn:
        conn.execute(
            """INSERT INTO exercises (id, type, focus, name, description, dose, seconds)
               VALUES (42, 'stretch', 'Back', 'Supine Knees to Chest', 'Original instructions', 'Original dose', 20)"""
        )
        conn.commit()
    client = pt_app.test_client()
    location = client.post("/pt/start").location
    knees = player(client, location)[5]
    assert knees["exercise_id"] == 42
    assert knees["name"] == "Double knee to chest"
    assert knees["seconds"] == 30
    with closing(get_connection(pt_app.config["DATABASE"])) as conn:
        row = conn.execute("SELECT * FROM exercises WHERE id = 42").fetchone()
        assert (row["description"], row["dose"], row["seconds"], row["pt_only"]) == (
            "Original instructions", "Original dose", 20, 0,
        )
        conn.execute("UPDATE exercises SET name = 'Renamed', dose = 'Changed', seconds = 5 WHERE id = 42")
        conn.commit()
    assert player(client, location)[5] == knees
    for item in player(client, location):
        assert client.post(item["save_url"], json={"status": "skipped"}).status_code == 200
    second = client.post("/pt/start")
    assert second.location != location
    assert player(client, second.location)[5]["exercise_id"] == 42


def test_strength_saves_summary_and_history_include_pt_metrics(pt_app):
    client = pt_app.test_client()
    location = client.post("/pt/start").location
    items = player(client, location)
    for item in items:
        payload = {"status": "done", "type": item["type"]}
        if item["type"] == "strength":
            payload["sets"] = [{"reps": 10, "weight": 10 if item["name"] == "Dumbbell squat" else 0}]
        assert client.post(item["save_url"], json=payload).status_code == 200
    summary = client.get(location, follow_redirects=True)
    assert b"Physical therapy (PT)" in summary.data
    assert b"9\n      completed" in summary.data
    assert b"10 lb" in summary.data
    assert b"Blue band" in summary.data
    assert client.post(items[0]["save_url"], json={"status": "pending"}).status_code == 409
    contexts = []

    def capture(sender, template, context, **extra):
        contexts.append(context)

    with template_rendered.connected_to(capture, pt_app):
        history = client.get("/history?month=2026-12&day=2026-12-16")
    assert history.status_code == 200
    dashboard = contexts[-1]["dashboard"]
    assert dashboard["week"]["active_days"] == 1
    assert dashboard["week"]["workouts"] == 1
    assert dashboard["week"]["minutes"] == dashboard["week"]["miles"] == 0
    assert dashboard["body_completed"] == 9
    assert len(dashboard["strength_choices"]) == 5
    assert b'badge-pt' in history.data
    assert b"PT (open)" not in history.data
    assert contexts[-1]["entries"][0]["day_type"] == "pt"


def test_open_and_skip_only_pt_badges_do_not_count_as_completed_workouts(pt_app):
    client = pt_app.test_client()
    location = client.post("/pt/start").location
    assert b"PT (open)" in client.get("/history").data
    for item in player(client, location):
        assert client.post(item["save_url"], json={"status": "skipped"}).status_code == 200
    assert b"PT (skipped)" in client.get("/history").data
    with closing(get_connection(pt_app.config["DATABASE"])) as conn:
        from app.history_metrics import build_dashboard
        sessions = conn.execute(
            """SELECT s.*, 0 AS done_count FROM sessions AS s"""
        ).fetchall()
        dashboard = build_dashboard(conn, sessions, [], datetime(2026, 12, 16).date(),
                                    datetime(2026, 12, 1).date())
        assert dashboard["week"]["active_days"] == dashboard["week"]["workouts"] == 0


def test_new_pt_variations_stay_out_of_regular_and_night_pools_and_survive_csv_import(pt_app):
    client = pt_app.test_client()
    client.post("/pt/start")
    # PT-only entries cannot fill the required capacity of an ordinary workout.
    assert client.post("/start", data={"day_type": "full"}).status_code == 400
    assert client.post("/start", data={"day_type": "flex"}).status_code == 400
    with closing(get_connection(pt_app.config["DATABASE"])) as conn:
        conn.execute(
            "INSERT INTO exercises (type, focus, name) VALUES ('stretch', 'Back', 'Ordinary stretch')"
        )
        conn.execute(
            "INSERT INTO night_routines (date, started_at) VALUES ('2026-12-16', '2026-12-16T21:00:00')"
        )
        generate_stretches(conn, 1)
        assert [row[0] for row in conn.execute(
            """SELECT e.name FROM night_stretch_items AS ni
               JOIN exercises AS e ON e.id = ni.exercise_id"""
        )] == ["Ordinary stretch"]
        conn.commit()
        save_exercises(conn, "strength", [])
        assert conn.execute("SELECT COUNT(*) FROM exercises WHERE pt_only = 1 AND active = 1").fetchone()[0] == 9


@pytest.mark.parametrize("change", ["active = 0", "type = 'strength'"])
def test_invalid_catalog_change_reports_error_and_creates_no_partial_session(pt_app, change):
    client = pt_app.test_client()
    client.post("/pt/start")
    with closing(get_connection(pt_app.config["DATABASE"])) as conn:
        conn.execute(f"UPDATE exercises SET {change} WHERE name = 'Double knee to chest'")
        conn.commit()
    response = client.post("/pt/start")
    assert response.status_code == 400
    assert b"Restore it in the exercise library" in response.data
    with closing(get_connection(pt_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM session_items").fetchone()[0] == 9


def test_failed_start_rolls_back_catalog_and_session_writes(pt_app, caplog):
    with closing(get_connection(pt_app.config["DATABASE"])) as conn:
        conn.execute("""CREATE TRIGGER reject_prescription BEFORE INSERT ON pt_prescriptions
                        BEGIN SELECT RAISE(FAIL, 'test failure'); END""")
    response = pt_app.test_client().post("/pt/start")
    assert response.status_code == 500
    assert "Could not start PT" in caplog.text
    with closing(get_connection(pt_app.config["DATABASE"])) as conn:
        for table in ("sessions", "session_items", "pt_prescriptions", "pt_exercises", "exercises"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_legacy_schema_upgrade_preserves_children_and_is_idempotent(tmp_path):
    with closing(get_connection(tmp_path / "legacy.db")) as conn:
        legacy = SCHEMA.replace("'full','flex','pt'", "'full','flex'").replace(
            "  pt_only INTEGER NOT NULL DEFAULT 0 CHECK (pt_only IN (0,1)),\n", "",
        )
        conn.executescript(legacy)
        conn.execute("INSERT INTO exercises (id,type,focus,name) VALUES (7,'strength','Back','Original')")
        conn.execute("INSERT INTO sessions VALUES (15,'2026-12-01','full','2026-12-01T10:00:00',NULL)")
        conn.execute("""INSERT INTO session_items (id,session_id,position,block,exercise_id,status)
                        VALUES (21,15,1,'strength',7,'done')""")
        conn.execute("INSERT INTO strength_sets VALUES (8,21,1,10,5)")
        conn.execute("INSERT INTO exercise_review_notes VALUES (9,7,21,'Original note','2026-12-01',NULL)")
        conn.commit()
        tables = ("exercises", "sessions", "session_items", "strength_sets", "exercise_review_notes")
        before = {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")] for table in tables}
        init_db(conn)
        init_db(conn)
        for table in tables:
            rows = [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
            if table == "exercises":
                rows = [row[:-1] for row in rows]
            assert rows == before[table]
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        conn.execute("INSERT INTO sessions VALUES (16,'2026-12-16','pt','2026-12-16T10:00:00',NULL)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO sessions VALUES (17,'2026-12-16','invalid','2026-12-16T10:00:00',NULL)")
