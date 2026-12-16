"""Fixed PT program; prescriptions are saved separately from the shared catalog."""
import json
import sqlite3
from datetime import datetime

from flask import abort, redirect, url_for


PROGRAM = (
    {
        "key": "knees-to-chest", "name": "Double knee to chest",
        "catalog_names": ("Supine Knees to Chest", "Double knee to chest"),
        "type": "stretch", "focus": "Back", "on_floor": 1,
        "dose": "1 set; 2 reps; hold 30 seconds. Frequency: Daily.",
        "description": "Lie on your back. Pull both knees to your chest with your hands behind the thighs until a comfortable stretch is felt in the lower back. Hold the position.",
        "seconds": 30, "per_side": 0, "timer_reps": 2, "equipment": None,
    },
    {
        "key": "wall-calf", "name": "Standing calf stretch on wall",
        "catalog_names": ("Calf stretch", "Standing calf stretch on wall"),
        "type": "stretch", "focus": "Lower legs & Feet", "on_floor": 0,
        "dose": "1 set; 2 reps; hold 30 seconds. Frequency: Daily.",
        "description": "Put the leg to be stretched behind with the heel on the floor and toes pointing directly forward. Place both hands on the wall and extend the rear knee while pushing the hips forward without bending the back knee until you feel a stretch in your back calf. Hold the stretching position.",
        "seconds": 30, "per_side": 1, "timer_reps": 2, "equipment": "Wall",
    },
    {
        "key": "single-heel-raise", "name": "Single leg heel raise",
        "catalog_names": ("Single-leg Calf Raise", "Single leg heel raise"),
        "type": "strength", "focus": "Lower legs & Feet", "on_floor": 0,
        "dose": "2-3 sets; 10 reps. Frequency: 3-4x/week.",
        "description": "Stand on one foot on the floor next to a chair or table for balance. Raise the heel to go onto your toes without bending your knee. Lower to the starting position and repeat.",
        "seconds": None, "per_side": 1, "timer_reps": 1, "equipment": "Chair or table for balance",
    },
    {
        "key": "kendall", "name": "Hip flexors stretch (Kendall)",
        "catalog_names": ("Hip flexors stretch (Kendall)",),
        "type": "stretch", "focus": "Hips & Glutes", "on_floor": 0,
        "dose": "1 set; 3 reps; hold 30 seconds. Frequency: Daily.",
        "description": "Lie on your back with your buttock at the edge of a table with your knees pulled toward your chest. Then, keep one knee as close as possible to your chest and extend the other leg over the edge of the table. Let the knee relax to feel a stretch at the front of the hip. When you're done, bring the knee back up to protect the lower back.",
        "seconds": 30, "per_side": 1, "timer_reps": 3, "equipment": "Table",
    },
    {
        "key": "partial-crunch", "name": "Partial crunches",
        "catalog_names": ("Partial crunches",),
        "type": "strength", "focus": "Core", "on_floor": 1,
        "dose": "2 sets; 10 reps; hold 1 second. Frequency: 3-4x/week.",
        "description": "Lie on your back with your knees bent and your feet flat on the floor. Lace your fingers together and support your head/neck. Tighten your stomach muscles and flatten your back against the floor. Gently contract your abdominals, while your arms lift your head off the floor slightly. Your head, neck, and shoulders remain relaxed. Lower back your head and shoulders.",
        "seconds": None, "per_side": 0, "timer_reps": 1, "equipment": None,
    },
    {
        "key": "hip-abduction", "name": "Hip abduction",
        "catalog_names": ("Side-lying Leg Raise", "Hip abduction"),
        "type": "strength", "focus": "Hips & Glutes", "on_floor": 1,
        "dose": "2 sets; 10 reps; hold 2 seconds. Frequency: 3-4x/week. Complete on both left and right sides.",
        "description": "Lay on your side with your head supported and lower leg bent. Lift the top leg up to about 30 degrees, keeping the foot parallel to the ground and the thigh aligned with the body (do not move it forward as you lift). Complete on both left and right sides.",
        "seconds": None, "per_side": 1, "timer_reps": 1, "equipment": None,
    },
    {
        "key": "band-bridge", "name": "Bridge with mini band",
        "catalog_names": ("Bridge with mini band",),
        "type": "strength", "focus": "Hips & Glutes", "on_floor": 1,
        "dose": "2 sets; 10 reps; hold 3 seconds. Frequency: 3-4x/week. Resistance: Blue band.",
        "description": "Lie on your back with your knees bent and feet hip-width apart parallel. Place an elastic around your lower thighs. Push through your heels without lifting the toes to lift your pelvis up so your body forms a straight line from your shoulders to your knees. At the top, keep your abs and buttocks engaged then lower slowly. Your knees should stay aligned with your toes through the movement.",
        "seconds": None, "per_side": 0, "timer_reps": 1, "equipment": "Blue mini band",
    },
    {
        "key": "foam-stance", "name": "Single leg stance on foam pad",
        "catalog_names": ("Single leg stance on foam pad",),
        "type": "stretch", "focus": "Balance", "on_floor": 0,
        "dose": "1 set; 2 reps; hold 30 seconds. Frequency: Daily.",
        "description": "Stand next to a chair for safety or additional support, if necessary. Place one foot in the centre of the balance cushion. Lift the other foot off the floor and balance on one leg. Hold for the prescribed time.",
        "seconds": 30, "per_side": 1, "timer_reps": 2, "equipment": "Foam pad and chair",
    },
    {
        "key": "dumbbell-squat", "name": "Dumbbell squat",
        "catalog_names": ("Dumbbell squat",),
        "type": "strength", "focus": "Thighs", "on_floor": 0,
        "dose": "2 sets; 10 reps. Frequency: 3-4x/week. Weight: 10 lb.",
        "description": "Hold free weights in your hands on your sides. Place your feet shoulder-width apart. Lower until your thighs are parallel to the ground by pushing your hips backward and flexing your knees. Keep your chest up and back neutral for the duration of the movement. Keep your heels planted on the ground and your knees aligned with your ankles.",
        "seconds": None, "per_side": 0, "timer_reps": 1, "equipment": "Dumbbells (10 lb as prescribed)",
    },
)

