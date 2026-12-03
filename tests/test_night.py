"""Night routine tests use synthetic prompts, exercises, and temporary databases."""

import json
import re
from contextlib import closing
from datetime import datetime

import pytest

from app import create_app, night
from db import get_connection


@pytest.fixture
def routine_app(tmp_path):
    prompts = tmp_path / "prompts"
    prompts.write_text("Test reflection A\nTest reflection B\nTest reflection C\n", encoding="utf-8")
    app = create_app({
        "TESTING": True, "DATABASE": tmp_path / "test.db",
        "BACKUP_DIR": tmp_path / "backups", "NIGHT_PROMPTS_FILE": prompts,
    })
    with closing(get_connection(app.config["DATABASE"])) as conn:
        conn.executemany(
            """INSERT INTO exercises (id, type, focus, name, on_floor, seconds, per_side, active)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (1, "stretch", "Back", "Standing back", 0, 30, 0, 1),
                (2, "stretch", "Back", "Floor back", 1, 30, 1, 1),
                (3, "stretch", "Thighs", "Floor thighs", 1, 30, 1, 1),
                (4, "stretch", "Neck", "Standing neck", 0, None, 0, 1),
                (5, "stretch", "Balance", "Balance", 0, 30, 0, 1),
                (6, "strength", "Arms", "Strength", 0, None, 0, 1),
                (7, "stretch", "Inactive", "Inactive stretch", 0, 30, 0, 0),
            ],
        )
        conn.commit()
    return app


def start(client, day="2026-12-03"):
    response = client.post("/night/start", data={"date": day})
    assert response.status_code == 302
    return response.location


def state(app, path):
    with closing(get_connection(app.config["DATABASE"])) as conn:
        return dict(conn.execute(
            "SELECT * FROM night_routines WHERE id = ?", (int(path.rsplit("/", 1)[1]),),
        ).fetchone())


def item_rows(app, path):
    with closing(get_connection(app.config["DATABASE"])) as conn:
        return [dict(row) for row in conn.execute(
            """SELECT ni.*, e.focus, e.on_floor FROM night_stretch_items AS ni
               JOIN exercises AS e ON e.id = ni.exercise_id
               WHERE routine_id = ? ORDER BY position""", (state(app, path)["id"],),
        ).fetchall()]


def test_one_night_per_date_resumes_after_midnight_and_restart(routine_app, monkeypatch):
    client = routine_app.test_client()
    path = start(client)
    assert client.post(path + "/skin", data={"skin_mode": "none"}).status_code == 302
    assert start(client) == path

    class NextDay(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 4, 1)

    monkeypatch.setattr(night, "datetime", NextDay)
    restarted = create_app(dict(routine_app.config))
    response = restarted.test_client().get(path)
    assert response.status_code == 200
    assert b"Night routine: Thursday, December 3, 2026" in response.data
    assert state(restarted, path)["skin_status"] == "done"
    assert f'href="{path}"'.encode() in restarted.test_client().get("/").data
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM night_routines").fetchone()[0] == 1


@pytest.mark.parametrize("day", ["", "20261203", "2026-02-30"])
def test_invalid_night_date_does_not_create_routine(routine_app, day):
    assert routine_app.test_client().post("/night/start", data={"date": day}).status_code == 400
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM night_routines").fetchone()[0] == 0


def test_per_area_symptoms_severity_and_notes_persist_and_no_issues_clears_them(routine_app):
    client = routine_app.test_client()
    path = start(client)
    response = client.post(path + "/skin", data={
        "skin_mode": "issues", "symptoms_0": ["Redness", "Dryness"],
        "severity_0": "mild", "note_0": "  Test observation  ",
        "symptoms_2": ["Other"], "severity_2": "moderate", "note_2": "Another observation",
    })
    assert response.status_code == 302
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        rows = conn.execute("SELECT * FROM night_skin_issues ORDER BY area").fetchall()
        assert len(rows) == 2
        assert rows[0]["area"] == "Forehead"
        assert json.loads(rows[0]["symptoms"]) == ["Dryness", "Redness"]
        assert (rows[0]["severity"], rows[0]["note"]) == ("mild", "Test observation")
    response = client.get(path)
    assert b"Test observation" in response.data and b"Another observation" in response.data
    assert state(routine_app, path)["skin_status"] == "done"
    assert client.post(path + "/skin", data={"skin_mode": "none"}).status_code == 302
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM night_skin_issues").fetchone()[0] == 0


@pytest.mark.parametrize("payload", [
    {"skin_mode": "invalid"}, {"skin_mode": "issues"},
    {"skin_mode": "issues", "symptoms_0": ["Dryness"]},
    {"skin_mode": "issues", "symptoms_0": ["Redness"], "severity_0": "invalid"},
    {"skin_mode": "issues", "symptoms_0": ["Unknown"], "severity_0": "mild"},
    {"skin_mode": "issues", "symptoms_0": ["Other"], "severity_0": "mild", "note_0": "x" * 5001},
])
def test_invalid_skin_save_preserves_previous_observations(routine_app, payload):
    client = routine_app.test_client()
    path = start(client)
    assert client.post(path + "/skin", data={
        "skin_mode": "issues", "symptoms_0": ["Redness"], "severity_0": "mild",
    }).status_code == 302
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        before = list(conn.iterdump())
        assert client.post(path + "/skin", data=payload).status_code == 400
        assert list(conn.iterdump()) == before


def test_retinol_updates_only_linked_usage_and_not_used_preserves_legacy_records(routine_app):
    client = routine_app.test_client()
    assert client.post("/retinol", data={"date": "2026-12-03", "locations": ["body"]}).status_code == 302
    path = start(client)
    payload = {"usage": "used", "locations": ["face", "neck"]}
    assert client.post(path + "/retinol", data=payload).status_code == 302
    identifier = state(routine_app, path)["retinol_log_id"]
    assert identifier
    assert client.post(path + "/retinol", data=payload).status_code == 302
    assert state(routine_app, path)["retinol_log_id"] == identifier
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM retinol_logs").fetchone()[0] == 2
    assert client.post(path + "/retinol", data={"usage": "not_used"}).status_code == 302
    assert state(routine_app, path)["retinol_status"] == "done"
    assert state(routine_app, path)["retinol_log_id"] is None
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        rows = conn.execute("SELECT face, neck, body FROM retinol_logs").fetchall()
        assert [tuple(row) for row in rows] == [(0, 0, 1)]


@pytest.mark.parametrize("payload", [{"usage": "used"}, {"usage": "used", "locations": ["unknown"]}, {}])
def test_invalid_retinol_usage_is_not_saved(routine_app, payload):
    client = routine_app.test_client()
    path = start(client)
    assert client.post(path + "/retinol", data=payload).status_code == 400
    assert state(routine_app, path)["retinol_status"] == "pending"
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM retinol_logs").fetchone()[0] == 0


def test_stretches_cover_each_active_non_balance_area_rotate_and_keep_floor_last(routine_app):
    client = routine_app.test_client()
    first = start(client)
    response = client.post(first + "/stretch")
    assert response.status_code == 302
    rows = item_rows(routine_app, first)
    assert {row["focus"] for row in rows} == {"Back", "Thighs", "Neck"}
    assert len(rows) == 3
    assert [row["on_floor"] for row in rows] == sorted(row["on_floor"] for row in rows)
    assert client.post(first + "/stretch").status_code == 302
    assert item_rows(routine_app, first) == rows
    for row in rows:
        assert client.post(f"/api/night-items/{row['id']}", json={"status": "done"}).status_code == 200
    second = start(client, "2026-12-04")
    assert client.post(second + "/stretch").status_code == 302
    first_back = next(row["exercise_id"] for row in rows if row["focus"] == "Back")
    second_back = next(row["exercise_id"] for row in item_rows(routine_app, second) if row["focus"] == "Back")
    assert first_back != second_back
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM session_items").fetchone()[0] == 0
    history = client.get("/history").data
    assert b"Night routine" in history
    assert b"3/3 completed" in history
    assert b"No completed exercises in the last 30 days." in history
    assert b'<strong>0</strong><span>Active days</span>' in history


def test_night_player_reuses_timers_and_saves_without_daytime_session_ids(routine_app):
    client = routine_app.test_client()
    path = start(client)
    response = client.post(path + "/stretch", follow_redirects=True)
    assert response.status_code == 200
    assert b"Stretching soundtrack" in response.data
    encoded = re.search(
        rb'<script id="workout-data" type="application/json">(.*?)</script>',
        response.data, re.DOTALL,
    )[1]
    data = json.loads(encoded)
    assert len(data["items"]) == 3
    assert all(item["save_url"].startswith("/api/night-items/") for item in data["items"])
    assert all(item["type"] == "stretch" for item in data["items"])
    assert b"Continue night routine" in response.data
    assert b"night-music.js" in response.data


def test_partial_stretches_can_be_skipped_resumed_and_counted(routine_app):
    client = routine_app.test_client()
    path = start(client)
    client.post(path + "/stretch")
    rows = item_rows(routine_app, path)
    assert client.post(f"/api/night-items/{rows[0]['id']}", json={"status": "done"}).status_code == 200
    assert client.post(path + "/stretch", data={"action": "skip"}).status_code == 302
    rows = item_rows(routine_app, path)
    assert [row["status"] for row in rows] == ["done", "skipped", "skipped"]
    assert b"Partial" in client.get("/history").data
    assert client.post(path + "/stretch").status_code == 302
    assert [row["status"] for row in item_rows(routine_app, path)] == ["done", "pending", "pending"]
    # Explicitly skipping the whole step before any completion allows resuming its saved plan.
    second = start(client, "2026-12-04")
    client.post(second + "/stretch")
    client.post(second + "/stretch", data={"action": "skip"})
    assert state(routine_app, second)["stretch_status"] == "skipped"
    assert client.post(second + "/stretch").status_code == 302
    assert all(row["status"] == "pending" for row in item_rows(routine_app, second))


def test_completed_prompt_not_display_alone_consumes_it_and_cycles_require_confirmation(routine_app):
    client = routine_app.test_client()
    consumed = []
    for index in range(3):
        path = start(client, f"2026-12-{index + 1:02}")
        assert client.post(path + "/journal", data={"action": "show"}).status_code == 302
        prompt = state(routine_app, path)["prompt_id"]
        assert prompt not in consumed
        assert client.get(path).status_code == 200
        assert state(routine_app, path)["prompt_id"] == prompt
        with closing(get_connection(routine_app.config["DATABASE"])) as conn:
            assert conn.execute("SELECT COUNT(*) FROM night_prompt_uses").fetchone()[0] == index
        assert client.post(path + "/journal", data={"action": "complete", "response": "Must not store"}).status_code == 302
        consumed.append(prompt)
    fourth = start(client, "2026-12-04")
    response = client.get(fourth)
    assert b"All prompts in this cycle have been completed." in response.data
    assert client.post(fourth + "/journal", data={"action": "show"}).status_code == 400
    assert state(routine_app, fourth)["prompt_id"] is None
    assert client.post(fourth + "/journal", data={"action": "reset"}).status_code == 302
    assert state(routine_app, fourth)["prompt_cycle"] == 2
    assert state(routine_app, fourth)["prompt_id"] in consumed
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert "Must not store" not in "\n".join(conn.iterdump())


def test_another_prompt_changes_unconsumed_choice_and_prevents_double_consumption(routine_app):
    client = routine_app.test_client()
    first = start(client)
    client.post(first + "/journal", data={"action": "show"})
    initial = state(routine_app, first)["prompt_id"]
    assert client.post(first + "/journal", data={"action": "replace"}).status_code == 302
    selected = state(routine_app, first)["prompt_id"]
    assert selected != initial
    second = start(client, "2026-12-04")
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        conn.execute(
            "UPDATE night_routines SET prompt_id = ?, prompt_cycle = 1 WHERE id = ?",
            (selected, state(routine_app, second)["id"]),
        )
        conn.commit()
    assert client.post(first + "/journal", data={"action": "complete"}).status_code == 302
    assert client.post(second + "/journal", data={"action": "complete"}).status_code == 400
    assert state(routine_app, second)["journal_status"] == "pending"
    assert client.post(second + "/journal", data={"action": "show"}).status_code == 302
    assert state(routine_app, second)["prompt_id"] != selected
    assert client.post(first + "/journal", data={"action": "skip"}).status_code == 400


def test_prompt_replacement_is_once_per_night_across_restart_skip_and_repeated_posts(routine_app):
    client = routine_app.test_client()
    path = start(client)
    assert client.post(path + "/journal", data={"action": "replace"}).status_code == 400
    assert client.post(path + "/journal", data={"action": "show"}).status_code == 302
    original = state(routine_app, path)["prompt_id"]
    assert b"Choose another prompt (once tonight)" in client.get(path).data
    assert client.post(path + "/journal", data={"action": "replace"}).status_code == 302
    replacement = state(routine_app, path)["prompt_id"]
    assert replacement != original
    restarted = create_app(dict(routine_app.config))
    client = restarted.test_client()
    response = client.get(path)
    assert b"Choose another prompt (once tonight)" not in response.data
    assert b"Your one replacement prompt has been used" in response.data
    assert client.post(path + "/journal", data={"action": "replace"}).status_code == 400
    assert client.post(path + "/journal", data={"action": "show"}).status_code == 302
    assert state(routine_app, path)["prompt_id"] == replacement
    assert client.post(path + "/journal", data={"action": "skip"}).status_code == 302
    assert client.post(path + "/journal", data={"action": "show"}).status_code == 302
    assert state(routine_app, path)["prompt_id"] == replacement
    assert client.post(path + "/journal", data={"action": "replace"}).status_code == 400
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM night_prompt_uses").fetchone()[0] == 0
        assert conn.execute("SELECT prompt_id FROM night_prompt_replacements").fetchone()[0] == original
    tomorrow = start(client, "2026-12-04")
    client.post(tomorrow + "/journal", data={"action": "show"})
    assert client.post(tomorrow + "/journal", data={"action": "replace"}).status_code == 302


def test_only_remaining_prompt_cannot_be_replaced_and_does_not_spend_replacement(routine_app):
    routine_app.config["NIGHT_PROMPTS_FILE"].write_text("Only prompt\n")
    client = routine_app.test_client()
    path = start(client)
    client.post(path + "/journal", data={"action": "show"})
    original = state(routine_app, path)["prompt_id"]
    response = client.post(path + "/journal", data={"action": "replace"})
    assert response.status_code == 400
    assert b"No other unused prompt is available" in response.data
    assert state(routine_app, path)["prompt_id"] == original
    assert b"Choose another prompt (once tonight)" not in client.get(path).data
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM night_prompt_replacements").fetchone()[0] == 0


def test_recovering_unavailable_prompt_after_replacement_never_returns_declined_prompt(routine_app):
    client = routine_app.test_client()
    path = start(client)
    client.post(path + "/journal", data={"action": "show"})
    declined = state(routine_app, path)["prompt_id"]
    client.post(path + "/journal", data={"action": "replace"})
    replacement = state(routine_app, path)["prompt_id"]
    other = start(client, "2026-12-04")
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        conn.execute(
            "INSERT INTO night_prompt_uses (cycle, prompt_id, routine_id) VALUES (1, ?, ?)",
            (replacement, state(routine_app, other)["id"]),
        )
        conn.commit()
    assert client.post(path + "/journal", data={"action": "show"}).status_code == 302
    assert state(routine_app, path)["prompt_id"] not in (declined, replacement)
    assert client.post(path + "/journal", data={"action": "replace"}).status_code == 400
    assert client.post(path + "/journal", data={"action": "complete"}).status_code == 302


@pytest.mark.parametrize("day,expected", [
    ("2026-12-03", "Thursday, December 3, 2026"),
    ("2027-01-01", "Friday, January 1, 2027"),
    ("2024-02-29", "Thursday, February 29, 2024"),
])
def test_night_dates_have_weekday_full_month_and_unpadded_day(routine_app, day, expected):
    client = routine_app.test_client()
    path = start(client, day)
    assert f"Night routine: {expected}".encode() in client.get(path).data
    assert f"Resume {expected}".encode() in client.get("/").data
    assert f"{expected} · Night routine".encode() in client.get("/history").data
    assert state(routine_app, path)["date"] == day


def test_skippable_steps_finish_and_editing_reopens_progress(routine_app):
    client = routine_app.test_client()
    path = start(client)
    for step in ("skin", "retinol", "stretch", "journal"):
        assert client.post(path + "/" + step, data={"action": "skip"}).status_code == 302
    assert state(routine_app, path)["finished_at"]
    assert client.post(path + "/journal", data={"action": "show"}).status_code == 302
    assert state(routine_app, path)["finished_at"] is None
    assert state(routine_app, path)["journal_status"] == "pending"


def test_missing_or_empty_prompt_file_reports_failure_without_losing_progress(routine_app, caplog):
    client = routine_app.test_client()
    path = start(client)
    routine_app.config["NIGHT_PROMPTS_FILE"].unlink()
    assert client.post(path + "/journal", data={"action": "show"}).status_code == 500
    assert "Night routine save failed" in caplog.text
    routine_app.config["NIGHT_PROMPTS_FILE"].write_text("\n")
    assert client.post(path + "/journal", data={"action": "show"}).status_code == 400
    assert state(routine_app, path)["prompt_id"] is None


def test_no_stretch_pool_reports_error_and_leaves_existing_workouts_unchanged(routine_app):
    client = routine_app.test_client()
    path = start(client)
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        conn.execute("UPDATE exercises SET active = 0")
        conn.commit()
    response = client.post(path + "/stretch")
    assert response.status_code == 400
    assert b"No active non-Balance stretches" in response.data
    assert item_rows(routine_app, path) == []


def test_night_rotation_ignores_daytime_completions_and_home_cleanup_does_not_expire_nights(routine_app, monkeypatch):
    client = routine_app.test_client()
    path = start(client, "2026-01-01")
    monkeypatch.setattr(night.random, "shuffle", lambda rows: rows.sort(key=lambda row: row["id"]))
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        conn.execute(
            """INSERT INTO sessions (id, date, day_type, started_at, finished_at)
               VALUES (1, '2026-01-01', 'flex', '2026-01-01T10:00:00', '2026-01-01T10:30:00')"""
        )
        conn.execute(
            """INSERT INTO session_items (session_id, exercise_id, position, block, status, completed_at)
               VALUES (1, 1, 1, 'stretch', 'done', '2026-01-01T10:30:00')"""
        )
        conn.execute(
            "UPDATE night_routines SET started_at = '2026-01-01T20:00:00' WHERE id = ?",
            (state(routine_app, path)["id"],),
        )
        conn.commit()
        daytime = dict(conn.execute("SELECT * FROM session_items").fetchone())
    assert client.post(path + "/stretch").status_code == 302
    assert next(row for row in item_rows(routine_app, path) if row["focus"] == "Back")["exercise_id"] == 1
    assert client.get("/").status_code == 200
    assert state(routine_app, path)["finished_at"] is None
    assert all(row["status"] == "pending" for row in item_rows(routine_app, path))
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        assert dict(conn.execute("SELECT * FROM session_items").fetchone()) == daytime


def test_invalid_prompt_cycle_reset_and_usage_write_failure_preserve_routine(routine_app, caplog):
    client = routine_app.test_client()
    path = start(client)
    assert client.post(path + "/journal", data={"action": "show"}).status_code == 302
    assert client.post(path + "/journal", data={"action": "reset"}).status_code == 400
    assert state(routine_app, path)["prompt_cycle"] == 1
    with closing(get_connection(routine_app.config["DATABASE"])) as conn:
        conn.execute(
            """CREATE TRIGGER reject_night_retinol BEFORE INSERT ON retinol_logs
               BEGIN SELECT RAISE(ABORT, 'Test storage failure'); END"""
        )
        conn.commit()
        before = list(conn.iterdump())
        response = client.post(path + "/retinol", data={"usage": "used", "locations": ["face"]})
        assert response.status_code == 500
        assert "Night routine save failed" in caplog.text
        assert list(conn.iterdump()) == before


def test_history_calendar_shows_night_summary_without_exposing_skin_notes_or_prompt(routine_app):
    client = routine_app.test_client()
    path = start(client)
    client.post(path + "/skin", data={
        "skin_mode": "issues", "symptoms_0": ["Redness"], "severity_0": "mild",
        "note_0": "Private test observation",
    })
    client.post(path + "/journal", data={"action": "show"})
    response = client.get("/history?month=2026-12&day=2026-12-03")
    assert response.status_code == 200
    assert b"badge-skin-issues" in response.data
    assert b"1 area(s) with issues logged" in response.data
    assert b"Private test observation" not in response.data
    assert b"Test reflection" not in response.data
    assert f'href="{path}"'.encode() in response.data
    assert b"Night routine" not in client.get("/history?day=2026-12-02").data.split(b'id="history-details"', 1)[1]
