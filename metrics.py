"""Store daily aggregate statistics in PostgreSQL."""
from datetime import datetime, timedelta, timezone
import sqlite3
from contextlib import closing

import psycopg


class Metrics:
    def __init__(self, db):
        self.db = db

    def import_legacy(self, path):
        if not path.is_file():
            return
        key = f"legacy_metrics:{path.resolve()}"
        with self.db.connect() as conn:
            inserted = conn.execute("INSERT INTO app_settings VALUES (%s,'imported') ON CONFLICT DO NOTHING RETURNING key", (key,)).fetchone()
            if not inserted:
                return
            with closing(sqlite3.connect(path)) as legacy, conn.cursor() as cursor:
                rows = legacy.execute("SELECT day,metric,value FROM metrics").fetchall()
                cursor.executemany("""INSERT INTO metrics VALUES (%s,%s,%s)
                    ON CONFLICT (day,metric) DO UPDATE SET value=metrics.value+excluded.value""", rows)

    def record(self, **values):
        day = datetime.now(timezone.utc).date()
        try:
            with self.db.connect() as conn, conn.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO metrics (day, metric, value) VALUES (%s, %s, %s)
                    ON CONFLICT (day, metric) DO UPDATE SET value = metrics.value + excluded.value
                """, [(day, name, value) for name, value in values.items()])
        except psycopg.Error as exc:
            print(f"Could not record metrics: {exc}", flush=True)

    def snapshot(self):
        today = datetime.now(timezone.utc).date()
        dates = [(today - timedelta(days=offset)).isoformat() for offset in range(29, -1, -1)]
        with self.db.connect() as conn:
            totals = {row["metric"]: row["total"] for row in conn.execute("SELECT metric, SUM(value)::bigint AS total FROM metrics GROUP BY metric")}
            rows = conn.execute("SELECT day, metric, value FROM metrics WHERE day >= %s", (dates[0],))
            daily = {day: {} for day in dates}
            for row in rows:
                day = row["day"].isoformat()
                if day in daily:
                    daily[day][row["metric"]] = row["value"]
        return {"totals": totals, "daily": [{"day": day, **values} for day, values in daily.items()]}