# Preserve the supplied relative order within each position group.
ORDER = ("wall-calf", "single-heel-raise", "foam-stance", "dumbbell-squat", "kendall",
         "knees-to-chest", "partial-crunch", "hip-abduction", "band-bridge")


def ensure_pt_exercises(conn):
    """Reuse known equivalents without overwriting them; add only missing variations."""
    exercises = {}
    for spec in PROGRAM:
        row = conn.execute(
            """SELECT e.* FROM pt_exercises AS p
               JOIN exercises AS e ON e.id = p.exercise_id WHERE p.program_key = ?""",
            (spec["key"],),
        ).fetchone()
        if row is None:
            for name in spec["catalog_names"]:
                row = conn.execute(
                    "SELECT * FROM exercises WHERE type = ? AND name = ? COLLATE NOCASE",
                    (spec["type"], name),
                ).fetchone()
                if row is not None:
                    break
            if row is None:
                cursor = conn.execute(
                    """INSERT INTO exercises
                       (type, focus, name, description, dose, equipment, on_floor, seconds, per_side, pt_only)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                    tuple(spec[key] for key in (
                        "type", "focus", "name", "description", "dose", "equipment",
                        "on_floor", "seconds", "per_side",
                    )),
                )
                row = conn.execute("SELECT * FROM exercises WHERE id = ?", (cursor.lastrowid,)).fetchone()
            conn.execute(
                "INSERT INTO pt_exercises (program_key, exercise_id) VALUES (?, ?)",
                (spec["key"], row["id"]),
            )
        if not row["active"] or row["type"] != spec["type"]:
            raise ValueError(f"PT exercise '{row['name']}' is inactive or has changed type. Restore it in the exercise library before starting PT.")
        exercises[spec["key"]] = row["id"]
    return exercises


def register_pt_routes(app, get_db):
    @app.post("/pt/start")
    def start_pt():
        conn = get_db()
        now = datetime.now().isoformat(timespec="seconds")
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                exercise_ids = ensure_pt_exercises(conn)
                existing = conn.execute(
                    """SELECT id FROM sessions WHERE day_type = 'pt' AND date = ?
                       AND finished_at IS NULL ORDER BY id DESC LIMIT 1""",
                    (now[:10],),
                ).fetchone()
                if existing:
                    session_id = existing["id"]
                else:
                    cursor = conn.execute(
                        "INSERT INTO sessions (date, day_type, started_at) VALUES (?, 'pt', ?)",
                        (now[:10], now),
                    )
                    session_id = cursor.lastrowid
                    by_key = {spec["key"]: spec for spec in PROGRAM}
                    for position, key in enumerate(ORDER, 1):
                        spec = by_key[key]
                        cursor = conn.execute(
                            """INSERT INTO session_items (session_id, position, block, exercise_id)
                               VALUES (?, ?, 'pt', ?)""",
                            (session_id, position, exercise_ids[key]),
                        )
                        prescription = {
                            field: spec[field] for field in (
                                "name", "description", "dose", "equipment",
                                "on_floor", "seconds", "per_side", "timer_reps",
                            )
                        }
                        conn.execute(
                            "INSERT INTO pt_prescriptions (session_item_id, prescription) VALUES (?, ?)",
                            (cursor.lastrowid, json.dumps(prescription)),
                        )
        except ValueError as error:
            abort(400, description=str(error))
        except sqlite3.Error:
            app.logger.exception("Could not start PT")
            abort(500, description="Could not start PT. No partial workout was saved. Please try again.")
        return redirect(url_for("workout", session_id=session_id))
