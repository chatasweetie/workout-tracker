"""Night routines stay separate from daytime workout sessions and metrics."""

import hashlib
import json
import random
import sqlite3
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from flask import abort, redirect, render_template, request, url_for

from config import BALANCE_AREA


AREAS = (
    "Forehead", "Nose", "Left cheek", "Right cheek", "Left mouth", "Right mouth",
    "Chin", "Left side of face", "Right side of face", "Upper neck",
    "Left side of neck", "Right side of neck", "Body",
)
SYMPTOMS = ("Redness", "Dryness", "Peeling", "Itching", "Burning/stinging", "Other")
SEVERITIES = ("mild", "moderate", "severe")
SOUNDTRACKS = (
    ("Gentle piano", "https://www.youtube.com/playlist?list=PLQkQfzsIUwRZXxCYnB5Ug796Q5OjQZAXz"),
    ("Piano and nature sounds", "https://www.youtube.com/playlist?list=UUjzHeG1KWoonmf9d5KBvSiw"),
    ("Ambient relaxation", "https://www.youtube.com/playlist?list=PLQkQfzsIUwRb68fiohJ7nKAntc9aNLIye"),
)
PROMPTS_PATH = Path(__file__).resolve().parent.parent / "data" / "prompts"


def timestamp():
    return datetime.now().isoformat(timespec="seconds")


def finish_if_ready(conn, routine_id):
    conn.execute(
        """UPDATE night_routines SET finished_at = CASE
             WHEN skin_status != 'pending' AND retinol_status != 'pending'
              AND stretch_status != 'pending' AND journal_status != 'pending'
             THEN COALESCE(finished_at, ?) ELSE NULL END WHERE id = ?""",
        (timestamp(), routine_id),
    )


def sync_prompts(conn, path):
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    texts = list(dict.fromkeys(line.strip() for line in lines if line.strip()))
    if not texts:
        raise ValueError("The journal prompt file is empty. Add one prompt per line.")
    conn.execute("UPDATE night_prompts SET active = 0")
    conn.executemany(
        """INSERT INTO night_prompts (id, text) VALUES (?, ?)
           ON CONFLICT(id) DO UPDATE SET active = 1""",
        [(hashlib.sha256(text.encode()).hexdigest(), text) for text in texts],
    )


def available_prompts(conn, cycle):
    return conn.execute(
        """SELECT id, text FROM night_prompts WHERE active = 1 AND NOT EXISTS (
             SELECT 1 FROM night_prompt_uses AS u
             WHERE u.prompt_id = night_prompts.id AND u.cycle = ?
           )""",
        (cycle,),
    ).fetchall()

def journal_choices(conn, routine, available, cycle):
    replacement = conn.execute(
        "SELECT prompt_id FROM night_prompt_replacements WHERE routine_id = ?",
        (routine["id"],),
    ).fetchone()
    valid = routine["prompt_cycle"] == cycle and any(
        row["id"] == routine["prompt_id"] for row in available
    )
    alternatives = [
        row for row in available
        if (not valid or row["id"] != routine["prompt_id"])
        and (replacement is None or row["id"] != replacement["prompt_id"])
    ]
    return valid, alternatives, replacement is not None


def generate_stretches(conn, routine_id):
    candidates = conn.execute(
        """SELECT e.*, COUNT(CASE WHEN ni.status = 'done' THEN 1 END) AS done_count,
                  MAX(CASE WHEN ni.status = 'done' THEN ni.completed_at END) AS last_done
           FROM exercises AS e
           LEFT JOIN night_stretch_items AS ni ON ni.exercise_id = e.id
           WHERE e.active = 1 AND e.pt_only = 0 AND e.type = 'stretch' AND e.focus != ?
           GROUP BY e.id""",
        (BALANCE_AREA,),
    ).fetchall()
    by_area = defaultdict(list)
    for row in candidates:
        by_area[row["focus"]].append(row)
    if not by_area:
        raise ValueError("No active non-Balance stretches are available. Import exercises first.")
    chosen = []
    for rows in by_area.values():
        random.shuffle(rows)
        chosen.append(min(rows, key=lambda row: (row["done_count"], row["last_done"] or "")))
    chosen.sort(key=lambda row: (bool(row["on_floor"]), row["focus"]))
    conn.executemany(
        """INSERT INTO night_stretch_items (routine_id, exercise_id, position)
           VALUES (?, ?, ?)""",
        [(routine_id, row["id"], position) for position, row in enumerate(chosen, 1)],
    )


