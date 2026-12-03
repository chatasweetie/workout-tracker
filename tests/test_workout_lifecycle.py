"""Workout lifecycle tests use synthetic records in temporary databases."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from app import create_app, reviews, tracking
from db import close_expired_sessions, get_connection


NOW = datetime(2026, 12, 2, 10, 30)


@pytest.fixture
def workout(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls):
            return NOW

    monkeypatch.setattr(tracking, "datetime", Clock)
    monkeypatch.setattr(reviews, "datetime", Clock)
    config = {
        "TESTING": True,
        "DATABASE": tmp_path / "workout.db",
        "BACKUP_DIR": tmp_path / "backups",
    }
    app = create_app(config)
    with closing(get_connection(config["DATABASE"])) as conn:
        conn.executemany(
            "INSERT INTO exercises (id, type, focus, name) VALUES (?, ?, 'Back', ?)",
            [(1, "strength", "Test press"), (2, "stretch", "Test stretch")],
        )
        conn.execute(
            """INSERT INTO sessions (id, date, day_type, started_at)
               VALUES (1, '2026-12-02', 'full', '2026-12-02T10:00:00')"""
        )
        conn.executemany(
            """INSERT INTO session_items
                   (id, session_id, position, block, exercise_id, note)
               VALUES (?, 1, ?, ?, ?, ?)""",
            [(1, 1, "strength", 1, "Keep this note"),
             (2, 2, "cooldown", 2, None)],
        )
        conn.execute(
            """INSERT INTO strength_sets (session_item_id, set_number, reps, weight)
               VALUES (1, 1, 8, 15)"""
        )
        conn.commit()
        yield app.test_client(), conn


def player_items(client):
    response = client.get("/session/1")
    assert response.status_code == 200
    encoded = re.search(
        rb'<script id="workout-data" type="application/json">(.*?)</script>',
        response.data, re.DOTALL,
    )[1]
    return json.loads(encoded)["items"]


def saved_sets(conn):
    return [
        tuple(row) for row in conn.execute(
            """SELECT set_number, reps, weight FROM strength_sets
               WHERE session_item_id = 1 ORDER BY set_number"""
        ).fetchall()
    ]


def test_strength_save_replaces_sets_and_survives_player_refresh(workout):
    client, conn = workout
    payload = {
        "type": "strength",
        "note": "Updated note",
        "sets": [
            {"reps": "", "weight": ""},
            {"reps": "12", "weight": "0"},
            {"reps": "", "weight": "20.5"},
            {"reps": "8", "weight": ""},
        ],
    }
    for _ in range(2):
        response = client.post("/api/items/1", json=payload)
        assert response.status_code == 200
        assert response.get_json() == {"ok": True, "status": "pending", "completed_at": None}
        assert saved_sets(conn) == [(1, 12, 0), (2, None, 20.5), (3, 8, None)]
    item = player_items(client)[0]
    assert item["note"] == "Updated note"
    assert item["sets"] == [
        {"set_number": 1, "reps": 12, "weight": 0},
        {"set_number": 2, "reps": None, "weight": 20.5},
        {"set_number": 3, "reps": 8, "weight": None},
    ]
    assert conn.execute("SELECT finished_at FROM sessions WHERE id = 1").fetchone()[0] is None


def test_omitted_sets_preserve_records_but_explicit_empty_sets_clear_them(workout):
    client, conn = workout
    assert client.post("/api/items/1", json={"note": "Note only"}).status_code == 200
    assert saved_sets(conn) == [(1, 8, 15)]
    assert client.post("/api/items/1", json={"sets": []}).status_code == 200
    assert saved_sets(conn) == []
    assert conn.execute("SELECT note FROM session_items WHERE id = 1").fetchone()[0] == "Note only"


def test_completion_is_stable_until_last_pending_item_finishes_and_then_locks_saves(workout):
    client, conn = workout
    first = client.post("/api/items/1", json={"status": "done"})
    assert first.status_code == 200
    assert first.get_json()["completed_at"] == NOW.isoformat(timespec="seconds")
    assert conn.execute("SELECT finished_at FROM sessions WHERE id = 1").fetchone()[0] is None
    conn.execute("UPDATE session_items SET completed_at = '2026-12-02T10:15:00' WHERE id = 1")
    conn.commit()
    assert client.post("/api/items/1", json={"note": "After completion"}).get_json()[
        "completed_at"
    ] == "2026-12-02T10:15:00"
    assert client.post("/api/items/2", json={"status": "skipped"}).status_code == 200
    assert conn.execute("SELECT finished_at FROM sessions WHERE id = 1").fetchone()[0] == (
        NOW.isoformat(timespec="seconds")
    )
    before = list(conn.iterdump())
    locked = client.post("/api/items/1", json={"status": "pending", "sets": []})
    assert locked.status_code == 409
    assert "already finished" in locked.get_json()["error"]
    assert list(conn.iterdump()) == before
    response = client.get("/session/1")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/session/1/summary")
    summary = client.get(response.headers["Location"])
    assert summary.status_code == 200
    assert b"1\n      completed" in summary.data
    assert b"8 reps" in summary.data and b"15.0 lb" in summary.data


def test_reverting_completed_item_to_pending_clears_completion_time_not_performance(workout):
    client, conn = workout
    assert client.post("/api/items/1", json={"status": "done"}).status_code == 200
    response = client.post("/api/items/1", json={"status": "pending"})
    assert response.status_code == 200
    assert response.get_json()["completed_at"] is None
    assert saved_sets(conn) == [(1, 8, 15)]
    assert conn.execute("SELECT finished_at FROM sessions WHERE id = 1").fetchone()[0] is None


@pytest.mark.parametrize("payload", [
    [], {"status": "invalid"}, {"note": 123}, {"sets": {}},
    {"sets": ["not a set"]},
    {"sets": [{"reps": 1.5, "weight": 20}]},
    {"sets": [{"reps": True, "weight": 20}]},
    {"sets": [{"reps": 10, "weight": -1}]},
    {"sets": [{"reps": 10, "weight": "NaN"}]},
    {"sets": [{"reps": 10, "weight": "Infinity"}]},
])
def test_invalid_saves_report_errors_without_changing_any_records(workout, payload):
    client, conn = workout
    before = list(conn.iterdump())
    response = client.post("/api/items/1", json=payload)
    assert response.status_code == 400
    assert response.get_json()["error"]
    assert list(conn.iterdump()) == before


def test_stretch_rejects_strength_sets_without_marking_it_completed(workout):
    client, conn = workout
    before = list(conn.iterdump())
    response = client.post("/api/items/2", json={
        "status": "done", "sets": [{"reps": 10, "weight": 20}],
    })
    assert response.status_code == 400
    assert "Only strength" in response.get_json()["error"]
    assert list(conn.iterdump()) == before


def test_set_write_failure_rolls_back_status_notes_and_replaced_sets(workout):
    client, conn = workout
    conn.execute(
        """CREATE TRIGGER fail_set_insert BEFORE INSERT ON strength_sets
           BEGIN SELECT RAISE(ABORT, 'Simulated set write failure'); END"""
    )
    conn.commit()
    before = list(conn.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match="Simulated set write failure"):
        client.post("/api/items/1", json={
            "status": "done", "note": "Must roll back", "sets": [{"reps": 10, "weight": 25}],
        })
    assert list(conn.iterdump()) == before


def test_finish_rejects_pending_items_and_is_idempotent_after_completion(workout):
    client, conn = workout
    response = client.post("/session/1/finish")
    assert response.status_code == 409
    assert "2 exercises are still pending" in response.get_json()["error"]
    assert conn.execute("SELECT finished_at FROM sessions WHERE id = 1").fetchone()[0] is None
    conn.execute("UPDATE session_items SET status = 'skipped' WHERE session_id = 1")
    conn.commit()
    assert client.post("/session/1/finish").get_json() == {
        "ok": True, "redirect": "/session/1/summary",
    }
    before = list(conn.iterdump())
    assert client.post("/session/1/finish").status_code == 200
    assert list(conn.iterdump()) == before


def test_player_closes_an_unfinished_session_with_no_pending_items(workout):
    client, conn = workout
    conn.execute("UPDATE session_items SET status = 'skipped' WHERE session_id = 1")
    conn.commit()
    response = client.get("/session/1")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/session/1/summary")
    assert conn.execute("SELECT finished_at FROM sessions WHERE id = 1").fetchone()[0] == (
        NOW.isoformat(timespec="seconds")
    )
    assert saved_sets(conn) == [(1, 8, 15)]


def test_review_creation_and_resolution_preserve_workout_and_hide_resolved_notes(workout):
    client, conn = workout
    before = [dict(row) for row in conn.execute("SELECT * FROM session_items").fetchall()]
    response = client.post("/api/items/1/reviews", json={"note": "  Check prescribed dose  "})
    assert response.status_code == 201
    review = response.get_json()["review"]
    assert review["note"] == "Check prescribed dose"
    stored = conn.execute("SELECT * FROM exercise_review_notes WHERE id = ?", (review["id"],)).fetchone()
    assert (stored["exercise_id"], stored["session_item_id"], stored["resolved_at"]) == (1, 1, None)
    assert [dict(row) for row in conn.execute("SELECT * FROM session_items").fetchall()] == before
    assert saved_sets(conn) == [(1, 8, 15)]
    assert player_items(client)[0]["reviews"] == [review]
    assert b"Check prescribed dose" in client.get("/reviews").data
    result = client.post(f"/reviews/{review['id']}/resolve")
    assert result.status_code == 302
    assert result.headers["Location"].endswith("/reviews?status=open")
    assert b"Check prescribed dose" not in client.get("/reviews").data
    assert b"Check prescribed dose" in client.get("/reviews?status=resolved").data
    assert player_items(client)[0]["reviews"] == []
    conn.execute(
        "UPDATE exercise_review_notes SET resolved_at = '2026-12-02T10:20:00' WHERE id = ?",
        (review["id"],),
    )
    conn.commit()
    before_resolve = list(conn.iterdump())
    assert client.post(f"/reviews/{review['id']}/resolve").status_code == 302
    assert list(conn.iterdump()) == before_resolve


@pytest.mark.parametrize("note", ["  ", 123, "x" * 5001])
def test_invalid_review_notes_do_not_create_records(workout, note):
    client, conn = workout
    before = list(conn.iterdump())
    response = client.post("/api/items/1/reviews", json={"note": note})
    assert response.status_code == 400
    assert response.get_json()["error"]
    assert list(conn.iterdump()) == before


def test_review_accepts_exact_length_limit_after_trimming(workout):
    client, conn = workout
    note = "x" * 5000
    response = client.post("/api/items/1/reviews", json={"note": f" {note} "})
    assert response.status_code == 201
    assert response.get_json()["review"]["note"] == note
    assert conn.execute("SELECT note FROM exercise_review_notes").fetchone()[0] == note


@pytest.mark.parametrize("method,path", [
    ("post", "/api/items/999"), ("post", "/api/items/999/reviews"),
    ("get", "/session/999"), ("post", "/session/999/finish"),
    ("post", "/reviews/999/resolve"),
])
def test_missing_workout_and_review_targets_do_not_create_records(workout, method, path):
    client, conn = workout
    before = list(conn.iterdump())
    response = client.open(path, method=method, json={"note": "Test", "status": "done"})
    assert response.status_code == 404
    assert list(conn.iterdump()) == before


def test_expiration_uses_strict_24_hour_cutoff_and_preserves_saved_history(workout):
    _, conn = workout
    conn.execute(
        "UPDATE sessions SET started_at = ? WHERE id = 1",
        ((NOW - timedelta(days=1, seconds=1)).isoformat(timespec="seconds"),),
    )
    conn.execute(
        """UPDATE session_items SET status = 'done', completed_at = '2026-12-01T10:35:00'
           WHERE id = 1"""
    )
    conn.execute(
        """INSERT INTO session_items (id, session_id, position, block, exercise_id, status, note)
           VALUES (3, 1, 3, 'cooldown', 2, 'skipped', 'Already skipped')"""
    )
    conn.execute(
        """INSERT INTO exercise_review_notes (exercise_id, session_item_id, note, created_at)
           VALUES (1, 1, 'Preserve review', '2026-12-01T10:35:00')"""
    )
    for identifier, age, finished_at in [
        (2, timedelta(days=1), None),
        (3, timedelta(hours=23, minutes=59, seconds=59), None),
        (4, timedelta(days=2), "2026-12-01T09:00:00"),
    ]:
        started = NOW - age
        conn.execute(
            """INSERT INTO sessions (id, date, day_type, started_at, finished_at)
               VALUES (?, ?, 'full', ?, ?)""",
            (identifier, started.date().isoformat(), started.isoformat(timespec="seconds"), finished_at),
        )
        conn.execute(
            """INSERT INTO session_items (session_id, position, block, exercise_id)
               VALUES (?, 1, 'strength', 1)""",
            (identifier,),
        )
    conn.commit()
    retained_items = [
        dict(row) for row in conn.execute("SELECT * FROM session_items WHERE id IN (1, 3)").fetchall()
    ]
    retained_reviews = [dict(row) for row in conn.execute("SELECT * FROM exercise_review_notes").fetchall()]
    unaffected_sessions = [
        dict(row) for row in conn.execute("SELECT * FROM sessions WHERE id != 1").fetchall()
    ]
    assert close_expired_sessions(conn, NOW) == 1
    assert conn.execute("SELECT finished_at FROM sessions WHERE id = 1").fetchone()[0] == (
        NOW.isoformat(timespec="seconds")
    )
    assert dict(conn.execute("SELECT status, completed_at FROM session_items WHERE id = 2").fetchone()) == {
        "status": "skipped", "completed_at": None,
    }
    assert [dict(row) for row in conn.execute(
        "SELECT * FROM session_items WHERE id IN (1, 3)"
    ).fetchall()] == retained_items
    assert [dict(row) for row in conn.execute(
        "SELECT * FROM exercise_review_notes"
    ).fetchall()] == retained_reviews
    assert [dict(row) for row in conn.execute(
        "SELECT * FROM sessions WHERE id != 1"
    ).fetchall()] == unaffected_sessions
    assert [row["status"] for row in conn.execute(
        "SELECT status FROM session_items WHERE session_id != 1"
    ).fetchall()] == ["pending", "pending", "pending"]
    assert saved_sets(conn) == [(1, 8, 15)]
    before = list(conn.iterdump())
    assert close_expired_sessions(conn, NOW) == 0
    assert list(conn.iterdump()) == before
