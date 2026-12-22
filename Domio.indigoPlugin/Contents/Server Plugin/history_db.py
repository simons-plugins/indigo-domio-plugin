"""
Database abstraction for reading Indigo SQL Logger history data.
Supports SQLite and PostgreSQL backends (read-only access).
"""
import glob
import os
import re
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone


# SQL Logger spawns a fresh column suffixed with an epoch whenever a logged
# state's data type changes (it can't ALTER the existing column), e.g.
# "temperature_1775461714" alongside the live "temperature". It also renames a
# device's own "id" state to "indigo_id" (to avoid clashing with the table PK)
# and then suffixes THAT on every str/int flip. All of these are dead columns
# that clutter the chart picker — match the epoch-suffix to drop them.
_SQL_LOGGER_ARTIFACT_RE = re.compile(r"_\d{6,}$")


# Time bucket sizes for downsampling (in seconds)
RANGE_BUCKETS = {
    "1h":  None,      # raw data, no bucketing
    "6h":  120,       # 2 minute buckets
    "24h": 300,       # 5 minute buckets
    "7d":  1800,      # 30 minute buckets
    "30d": 10800,     # 3 hour buckets
}

RANGE_DELTAS = {
    "1h":  timedelta(hours=1),
    "6h":  timedelta(hours=6),
    "24h": timedelta(hours=24),
    "7d":  timedelta(days=7),
    "30d": timedelta(days=30),
}


def _local_walltime_epoch_to_utc(epoch_as_if_utc):
    """Convert an "epoch computed as if the wallclock were UTC" into a true UTC epoch.

    Indigo's SQL Logger stores naive **local** timestamps, but both backends compute
    the epoch as if those wallclock values were UTC (SQLite ``strftime('%s', ts)`` and
    Postgres ``EXTRACT(EPOCH FROM ts)`` on a ``timestamp without time zone``). That makes
    the value an hour too high under BST (and correct under GMT), so the chart reads an
    hour ahead in summer.

    Recover the wallclock from the as-if-UTC epoch, then re-interpret it in the server's
    local timezone via ``datetime.timestamp()`` (which treats a naive datetime as local,
    DST-aware for that specific date).

    DST-transition note: a wallclock that falls inside a spring-forward gap or fall-back
    overlap (the ~1-2 logged samples per year at the changeover) resolves via the default
    ``fold=0``, so it can be placed up to an hour off. Cosmetic on a chart; not worth handling.
    """
    wall = datetime.fromtimestamp(epoch_as_if_utc, tz=timezone.utc).replace(tzinfo=None)
    return int(wall.timestamp())


def _to_float(value_raw):
    """Convert a raw column value to float; None for NULL/empty.

    Handles booleans (PG returns 't'/'f' strings via psql). Raises ValueError
    for a non-numeric string."""
    if isinstance(value_raw, bool):
        return 1.0 if value_raw else 0.0
    if isinstance(value_raw, str):
        if value_raw.lower() in ("t", "true"):
            return 1.0
        if value_raw.lower() in ("f", "false"):
            return 0.0
        if value_raw == "":
            return None
    if value_raw is None:
        return None
    return float(value_raw)


