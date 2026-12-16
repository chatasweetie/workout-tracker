import re
from contextlib import closing
from datetime import date, datetime

import pytest

from app import create_app
from db import get_connection


@pytest.fixture
def navigation_app(tmp_path):
    csv_files = {kind: tmp_path / f"{kind}.csv" for kind in ("stretch", "strength")}
    for path in csv_files.values():
        path.write_text("Activity Name\n", encoding="utf-8")
    prompts = tmp_path / "prompts"
    prompts.write_text("Test reflection\n", encoding="utf-8")
    app = create_app({
        "TESTING": True, "DATABASE": tmp_path / "test.db",
        "BACKUP_DIR": tmp_path / "backups", "EXERCISE_CSV_FILES": csv_files,
        "NIGHT_PROMPTS_FILE": prompts,
    })
    with closing(get_connection(app.config["DATABASE"])) as conn:
        conn.execute(
            "INSERT INTO exercises (id, type, focus, name) VALUES (1, 'stretch', 'Back', 'Test stretch')"
        )
        conn.execute(
            "INSERT INTO sessions (id, date, day_type, started_at) VALUES (1, ?, 'flex', ?)",
            (date.today().isoformat(), datetime.now().isoformat()),
        )
        conn.execute(
            """INSERT INTO session_items (session_id, position, block, exercise_id)
               VALUES (1, 1, 'stretch', 1)"""
        )
        conn.execute(
            "INSERT INTO night_routines (id, date, started_at) VALUES (1, ?, ?)",
            (date.today().isoformat(), datetime.now().isoformat()),
        )
        conn.execute(
            "INSERT INTO night_stretch_items (routine_id, exercise_id, position) VALUES (1, 1, 1)"
        )
        conn.commit()
    return app


@pytest.mark.parametrize(("path", "current", "context_link"), [
    ("/", "/", "/reviews"),
    ("/history", "/history", "/activities"),
    ("/activities", None, None),
    ("/retinol", None, None),
    ("/exercises", None, None),
    ("/exercises/1/edit", None, "/exercises"),
    ("/reviews", None, "/exercises"),
    ("/session/1/summary", None, "/session/1"),
    ("/night/1", None, "#skin"),
])
def test_shared_navigation_is_first_and_retains_context_links(navigation_app, path, current, context_link):
    response = navigation_app.test_client().get(path)
    assert response.status_code == 200
    content = response.get_data(as_text=True)
    navbar = re.search(
        r'<main[^>]*>\s*(<nav class="site-nav" aria-label="Main navigation">.*?</nav>)',
        content, re.DOTALL,
    )
    assert navbar is not None
    links = re.findall(r'<a href="([^"]+)"([^>]*)>([^<]+)</a>', navbar[1])
    assert [(href, label) for href, _, label in links] == [
        ("/", "Home"), ("/history", "Workout History"),
    ]
    assert [href for href, attributes, _ in links if 'aria-current="page"' in attributes] == (
        [current] if current else []
    )
    assert content.count('aria-label="Main navigation"') == 1
    if context_link:
        assert f'href="{context_link}"' in content[navbar.end():]


@pytest.mark.parametrize("path", ["/session/1", "/night/1/stretches", "/pt/start"])
def test_exercise_players_omit_main_navigation(navigation_app, path):
    client = navigation_app.test_client()
    response = (
        client.post(path, follow_redirects=True)
        if path == "/pt/start" else client.get(path)
    )
    assert response.status_code == 200
    content = response.get_data(as_text=True)
    assert 'aria-label="Main navigation"' not in content
    assert 'id="exercise-screen"' in content
    if path == "/night/1/stretches":
        assert 'href="/night/1">Return to night routine</a>' in content
