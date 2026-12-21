"""Store daily aggregate usage statistics independently of temporary video files."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone


class Metrics:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS metrics (
                    day TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    value INTEGER NOT NULL,
                    PRIMARY KEY (day, metric)
                )
            """)

    def record(self, **values):
        day = datetime.now(timezone.utc).date().isoformat()
        try:
            with closing(sqlite3.connect(self.path)) as connection, connection:
                connection.executemany("""
                    INSERT INTO metrics (day, metric, value) VALUES (?, ?, ?)
                    ON CONFLICT (day, metric) DO UPDATE SET value = value + excluded.value
                """, [(day, name, value) for name, value in values.items()])
        except sqlite3.Error as exc:
            print(f"Could not record metrics: {exc}", flush=True)

    def snapshot(self):
        today = datetime.now(timezone.utc).date()
        dates = [(today - timedelta(days=offset)).isoformat() for offset in range(29, -1, -1)]
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("BEGIN")
            totals = dict(connection.execute("SELECT metric, SUM(value) FROM metrics GROUP BY metric"))
            rows = connection.execute("SELECT day, metric, value FROM metrics WHERE day >= ?", (dates[0],))
            daily = {day: {} for day in dates}
            for day, metric, value in rows:
                if day in daily:
                    daily[day][metric] = value
        return {"totals": totals, "daily": [{"day": day, **values} for day, values in daily.items()]}
