"""Database setup for the workout tracker."""
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta


DB_PATH = Path(__file__).parent / "data" / "workout.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS exercises (
  id INTEGER PRIMARY KEY,
  type TEXT NOT NULL CHECK (type IN ('stretch','strength')),
  focus TEXT NOT NULL,
  name TEXT NOT NULL,
  description TEXT,
  dose TEXT,
  image_url TEXT,
  equipment TEXT,
  on_floor INTEGER NOT NULL DEFAULT 0,
  seconds INTEGER,
  per_side INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  pt_only INTEGER NOT NULL DEFAULT 0 CHECK (pt_only IN (0,1)),
  UNIQUE (type, name)
);

CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,
  day_type TEXT NOT NULL CHECK (day_type IN ('full','flex','pt')),
  started_at TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE IF NOT EXISTS session_items (
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES sessions(id),
  position INTEGER NOT NULL,
  block TEXT NOT NULL,
  exercise_id INTEGER NOT NULL REFERENCES exercises(id),
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','done','skipped')),
  note TEXT,
  completed_at TEXT
);

CREATE TABLE IF NOT EXISTS strength_sets (
  id INTEGER PRIMARY KEY,
  session_item_id INTEGER NOT NULL REFERENCES session_items(id),
  set_number INTEGER NOT NULL,
  reps INTEGER,
  weight REAL
);

CREATE TABLE IF NOT EXISTS pt_exercises (
  program_key TEXT PRIMARY KEY,
  exercise_id INTEGER NOT NULL UNIQUE REFERENCES exercises(id)
);

CREATE TABLE IF NOT EXISTS pt_prescriptions (
  session_item_id INTEGER PRIMARY KEY REFERENCES session_items(id),
  prescription TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exercise_review_notes (
  id INTEGER PRIMARY KEY,
  exercise_id INTEGER NOT NULL REFERENCES exercises(id),
  session_item_id INTEGER REFERENCES session_items(id),
  note TEXT NOT NULL CHECK (length(trim(note)) > 0),
  created_at TEXT NOT NULL,
  resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_exercise_reviews_open
ON exercise_review_notes (exercise_id, resolved_at);

CREATE TABLE IF NOT EXISTS activity_logs (
  id INTEGER PRIMARY KEY,
  activity_type TEXT NOT NULL CHECK (activity_type IN ('walk','run','bike')),
  date TEXT NOT NULL,
  duration_minutes REAL NOT NULL CHECK (duration_minutes > 0),
  distance_miles REAL NOT NULL CHECK (distance_miles >= 0),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS retinol_logs (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,
  face INTEGER NOT NULL CHECK (face IN (0, 1)),
  neck INTEGER NOT NULL CHECK (neck IN (0, 1)),
  body INTEGER NOT NULL CHECK (body IN (0, 1)),
  created_at TEXT NOT NULL,
  CHECK (face + neck + body > 0)
);

CREATE TABLE IF NOT EXISTS night_routines (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL UNIQUE,
  started_at TEXT NOT NULL,
  skin_status TEXT NOT NULL DEFAULT 'pending' CHECK (skin_status IN ('pending','done','skipped')),
  retinol_status TEXT NOT NULL DEFAULT 'pending' CHECK (retinol_status IN ('pending','done','skipped')),
  retinol_log_id INTEGER REFERENCES retinol_logs(id),
  stretch_status TEXT NOT NULL DEFAULT 'pending' CHECK (stretch_status IN ('pending','done','skipped')),
  journal_status TEXT NOT NULL DEFAULT 'pending' CHECK (journal_status IN ('pending','done','skipped')),
  prompt_id TEXT REFERENCES night_prompts(id),
  prompt_cycle INTEGER,
  finished_at TEXT
);

CREATE TABLE IF NOT EXISTS night_skin_issues (
  routine_id INTEGER NOT NULL REFERENCES night_routines(id),
  area TEXT NOT NULL,
  symptoms TEXT NOT NULL,
  severity TEXT NOT NULL CHECK (severity IN ('mild','moderate','severe')),
  note TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (routine_id, area)
);

CREATE TABLE IF NOT EXISTS night_stretch_items (
  id INTEGER PRIMARY KEY,
  routine_id INTEGER NOT NULL REFERENCES night_routines(id),
  exercise_id INTEGER NOT NULL REFERENCES exercises(id),
  position INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','done','skipped')),
  completed_at TEXT,
  UNIQUE (routine_id, exercise_id)
);

CREATE TABLE IF NOT EXISTS night_prompts (
  id TEXT PRIMARY KEY,
  text TEXT NOT NULL UNIQUE,
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1))
);

CREATE TABLE IF NOT EXISTS night_prompt_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  cycle INTEGER NOT NULL DEFAULT 1
);
INSERT OR IGNORE INTO night_prompt_state (id) VALUES (1);

CREATE TABLE IF NOT EXISTS night_prompt_uses (
  cycle INTEGER NOT NULL,
  prompt_id TEXT NOT NULL REFERENCES night_prompts(id),
  routine_id INTEGER NOT NULL UNIQUE REFERENCES night_routines(id),
  PRIMARY KEY (cycle, prompt_id)
);

CREATE TABLE IF NOT EXISTS night_prompt_replacements (
  routine_id INTEGER PRIMARY KEY REFERENCES night_routines(id),
  prompt_id TEXT NOT NULL REFERENCES night_prompts(id)
);

"""


def get_connection(db_path=DB_PATH):
    """Open the database. Rows can be read like dicts: row["name"]."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite ignores foreign keys unless asked
    return conn


def init_db(conn):
    """Create the tables if they do not exist yet. Safe to run every time."""
    conn.executescript(SCHEMA)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(exercises)")}
    if "pt_only" not in columns:
        conn.execute(
            "ALTER TABLE exercises ADD COLUMN pt_only INTEGER NOT NULL DEFAULT 0 CHECK (pt_only IN (0,1))"
        )
    conn.commit()
    session_sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'sessions'"
    ).fetchone()[0]
    if "'pt'" not in session_sql:
        # Rebuild only the parent table with foreign keys disabled; IDs and child rows stay intact.
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""CREATE TABLE sessions_new (
                    id INTEGER PRIMARY KEY,
                    date TEXT NOT NULL,
                    day_type TEXT NOT NULL CHECK (day_type IN ('full','flex','pt')),
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                )""")
                conn.execute("INSERT INTO sessions_new SELECT * FROM sessions")
                conn.execute("DROP TABLE sessions")
                conn.execute("ALTER TABLE sessions_new RENAME TO sessions")
                if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise sqlite3.IntegrityError("PT migration failed the foreign key check.")
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

def close_expired_sessions(conn, now=None):
    """Close unfinished sessions started more than 24 hours ago.

    Preserve completed/skipped items, notes, and strength sets.
    Only pending items become skipped.
    """
    now = now or datetime.now()
    cutoff = (now - timedelta(hours=24)).isoformat(
        timespec="seconds"
    )

    expired = conn.execute(
        """
        SELECT id
        FROM sessions
        WHERE finished_at IS NULL
          AND started_at < ?
        """,
        (cutoff,),
    ).fetchall()

    with conn:
        for session in expired:
            session_id = session["id"]

            conn.execute(
                """
                UPDATE session_items
                SET status = 'skipped', completed_at = NULL
                WHERE session_id = ?
                  AND status = 'pending'
                """,
                (session_id,),
            )

            conn.execute(
                """
                UPDATE sessions
                SET finished_at = ?
                WHERE id = ?
                  AND finished_at IS NULL
                """,
                (
                    now.isoformat(timespec="seconds"),
                    session_id,
                ),
            )

    return len(expired)