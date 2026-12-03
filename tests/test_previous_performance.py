"""Previous strength performance uses temporary workout history."""

import json
import re
from contextlib import closing
from datetime import date

import pytest

from app import create_app
from app import tracking
from db import get_connection


@pytest.fixture
def player(tmp_path, monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 2)

    monkeypatch.setattr(tracking, "date", Today)
    config = {
        "TESTING": True,
        "DATABASE": tmp_path / "workout.db",
        "BACKUP_DIR": tmp_path / "backups",
    }
    app = create_app(config)
    with closing(get_connection(config["DATABASE"])) as conn:
        conn.executemany(
            "INSERT INTO exercises (id, type, focus, name) VALUES (?, ?, 'Back', ?)",
            [(1, "strength", "Chest press"), (2, "strength", "New exercise"),
             (3, "stretch", "Stretch")],
        )
        conn.execute(
            """INSERT INTO sessions (id, date, day_type, started_at)
               VALUES (100, '2026-12-02', 'full', '2026-12-02T10:00:00')"""
        )
        conn.executemany(
            """INSERT INTO session_items
                   (id, session_id, position, block, exercise_id)
               VALUES (?, 100, ?, ?, ?)""",
            [(100, 1, "strength", 1), (101, 2, "strength", 2), (102, 3, "warmup", 3)],
        )
        conn.commit()
    return app, config


def add_occurrence(config, identifier, started_at, sets, *, status="done",
                   completed_at=None, finished_at=None, exercise_id=1):
    with closing(get_connection(config["DATABASE"])) as conn:
        conn.execute(
            """INSERT INTO sessions (id, date, day_type, started_at, finished_at)
               VALUES (?, ?, 'full', ?, ?)""",
            (identifier, started_at[:10], started_at, finished_at),
        )
        conn.execute(
            """INSERT INTO session_items
                   (id, session_id, position, block, exercise_id, status, completed_at)
               VALUES (?, ?, 1, 'strength', ?, ?, ?)""",
            (identifier, identifier, exercise_id, status, completed_at),
        )
        conn.executemany(
            """INSERT INTO strength_sets (session_item_id, set_number, reps, weight)
               VALUES (?, ?, ?, ?)""",
            [(identifier, number, reps, weight) for number, reps, weight in sets],
        )
        conn.commit()


def workout_items(player):
    app, _ = player
    response = app.test_client().get("/session/100")
    assert response.status_code == 200
    encoded = re.search(
        rb'<script id="workout-data" type="application/json">(.*?)</script>',
        response.data, re.DOTALL,
    )[1]
    return json.loads(encoded)["items"]


def test_previous_sets_are_ordered_preserve_missing_and_zero_and_leave_current_inputs(player):
    _, config = player
    add_occurrence(config, 1, "2026-12-01T10:00:00",
                   [(3, None, 20.5), (1, 12, 0), (2, 8, None), (4, None, None)],
                   completed_at="2026-12-01T10:30:00")
    with closing(get_connection(config["DATABASE"])) as conn:
        conn.execute(
            """INSERT INTO strength_sets (session_item_id, set_number, reps, weight)
               VALUES (100, 1, 5, 30)"""
        )
        conn.commit()
    items = workout_items(player)
    assert items[0]["previous_performance"] == {
        "date": "2026-12-01", "display_date": "December 1, 2026", "days_ago": 1,
        "sets": [
            {"set_number": 1, "reps": 12, "weight": 0},
            {"set_number": 2, "reps": 8, "weight": None},
            {"set_number": 3, "reps": None, "weight": 20.5},
        ],
    }
    assert items[0]["sets"] == [{"set_number": 1, "reps": 5, "weight": 30}]
    assert items[1]["previous_performance"] is None
    assert items[2]["previous_performance"] is None


@pytest.mark.parametrize("status,sets", [
    ("skipped", [(1, 10, 50)]), ("pending", [(1, 10, 50)]),
    ("done", []), ("done", [(1, None, None)]),
])
def test_newer_unqualified_occurrences_do_not_hide_older_logged_performance(player, status, sets):
    _, config = player
    add_occurrence(config, 1, "2026-11-29T10:00:00", [(1, 8, 15)])
    add_occurrence(config, 2, "2026-12-01T10:00:00", sets, status=status)
    assert workout_items(player)[0]["previous_performance"]["date"] == "2026-11-29"


def test_latest_completion_wins_even_when_workout_started_earlier(player):
    _, config = player
    add_occurrence(config, 1, "2026-11-29T10:00:00", [(1, 8, 15)],
                   completed_at="2026-12-01T12:00:00")
    add_occurrence(config, 2, "2026-12-01T10:00:00", [(1, 9, 20)],
                   completed_at="2026-12-01T11:00:00")
    assert workout_items(player)[0]["previous_performance"]["date"] == "2026-11-29"


def test_current_future_and_later_completions_are_excluded(player):
    _, config = player
    add_occurrence(config, 1, "2026-12-01T10:00:00", [(1, 8, 15)])
    add_occurrence(config, 2, "2026-12-03T10:00:00", [(1, 9, 99)])
    add_occurrence(config, 3, "2026-12-01T11:00:00", [(1, 9, 99)],
                   completed_at="2026-12-02T10:00:00")
    with closing(get_connection(config["DATABASE"])) as conn:
        conn.execute(
            """INSERT INTO session_items
                   (id, session_id, position, block, exercise_id, status, completed_at)
               VALUES (103, 100, 4, 'strength', 1, 'done', '2026-12-01T09:00:00')"""
        )
        conn.execute(
            """INSERT INTO strength_sets (session_item_id, set_number, reps, weight)
               VALUES (103, 1, 20, 99)"""
        )
        conn.commit()
    assert workout_items(player)[0]["previous_performance"]["date"] == "2026-12-01"


def test_history_follows_exercise_id_not_name_and_does_not_cross_exercises(player):
    _, config = player
    add_occurrence(config, 1, "2026-12-01T10:00:00", [(1, 8, 15)])
    add_occurrence(config, 2, "2026-12-01T11:00:00", [(1, 20, 99)], exercise_id=3)
    with closing(get_connection(config["DATABASE"])) as conn:
        conn.execute("UPDATE exercises SET name = 'Renamed press' WHERE id = 1")
        conn.commit()
    items = workout_items(player)
    assert items[0]["name"] == "Renamed press"
    assert items[0]["previous_performance"]["date"] == "2026-12-01"
    assert items[2]["previous_performance"] is None


@pytest.mark.parametrize("recorded,today,display,days", [
    ("2026-12-02", "2026-12-02", "December 2, 2026", 0),
    ("2026-11-30", "2026-12-02", "November 30, 2026", 2),
    ("2025-12-31", "2026-01-01", "December 31, 2025", 1),
    ("2024-02-29", "2024-03-01", "February 29, 2024", 1),
])
def test_previous_date_format_and_elapsed_calendar_days(player, monkeypatch, recorded, today, display, days):
    class Today(date):
        @classmethod
        def today(cls):
            return cls.fromisoformat(today)

    monkeypatch.setattr(tracking, "date", Today)
    _, config = player
    add_occurrence(config, 1, f"{recorded}T09:00:00", [(1, 8, 15)])
    previous = workout_items(player)[0]["previous_performance"]
    assert previous["display_date"] == display
    assert previous["days_ago"] == days