def register_night_routes(app, get_db):
    def load(routine_id):
        routine = get_db().execute("SELECT * FROM night_routines WHERE id = ?", (routine_id,)).fetchone()
        if routine is None:
            abort(404, description="Night routine not found.")
        return routine

    @app.post("/night/start")
    def start_night():
        text = request.form.get("date", date.today().isoformat())
        try:
            if date.fromisoformat(text).isoformat() != text:
                raise ValueError
        except ValueError:
            abort(400, description="Choose a night routine date in YYYY-MM-DD format.")
        conn = get_db()
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO night_routines (date, started_at) VALUES (?, ?)",
                (text, timestamp()),
            )
        routine = conn.execute("SELECT id FROM night_routines WHERE date = ?", (text,)).fetchone()
        return redirect(url_for("night_routine", routine_id=routine["id"]))

    @app.get("/night/<int:routine_id>")
    def night_routine(routine_id):
        conn = get_db()
        routine = load(routine_id)
        issues = {
            row["area"]: {**dict(row), "symptoms": json.loads(row["symptoms"])}
            for row in conn.execute(
                "SELECT * FROM night_skin_issues WHERE routine_id = ?", (routine_id,),
            ).fetchall()
        }
        usage = conn.execute(
            "SELECT * FROM retinol_logs WHERE id = ?", (routine["retinol_log_id"],),
        ).fetchone()
        stretches = conn.execute(
            """SELECT ni.*, e.name, e.focus, e.seconds, e.per_side FROM night_stretch_items AS ni
               JOIN exercises AS e ON e.id = ni.exercise_id
               WHERE ni.routine_id = ? ORDER BY ni.position""",
            (routine_id,),
        ).fetchall()
        prompt = conn.execute(
            "SELECT text FROM night_prompts WHERE id = ?", (routine["prompt_id"],),
        ).fetchone()
        cycle = conn.execute("SELECT cycle FROM night_prompt_state WHERE id = 1").fetchone()[0]
        active_prompts = conn.execute("SELECT COUNT(*) FROM night_prompts WHERE active = 1").fetchone()[0]
        available = available_prompts(conn, cycle)
        exhausted = active_prompts > 0 and not available
        prompt_valid, alternatives, replacement_used = journal_choices(conn, routine, available, cycle)
        return render_template(
            "night.html", routine=routine, issues=issues, usage=usage, stretches=stretches,
            areas=AREAS, symptoms=SYMPTOMS, severities=SEVERITIES, prompt=prompt,
            exhausted=exhausted,
            prompt_valid=prompt_valid, replacement_used=replacement_used,
            can_replace=prompt_valid and not replacement_used and bool(alternatives),
            done_count=sum(row["status"] == "done" for row in stretches),
            timed_seconds=sum(
                (row["seconds"] or 0) * (2 if row["per_side"] else 1) for row in stretches
            ),
            untimed_count=sum(not row["seconds"] or row["seconds"] <= 0 for row in stretches),
        )

    @app.post("/night/<int:routine_id>/<step>")
    def save_night_step(routine_id, step):
        if step not in ("skin", "retinol", "stretch", "journal"):
            abort(404)
        conn = get_db()
        load(routine_id)
        action = request.form.get("action", "save")
        allowed = {"show", "replace", "complete", "reset", "skip"} if step == "journal" else {"save", "skip"}
        if action not in allowed:
            abort(400, description="Choose a valid night routine action.")
        try:
            # Serialize prompt consumption and date-based retinol updates.
            conn.execute("BEGIN IMMEDIATE")
            routine = load(routine_id)
            if action == "skip":
                if step == "journal" and routine["journal_status"] == "done":
                    raise ValueError("This prompt has already been completed and cannot be un-used.")
                conn.execute(f"UPDATE night_routines SET {step}_status = 'skipped' WHERE id = ?", (routine_id,))
                if step == "stretch":
                    conn.execute(
                        """UPDATE night_stretch_items SET status = 'skipped'
                           WHERE routine_id = ? AND status = 'pending'""", (routine_id,),
                    )
                    completed = conn.execute(
                        "SELECT 1 FROM night_stretch_items WHERE routine_id = ? AND status = 'done'",
                        (routine_id,),
                    ).fetchone()
                    if completed:
                        conn.execute("UPDATE night_routines SET stretch_status = 'done' WHERE id = ?", (routine_id,))
            elif step == "skin":
                mode = request.form.get("skin_mode")
                if mode not in ("none", "issues"):
                    raise ValueError("Choose No issues or Record issues.")
                rows = []
                if mode == "issues":
                    for index, area in enumerate(AREAS):
                        selected = request.form.getlist(f"symptoms_{index}")
                        if not selected:
                            continue
                        severity = request.form.get(f"severity_{index}")
                        note = request.form.get(f"note_{index}", "").strip()
                        if any(value not in SYMPTOMS for value in selected) or severity not in SEVERITIES:
                            raise ValueError(f"Choose valid symptoms and severity for {area}.")
                        if len(note) > 5000:
                            raise ValueError("Notes must be 5,000 characters or fewer.")
                        rows.append((routine_id, area, json.dumps(sorted(set(selected))), severity, note))
                    if not rows:
                        raise ValueError("Select symptoms and severity for at least one area.")
                conn.execute("DELETE FROM night_skin_issues WHERE routine_id = ?", (routine_id,))
                conn.executemany(
                    """INSERT INTO night_skin_issues (routine_id, area, symptoms, severity, note)
                       VALUES (?, ?, ?, ?, ?)""", rows,
                )
                conn.execute("UPDATE night_routines SET skin_status = 'done' WHERE id = ?", (routine_id,))
            elif step == "retinol":
                mode = request.form.get("usage")
                if mode not in ("used", "not_used"):
                    raise ValueError("Choose Used or Not used tonight.")
                locations = request.form.getlist("locations")
                if mode == "used" and (not locations or any(value not in ("face", "neck", "body") for value in locations)):
                    raise ValueError("Choose at least one valid application location.")
                log_id = routine["retinol_log_id"]
                if mode == "used":
                    flags = tuple(int(key in locations) for key in ("face", "neck", "body"))
                    if log_id:
                        conn.execute("UPDATE retinol_logs SET face = ?, neck = ?, body = ? WHERE id = ?", (*flags, log_id))
                    else:
                        log_id = conn.execute(
                            """INSERT INTO retinol_logs (date, face, neck, body, created_at)
                               VALUES (?, ?, ?, ?, ?)""", (routine["date"], *flags, timestamp()),
                        ).lastrowid
                else:
                    conn.execute("UPDATE night_routines SET retinol_log_id = NULL WHERE id = ?", (routine_id,))
                    if log_id:
                        conn.execute("DELETE FROM retinol_logs WHERE id = ?", (log_id,))
                    log_id = None
                conn.execute(
                    "UPDATE night_routines SET retinol_status = 'done', retinol_log_id = ? WHERE id = ?",
                    (log_id, routine_id),
                )
            elif step == "stretch":
                if not conn.execute("SELECT 1 FROM night_stretch_items WHERE routine_id = ?", (routine_id,)).fetchone():
                    generate_stretches(conn, routine_id)
                conn.execute(
                    """UPDATE night_stretch_items SET status = 'pending'
                       WHERE routine_id = ? AND status = 'skipped'""", (routine_id,),
                )
                pending = conn.execute(
                    "SELECT 1 FROM night_stretch_items WHERE routine_id = ? AND status = 'pending'",
                    (routine_id,),
                ).fetchone()
                conn.execute(
                    "UPDATE night_routines SET stretch_status = ? WHERE id = ?",
                    ("pending" if pending else "done", routine_id),
                )
            elif step == "journal":
                if routine["journal_status"] == "done":
                    raise ValueError("Journaling is already complete for this night.")
                sync_prompts(conn, app.config.get("NIGHT_PROMPTS_FILE", PROMPTS_PATH))
                cycle = conn.execute("SELECT cycle FROM night_prompt_state WHERE id = 1").fetchone()[0]
                available = available_prompts(conn, cycle)
                if action == "reset":
                    if available:
                        raise ValueError("There are still unused prompts in this cycle.")
                    cycle += 1
                    conn.execute("UPDATE night_prompt_state SET cycle = ? WHERE id = 1", (cycle,))
                    available = available_prompts(conn, cycle)
                prompt_valid, alternatives, replacement_used = journal_choices(conn, routine, available, cycle)
                if action == "complete":
                    if not prompt_valid:
                        raise ValueError("This prompt is no longer available. Request an available prompt.")
                    conn.execute(
                        "INSERT INTO night_prompt_uses (cycle, prompt_id, routine_id) VALUES (?, ?, ?)",
                        (cycle, routine["prompt_id"], routine_id),
                    )
                    conn.execute("UPDATE night_routines SET journal_status = 'done' WHERE id = ?", (routine_id,))
                else:
                    if not available:
                        raise ValueError("All prompts are complete. Confirm starting a new cycle below.")
                    if action == "replace":
                        if replacement_used:
                            raise ValueError("You have already used your one replacement prompt for this night.")
                        if not prompt_valid:
                            raise ValueError("Request an available prompt before choosing a replacement.")
                        if not alternatives:
                            raise ValueError("No other unused prompt is available right now.")
                        conn.execute(
                            "INSERT INTO night_prompt_replacements (routine_id, prompt_id) VALUES (?, ?)",
                            (routine_id, routine["prompt_id"]),
                        )
                    if prompt_valid and action == "show":
                        prompt_id = routine["prompt_id"]
                    else:
                        if not alternatives:
                            raise ValueError("No alternative unused prompt is available for this night. You can skip journaling.")
                        prompt_id = random.choice(alternatives)["id"]
                    conn.execute(
                        """UPDATE night_routines SET prompt_id = ?, prompt_cycle = ?,
                           journal_status = 'pending' WHERE id = ?""",
                        (prompt_id, cycle, routine_id),
                    )
            finish_if_ready(conn, routine_id)
            conn.commit()
        except ValueError as error:
            conn.rollback()
            abort(400, description=str(error) + " Go back to your routine to correct the entry.")
        except (OSError, sqlite3.Error):
            conn.rollback()
            app.logger.exception("Night routine save failed")
            abort(500, description="Could not save your night routine. Return to the routine and retry; check the server log for details.")
        if step == "stretch" and action != "skip":
            return redirect(url_for("night_stretches", routine_id=routine_id))
        next_step = {"skin": "retinol", "retinol": "stretch", "stretch": "journal", "journal": "journal"}[step]
        return redirect(url_for("night_routine", routine_id=routine_id, _anchor=next_step))

    @app.get("/night/<int:routine_id>/stretches")
    def night_stretches(routine_id):
        routine = load(routine_id)
        rows = get_db().execute(
            """SELECT e.*, ni.id AS item_id, ni.position, ni.status
               FROM night_stretch_items AS ni JOIN exercises AS e ON e.id = ni.exercise_id
               WHERE ni.routine_id = ? ORDER BY ni.position""", (routine_id,),
        ).fetchall()
        if not rows or all(row["status"] != "pending" for row in rows):
            return redirect(url_for("night_routine", routine_id=routine_id, _anchor="stretch"))
        items = [
            {
                **dict(row), "block": "night", "note": "", "sets": [], "reviews": [],
                "previous_performance": None, "review_url": None,
                "save_url": url_for("save_night_stretch", item_id=row["item_id"]),
            }
            for row in rows
        ]
        return render_template(
            "workout.html", session=routine, items=items, night=True,
            return_url=url_for("night_routine", routine_id=routine_id),
            soundtracks=SOUNDTRACKS,
        )

    @app.post("/api/night-items/<int:item_id>")
    def save_night_stretch(item_id):
        conn = get_db()
        item = conn.execute(
            """SELECT ni.*, e.type FROM night_stretch_items AS ni
               JOIN exercises AS e ON e.id = ni.exercise_id WHERE ni.id = ?""", (item_id,),
        ).fetchone()
        if item is None:
            return {"error": "Night stretch not found."}, 404
        data = request.get_json()
        if not isinstance(data, dict):
            return {"error": "Expected a JSON object."}, 400
        status = data.get("status", item["status"])
        if status not in ("pending", "done", "skipped"):
            return {"error": "Invalid exercise status."}, 400
        if status == "done" and item["type"] != "stretch":
            return {"error": "This exercise is no longer a stretch. Skip it or update the exercise library."}, 409
        with conn:
            conn.execute(
                "UPDATE night_stretch_items SET status = ?, completed_at = ? WHERE id = ?",
                (status, (item["completed_at"] or timestamp()) if status == "done" else None, item_id),
            )
            pending = conn.execute(
                "SELECT 1 FROM night_stretch_items WHERE routine_id = ? AND status = 'pending'",
                (item["routine_id"],),
            ).fetchone()
            conn.execute(
                "UPDATE night_routines SET stretch_status = ? WHERE id = ?",
                ("pending" if pending else "done", item["routine_id"]),
            )
            finish_if_ready(conn, item["routine_id"])
        return {"ok": True, "status": status}
