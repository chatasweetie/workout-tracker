"""Date and application-location logging for retinol usage."""

import sqlite3
from datetime import date, datetime

from flask import redirect, render_template, request, url_for


LOCATIONS = {"face": "Face", "neck": "Neck", "body": "Body"}


def register_retinol_routes(app, get_db):
    @app.route("/retinol", methods=["GET", "POST"])
    def retinol_log():
        values = {"date": date.today().isoformat(), "locations": []}
        error = None
        status = 200
        conn = get_db()

        if request.method == "POST":
            values["date"] = request.form.get("date", "")
            values["locations"] = request.form.getlist("locations")
            try:
                try:
                    logged_date = date.fromisoformat(values["date"])
                except ValueError:
                    raise ValueError("Choose a valid usage date.") from None
                if logged_date.isoformat() != values["date"]:
                    raise ValueError("Choose a valid usage date.")
                if not values["locations"]:
                    raise ValueError("Choose at least one location.")
                if any(location not in LOCATIONS for location in values["locations"]):
                    raise ValueError("Choose only Face, Neck, or Body.")

                with conn:
                    conn.execute(
                        """
                        INSERT INTO retinol_logs (date, face, neck, body, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            logged_date.isoformat(),
                            int("face" in values["locations"]),
                            int("neck" in values["locations"]),
                            int("body" in values["locations"]),
                            datetime.now().isoformat(timespec="seconds"),
                        ),
                    )
                return redirect(url_for("retinol_log", saved="1"))
            except ValueError as failure:
                error, status = str(failure), 400
            except sqlite3.Error:
                app.logger.exception("Retinol log save failed")
                error = "Could not save this entry. Your selections are still here; please retry."
                status = 500

        logs = [
            {
                **dict(row),
                "locations": [label for key, label in LOCATIONS.items() if row[key]],
            }
            for row in conn.execute(
                "SELECT * FROM retinol_logs ORDER BY date DESC, id DESC",
            ).fetchall()
        ]
        return render_template(
            "retinol.html", values=values, logs=logs, locations=LOCATIONS,
            error=error,
            saved=request.method == "GET" and request.args.get("saved") == "1",
        ), status