class HistoryDB:
    """Read-only access to Indigo SQL Logger database."""

    def __init__(self, db_type, logger, sqlite_path=None,
                 pg_host=None, pg_port=None, pg_user=None, pg_password=None, pg_database=None):
        self.db_type = db_type
        self.logger = logger
        self.sqlite_path = sqlite_path
        self.pg_config = {
            "host": pg_host or "127.0.0.1",
            "port": int(pg_port or 5432),
            "user": pg_user or "postgres",
            "password": pg_password or "",
            "database": pg_database or "indigo_history",
        }

    def test_connection(self):
        """Test that we can connect and read the database."""
        try:
            if self.db_type == "sqlite":
                conn = sqlite3.connect(self.sqlite_path)
                conn.execute("PRAGMA query_only = ON")
                conn.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 1")
                conn.close()
            else:
                _, rows = self._execute_pg("SELECT 1 AS test")
                if not rows:
                    raise Exception("PostgreSQL query returned no results")
            return True
        except Exception as e:
            self.logger.error(f"Database connection test failed: {e}")
            return False

    def _execute_sqlite(self, sql, params=()):
        """Execute a read-only SQLite query and return rows."""
        conn = sqlite3.connect(self.sqlite_path)
        try:
            conn.execute("PRAGMA query_only = ON")
            cursor = conn.execute(sql, params)
            columns = [desc[0] for desc in cursor.description] if cursor.description else []
            rows = cursor.fetchall()
            return columns, rows
        finally:
            conn.close()

    def _execute_pg(self, sql, params=()):
        """Execute a PostgreSQL query via psql CLI and return rows as tuples."""
        # Substitute parameters into SQL (psql doesn't support parameterised queries)
        # Only used for simple string substitution (timestamps, table names)
        if params:
            # Replace %s placeholders with properly quoted values
            parts = sql.split("%s")
            assembled = parts[0]
            for i, param in enumerate(params):
                escaped = str(param).replace("'", "''")
                assembled += f"'{escaped}'" + parts[i + 1]
            sql = assembled

        # Find psql - Postgres.app doesn't add to system PATH
        psql = "/Applications/Postgres.app/Contents/Versions/latest/bin/psql"
        if not os.path.exists(psql):
            # Try version-specific path
            matches = glob.glob("/Applications/Postgres.app/Contents/Versions/*/bin/psql")
            psql = matches[0] if matches else "psql"

        cmd = [
            psql,
            "-h", self.pg_config["host"],
            "-p", str(self.pg_config["port"]),
            "-U", self.pg_config["user"],
            "-d", self.pg_config["database"],
            "--no-align",       # unaligned output
            "--field-separator", "\t",
            "--tuples-only",    # no headers/footer for data queries
            "--pset", "null=",  # empty string for NULLs
            "-c", sql,
        ]

        env = None
        if self.pg_config["password"]:
            env = os.environ.copy()
            env["PGPASSWORD"] = self.pg_config["password"]

        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30, env=env)

        if result.returncode != 0:
            raise Exception(f"psql error: {result.stderr.strip()}")

        rows = []
        for line in result.stdout.strip().split("\n"):
            if line:
                rows.append(tuple(line.split("\t")))
        return [], rows  # columns not easily parsed from tuples-only mode

    def _execute(self, sql, params=()):
        """Execute query on configured backend."""
        if self.db_type == "sqlite":
            return self._execute_sqlite(sql, params)
        else:
            return self._execute_pg(sql, params)

    def get_device_tables(self):
        """Return list of device IDs that have history tables."""
        if self.db_type == "sqlite":
            sql = "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'device_history_%'"
        else:
            sql = "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename LIKE 'device_history_%'"

        try:
            _, rows = self._execute(sql)
            device_ids = []
            for row in rows:
                table_name = row[0]
                parts = table_name.split("device_history_")
                if len(parts) == 2 and parts[1].isdigit():
                    device_ids.append(int(parts[1]))
            return device_ids
        except Exception as e:
            self.logger.error(f"Error listing device tables: {e}")
            return []

    def get_columns(self, device_id):
        """Return list of columns and their types for a device history table."""
        table_name = f"device_history_{device_id}"
        try:
            if self.db_type == "sqlite":
                sql = f'SELECT name, type FROM pragma_table_info("{table_name}")'
                _, rows = self._execute(sql)
            else:
                sql = ("SELECT column_name, data_type FROM information_schema.columns "
                       "WHERE table_name = %s AND table_schema = 'public'")
                _, rows = self._execute(sql, (table_name,))

            columns = []
            for name, col_type in rows:
                if name in ("id", "ts"):
                    continue
                # Skip SQL Logger artifacts that flood the chart picker:
                #  - "indigo_id": the device's own `id` state, renamed to dodge the
                #    table PK clash (a reading-ID string — useless for charting).
                #  - "<state>_<epoch>" / "indigo_id_<epoch>": dead type-change
                #    duplicates (see _SQL_LOGGER_ARTIFACT_RE).
                if name == "indigo_id" or _SQL_LOGGER_ARTIFACT_RE.search(name):
                    continue
                # Defensive: bare internal numeric state keys (e.g. "1779419337710")
                if name.lstrip("-").isdigit():
                    continue
                # Normalise type names
                col_type_lower = col_type.lower()
                if col_type_lower in ("bool", "boolean"):
                    mapped = "bool"
                elif col_type_lower in ("integer", "int", "bigint", "smallint"):
                    mapped = "int"
                elif col_type_lower in ("real", "float", "double precision", "numeric"):
                    mapped = "float"
                else:
                    mapped = "text"
                columns.append({"name": name, "type": mapped})
            return columns
        except Exception as e:
            # A genuinely absent history table yields zero rows (not an exception) from
            # both pragma_table_info and information_schema.columns, so anything caught
            # here is a real lookup failure (DB down, psql error, permissions) and must
            # propagate — swallowing it would make it indistinguishable from "no table".
            self.logger.error(f"Error getting columns for device {device_id}: {e}")
            raise

    def query_history(self, device_id, column, time_range="24h", max_points=300):
        """
        Query device history for a specific column over a time range.
        Returns dict with points, min, max, current values.

        SQL Logger stores naive LOCAL timestamps, so the range filter is built in
        local time and the per-point epochs are corrected to true UTC via
        _local_walltime_epoch_to_utc (see that helper for the why).
        """
        table_name = f"device_history_{device_id}"
        bucket_seconds = RANGE_BUCKETS.get(time_range)
        delta = RANGE_DELTAS.get(time_range, timedelta(hours=24))

        # SQL Logger stores naive local timestamps, so filter in local walltime.
        start_time = datetime.now() - delta
        start_ts = start_time.strftime("%Y-%m-%d %H:%M:%S")

        # Determine column type first
        columns_info = self.get_columns(device_id)
        col_type = "float"
        for c in columns_info:
            if c["name"].lower() == column.lower():
                col_type = c["type"]
                column = c["name"]  # use exact case from DB
                break

        try:
            if col_type == "bool" or bucket_seconds is None:
                # Boolean data or short range: return raw rows
                points = self._query_raw(table_name, column, start_ts)
            else:
                # Numeric data with bucketing
                points = self._query_bucketed(table_name, column, start_ts, bucket_seconds)

            # SQL Logger only writes on change, so the value in force at the
            # window start may predate it. A failed lookup is reported via
            # "before_error", never collapsed into "no earlier value" (null).
            extra = {}
            try:
                before = self._query_before(table_name, column, start_ts, col_type, bucket_seconds)
            except Exception as e:
                self.logger.error(
                    f"Error querying value before window for device {device_id}, column {column}: {e}")
                before = None
                extra["before_error"] = str(e)

            if not points:
                return {
                    "points": [],
                    "min": None,
                    "max": None,
                    "current": None,
                    "type": col_type,
                    "before": before,
                    **extra,
                }

            values = [p["v"] for p in points if p["v"] is not None]
            return {
                "points": points,
                "min": min(values) if values else None,
                "max": max(values) if values else None,
                "current": values[-1] if values else None,
                "type": col_type,
                "before": before,
                **extra,
            }
        except Exception as e:
            self.logger.error(f"Error querying history for device {device_id}, column {column}: {e}")
            raise

    def _query_before(self, table_name, column, start_ts, col_type, bucket_seconds):
        """Newest non-null value strictly before ``start_ts`` as ``{"t", "v"}``
        (same epoch correction and value conversion as the window points), or
        None when there is no earlier row. Raises on a query failure or an
        unconvertible value: None must only ever mean "no earlier value"."""
        # ORDER BY id, not ts: SQL Logger tables have no index on ts, so
        # ts DESC would be a full scan plus sort on every chart request. id is
        # the primary key and rises with insert order, so this is a backward
        # primary-key scan that stops at the first row matching the WHERE.
        if self.db_type == "sqlite":
            sql = (
                f'SELECT strftime("%s", ts) as epoch, "{column}" '
                f'FROM "{table_name}" '
                f'WHERE ts < ? AND "{column}" IS NOT NULL '
                f'ORDER BY id DESC LIMIT 1'
            )
        else:
            sql = (
                f'SELECT EXTRACT(EPOCH FROM ts)::bigint as epoch, "{column}" '
                f'FROM "{table_name}" '
                f'WHERE ts < %s AND "{column}" IS NOT NULL '
                f'ORDER BY id DESC LIMIT 1'
            )
        _, rows = self._execute(sql, (start_ts,))
        if not rows:
            return None
        row = rows[0]
        # _execute_pg's .strip() removes the trailing empty field (a NULL
        # value) from the last line of psql output, leaving a 1-field row.
        if len(row) < 2 or row[0] is None or row[0] == "":
            raise ValueError(f"malformed earlier row {tuple(row)!r}")
        epoch = _local_walltime_epoch_to_utc(int(row[0]))
        value = _to_float(row[1])
        if value is None:
            raise ValueError(f"empty earlier value in row {tuple(row)!r}")
        if col_type != "bool" and bucket_seconds is not None:
            value = round(value, 2)  # same as bucketed window points
        return {"t": epoch, "v": value}

    def _query_raw(self, table_name, column, start_ts):
        """Return raw data points (no aggregation)."""
        if self.db_type == "sqlite":
            sql = (
                f'SELECT strftime("%s", ts) as epoch, "{column}" '
                f'FROM "{table_name}" '
                f'WHERE ts >= ? AND "{column}" IS NOT NULL '
                f'ORDER BY ts'
            )
            _, rows = self._execute(sql, (start_ts,))
        else:
            sql = (
                f'SELECT EXTRACT(EPOCH FROM ts)::bigint as epoch, "{column}" '
                f'FROM "{table_name}" '
                f'WHERE ts >= %s AND "{column}" IS NOT NULL '
                f'ORDER BY ts'
            )
            _, rows = self._execute(sql, (start_ts,))

        points = []
        for row in rows:
            epoch_raw = row[0]
            value_raw = row[1]
            if epoch_raw is None or epoch_raw == "":
                continue
            epoch = _local_walltime_epoch_to_utc(int(epoch_raw))
            value = _to_float(value_raw)
            if value is None:
                continue
            points.append({"t": epoch, "v": value})
        return points

    def _query_bucketed(self, table_name, column, start_ts, bucket_seconds):
        """Return aggregated data points using time buckets."""
        if self.db_type == "sqlite":
            sql = (
                f'SELECT (CAST(strftime("%s", ts) AS INTEGER) / {bucket_seconds}) * {bucket_seconds} as bucket, '
                f'AVG("{column}") as avg_val '
                f'FROM "{table_name}" '
                f'WHERE ts >= ? AND "{column}" IS NOT NULL '
                f'GROUP BY bucket '
                f'ORDER BY bucket'
            )
            _, rows = self._execute(sql, (start_ts,))
        else:
            sql = (
                f'SELECT (EXTRACT(EPOCH FROM ts)::bigint / {bucket_seconds}) * {bucket_seconds} as bucket, '
                f'AVG("{column}") as avg_val '
                f'FROM "{table_name}" '
                f'WHERE ts >= %s AND "{column}" IS NOT NULL '
                f'GROUP BY bucket '
                f'ORDER BY bucket'
            )
            _, rows = self._execute(sql, (start_ts,))

        points = []
        for row in rows:
            epoch_raw = row[0]
            value_raw = row[1]
            if epoch_raw is None or epoch_raw == "":
                continue
            if value_raw is None or value_raw == "":
                continue
            epoch = _local_walltime_epoch_to_utc(int(epoch_raw))
            value = round(float(value_raw), 2)
            points.append({"t": epoch, "v": value})
        return points

    def close(self):
        """No persistent connections to close (SQLite opens per-query, PG uses psql CLI)."""
        pass
