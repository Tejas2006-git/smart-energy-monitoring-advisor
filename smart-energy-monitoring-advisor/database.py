"""SQLite database initialization, transaction management, and demo seeding."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import math
import sqlite3
import threading
from typing import Iterator

import config

_DB_LOCK = threading.RLock()


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format without microseconds."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def local_now() -> datetime:
    """Return current local naive datetime for campus schedule and display."""
    return datetime.now()


def get_connection() -> sqlite3.Connection:
    """Create a configured SQLite connection."""
    conn = sqlite3.connect(str(config.DATABASE_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


@contextmanager
def db_session() -> Iterator[sqlite3.Connection]:
    """Thread-safe transactional context manager for SQLite operations."""
    with _DB_LOCK:
        conn = get_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS zones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    code TEXT NOT NULL,
    building TEXT NOT NULL,
    floor INTEGER NOT NULL DEFAULT 1,
    zone_type TEXT NOT NULL DEFAULT 'Classroom',
    capacity INTEGER NOT NULL DEFAULT 40,
    area_sqft REAL NOT NULL DEFAULT 800.0,
    occupancy INTEGER NOT NULL DEFAULT 0 CHECK (occupancy >= 0),
    occupancy_mode TEXT NOT NULL DEFAULT 'MANUAL',
    grid_mode TEXT NOT NULL DEFAULT 'ACTIVE',
    vacancy_started_at TEXT,
    baseline_watts REAL NOT NULL DEFAULT 500.0,
    grid_x INTEGER NOT NULL DEFAULT 0,
    grid_y INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS appliances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    appliance_type TEXT NOT NULL,
    rated_watts REAL NOT NULL CHECK (rated_watts >= 0),
    standby_watts REAL NOT NULL DEFAULT 0.0 CHECK (standby_watts >= 0),
    status TEXT NOT NULL DEFAULT 'OFF' CHECK (status IN ('ON', 'OFF', 'STANDBY')),
    control_mode TEXT NOT NULL DEFAULT 'AUTO' CHECK (control_mode IN ('AUTO', 'FORCE_ON', 'FORCE_OFF')),
    cumulative_kwh REAL NOT NULL DEFAULT 0.0 CHECK (cumulative_kwh >= 0),
    saved_kwh REAL NOT NULL DEFAULT 0.0 CHECK (saved_kwh >= 0),
    operating_seconds REAL NOT NULL DEFAULT 0.0 CHECK (operating_seconds >= 0),
    last_state_change TEXT NOT NULL,
    last_energy_update TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS camera_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id INTEGER NOT NULL UNIQUE,
    source_type TEXT NOT NULL DEFAULT 'SAMPLE',
    source_uri TEXT NOT NULL DEFAULT '',
    display_label TEXT NOT NULL DEFAULT 'Sample Feed',
    status TEXT NOT NULL DEFAULT 'FALLBACK / DEMO MODE',
    detection_enabled INTEGER NOT NULL DEFAULT 1,
    last_detected_count INTEGER NOT NULL DEFAULT 0,
    last_confidence REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS occupancy_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id INTEGER NOT NULL,
    occupancy INTEGER NOT NULL CHECK (occupancy >= 0),
    source TEXT NOT NULL DEFAULT 'MANUAL',
    camera_status TEXT NOT NULL DEFAULT 'N/A',
    confidence REAL NOT NULL DEFAULT 1.0,
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS energy_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id INTEGER NOT NULL,
    appliance_id INTEGER,
    power_watts REAL NOT NULL CHECK (power_watts >= 0),
    energy_kwh REAL NOT NULL CHECK (energy_kwh >= 0),
    saved_kwh REAL NOT NULL DEFAULT 0.0 CHECK (saved_kwh >= 0),
    cost_inr REAL NOT NULL CHECK (cost_inr >= 0),
    occupancy INTEGER NOT NULL DEFAULT 0,
    record_type TEXT NOT NULL DEFAULT 'LIVE_SIMULATION',
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE,
    FOREIGN KEY (appliance_id) REFERENCES appliances(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS appliance_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id INTEGER NOT NULL,
    appliance_id INTEGER,
    event_type TEXT NOT NULL,
    previous_state TEXT,
    new_state TEXT,
    power_watts REAL NOT NULL DEFAULT 0.0,
    description TEXT NOT NULL,
    triggered_by TEXT NOT NULL DEFAULT 'USER',
    created_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE,
    FOREIGN KEY (appliance_id) REFERENCES appliances(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS automation_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id INTEGER,
    appliance_id INTEGER,
    category TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'INFO',
    description TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE SET NULL,
    FOREIGN KEY (appliance_id) REFERENCES appliances(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS anomalies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    anomaly_key TEXT NOT NULL,
    anomaly_type TEXT NOT NULL,
    zone_id INTEGER NOT NULL,
    appliance_id INTEGER,
    current_power_w REAL NOT NULL DEFAULT 0.0,
    estimated_wasted_kwh REAL NOT NULL DEFAULT 0.0,
    estimated_wasted_cost REAL NOT NULL DEFAULT 0.0,
    severity TEXT NOT NULL CHECK (severity IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    description TEXT NOT NULL,
    recommended_action TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'RESOLVED')),
    detected_at TEXT NOT NULL,
    resolved_at TEXT,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE,
    FOREIGN KEY (appliance_id) REFERENCES appliances(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rec_key TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    reason TEXT NOT NULL,
    zone_id INTEGER,
    appliance_id INTEGER,
    suggested_action TEXT NOT NULL,
    estimated_power_savings_w REAL NOT NULL DEFAULT 0.0,
    estimated_kwh_savings REAL NOT NULL DEFAULT 0.0,
    estimated_cost_savings REAL NOT NULL DEFAULT 0.0,
    priority TEXT NOT NULL DEFAULT 'MEDIUM' CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'APPLIED', 'DISMISSED')),
    created_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE,
    FOREIGN KEY (appliance_id) REFERENCES appliances(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    horizon TEXT NOT NULL,
    target_timestamp TEXT NOT NULL,
    predicted_power_w REAL NOT NULL,
    predicted_kwh REAL NOT NULL,
    predicted_cost_inr REAL NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.85,
    is_demo_forecast INTEGER NOT NULL DEFAULT 1,
    model_name TEXT NOT NULL DEFAULT 'MovingAverage+Trend',
    generated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS application_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cv_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id INTEGER NOT NULL,
    total_people INTEGER NOT NULL DEFAULT 0,
    front_count INTEGER NOT NULL DEFAULT 0,
    middle_count INTEGER NOT NULL DEFAULT 0,
    back_count INTEGER NOT NULL DEFAULT 0,
    teacher_count INTEGER NOT NULL DEFAULT 0,
    light_status TEXT NOT NULL DEFAULT 'UNCERTAIN',
    light_confidence REAL NOT NULL DEFAULT 0.0,
    fan_status TEXT NOT NULL DEFAULT 'UNCERTAIN',
    fan_confidence REAL NOT NULL DEFAULT 0.0,
    daylight_status TEXT NOT NULL DEFAULT 'UNCERTAIN',
    daylight_confidence REAL NOT NULL DEFAULT 0.0,
    daylight_brightness REAL NOT NULL DEFAULT 0.0,
    detected_appliances_json TEXT NOT NULL DEFAULT '[]',
    cv_wastage_alert TEXT NOT NULL DEFAULT '',
    camera_status TEXT NOT NULL DEFAULT 'Connected',
    detection_confidence REAL NOT NULL DEFAULT 0.0,
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS zone_cv_configs (
    zone_id INTEGER PRIMARY KEY,
    middle_y_min REAL NOT NULL DEFAULT 0.33,
    front_y_min REAL NOT NULL DEFAULT 0.66,
    teacher_x_min REAL NOT NULL DEFAULT 0.0,
    teacher_x_max REAL NOT NULL DEFAULT 0.30,
    teacher_y_min REAL NOT NULL DEFAULT 0.55,
    teacher_y_max REAL NOT NULL DEFAULT 1.0,
    window_roi_json TEXT NOT NULL DEFAULT '{"x1":0.02,"y1":0.10,"x2":0.28,"y2":0.65}',
    light_roi_json TEXT NOT NULL DEFAULT '{"x1":0.05,"y1":0.0,"x2":0.95,"y2":0.42}',
    daylight_threshold REAL NOT NULL DEFAULT 155.0,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS classroom_timetables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id INTEGER NOT NULL,
    day_of_week TEXT NOT NULL DEFAULT 'ALL',
    subject TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    is_free_period INTEGER NOT NULL DEFAULT 0,
    is_holiday INTEGER NOT NULL DEFAULT 0,
    manual_occupancy_override INTEGER,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS efficiency_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id INTEGER NOT NULL,
    score REAL NOT NULL CHECK (score >= 0 AND score <= 100),
    empty_op_penalty REAL NOT NULL DEFAULT 0.0,
    wastage_penalty REAL NOT NULL DEFAULT 0.0,
    lighting_penalty REAL NOT NULL DEFAULT 0.0,
    schedule_penalty REAL NOT NULL DEFAULT 0.0,
    historical_penalty REAL NOT NULL DEFAULT 0.0,
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (zone_id) REFERENCES zones(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS what_if_simulations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vacancy_grace_minutes REAL NOT NULL,
    fan_hours_per_day REAL NOT NULL,
    lighting_policy TEXT NOT NULL,
    schedule_hours_per_day REAL NOT NULL,
    appliance_watts_scale REAL NOT NULL DEFAULT 1.0,
    projected_daily_kwh REAL NOT NULL,
    projected_monthly_kwh REAL NOT NULL,
    projected_monthly_inr REAL NOT NULL,
    projected_monthly_co2 REAL NOT NULL,
    improvement_pct REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cv_observations_zone ON cv_observations(zone_id, recorded_at);
CREATE INDEX IF NOT EXISTS idx_efficiency_scores_zone ON efficiency_scores(zone_id, recorded_at);
CREATE INDEX IF NOT EXISTS idx_timetables_zone ON classroom_timetables(zone_id, day_of_week);

CREATE INDEX IF NOT EXISTS idx_energy_records_time ON energy_records(recorded_at);
CREATE INDEX IF NOT EXISTS idx_energy_records_zone ON energy_records(zone_id, recorded_at);
CREATE INDEX IF NOT EXISTS idx_anomalies_status ON anomalies(status, detected_at);
CREATE INDEX IF NOT EXISTS idx_automation_events_time ON automation_events(created_at);
CREATE INDEX IF NOT EXISTS idx_appliance_events_time ON appliance_events(created_at);
"""


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def _seed_timetables_and_cv_configs(conn: sqlite3.Connection) -> None:
    """Seed default CV zone boundaries and sample classroom schedules if absent."""
    now = utc_now_iso()
    zones = conn.execute("SELECT id, name FROM zones ORDER BY id").fetchall()
    for z in zones:
        conn.execute(
            """
            INSERT OR IGNORE INTO zone_cv_configs (
                zone_id, middle_y_min, front_y_min, teacher_x_min, teacher_x_max,
                teacher_y_min, teacher_y_max, window_roi_json, light_roi_json,
                daylight_threshold, updated_at
            ) VALUES (?, 0.33, 0.66, 0.0, 0.30, 0.55, 1.0, ?, ?, 155.0, ?)
            """,
            (
                z["id"],
                '{"x1":0.02,"y1":0.10,"x2":0.28,"y2":0.65}',
                '{"x1":0.05,"y1":0.0,"x2":0.95,"y2":0.42}',
                now,
            ),
        )

    existing_tt = conn.execute("SELECT COUNT(*) AS cnt FROM classroom_timetables").fetchone()["cnt"]
    if existing_tt == 0 and zones:
        zone_by_name = {z["name"]: z["id"] for z in zones}
        sample_schedules = [
            ("Classroom 101", "ALL", "Computer Architecture", "09:00", "11:00", 0, 0),
            ("Classroom 101", "ALL", "Free Period / Self Study", "11:00", "12:00", 1, 0),
            ("Classroom 101", "ALL", "Data Structures & Algorithms", "14:00", "16:30", 0, 0),
            ("Classroom 102", "ALL", "Artificial Intelligence", "08:30", "17:30", 0, 0),
            ("Computer Laboratory", "ALL", "Machine Learning Lab", "09:00", "17:00", 0, 0),
            ("Main Library", "ALL", "Open Reading Hours", "08:00", "20:00", 0, 0),
            ("Seminar Hall", "ALL", "Reserved Guest Seminar Slot", "15:00", "16:00", 1, 0),
        ]
        for zname, dow, subj, st, et, is_free, is_hol in sample_schedules:
            zid = zone_by_name.get(zname)
            if zid:
                conn.execute(
                    """
                    INSERT INTO classroom_timetables (
                        zone_id, day_of_week, subject, start_time, end_time,
                        is_free_period, is_holiday, manual_occupancy_override, notes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'Seeded institutional timetable', ?)
                    """,
                    (zid, dow, subj, st, et, is_free, is_hol, now),
                )


def init_db() -> None:
    """Create all database tables and seed demo data if database is empty."""
    with db_session() as conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_column(conn, "occupancy_history", "camera_status", "TEXT NOT NULL DEFAULT 'N/A'")
        _ensure_column(conn, "cv_observations", "teacher_count", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "cv_observations", "daylight_status", "TEXT NOT NULL DEFAULT 'UNCERTAIN'")
        _ensure_column(conn, "cv_observations", "daylight_confidence", "REAL NOT NULL DEFAULT 0.0")
        _ensure_column(conn, "cv_observations", "daylight_brightness", "REAL NOT NULL DEFAULT 0.0")
        _ensure_column(conn, "anomalies", "duration_seconds", "REAL NOT NULL DEFAULT 0.0")
        existing_zones = conn.execute("SELECT COUNT(*) AS cnt FROM zones").fetchone()["cnt"]
        if existing_zones == 0:
            _seed_demo_data_tx(conn)
        _seed_timetables_and_cv_configs(conn)


def reset_demo_data() -> None:
    """Clear operational tables and restore default hackathon demo state."""
    with db_session() as conn:
        conn.executescript(
            """
            DELETE FROM what_if_simulations;
            DELETE FROM efficiency_scores;
            DELETE FROM classroom_timetables;
            DELETE FROM zone_cv_configs;
            DELETE FROM cv_observations;
            DELETE FROM predictions;
            DELETE FROM recommendations;
            DELETE FROM anomalies;
            DELETE FROM automation_events;
            DELETE FROM appliance_events;
            DELETE FROM energy_records;
            DELETE FROM occupancy_history;
            DELETE FROM camera_sources;
            DELETE FROM appliances;
            DELETE FROM zones;
            DELETE FROM application_settings;
            """
        )
        _seed_demo_data_tx(conn)
        _seed_timetables_and_cv_configs(conn)


def _seed_demo_data_tx(conn: sqlite3.Connection) -> None:
    """Insert initial users, settings, demo zones, appliances, cameras, and 7-day baseline."""
    now = utc_now_iso()
    local_dt = local_now()

    # 1. Default user
    conn.execute(
        """
        INSERT OR IGNORE INTO users (username, full_name, email, role, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("energy_admin", "Campus Energy Manager", "admin@campus-energy.local", "admin", now),
    )

    # 2. Application settings
    for k, v in config.DEFAULT_SETTINGS.items():
        conn.execute(
            """
            INSERT OR REPLACE INTO application_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            """,
            (k, str(v), now),
        )

    tariff = float(config.DEFAULT_SETTINGS["electricity_tariff_inr"])

    # 3. Demo zones, appliances, and camera sources
    zone_ids = {}
    for z in config.DEMO_ZONES:
        grid_mode = "POWER_SAVER" if z["name"] == "Seminar Hall" else "ACTIVE"
        vacancy_started = now if z["occupancy"] == 0 else None
        cur = conn.execute(
            """
            INSERT INTO zones (
                name, code, building, floor, zone_type, capacity, area_sqft,
                occupancy, occupancy_mode, grid_mode, vacancy_started_at,
                baseline_watts, grid_x, grid_y, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                z["name"],
                z["code"],
                z["building"],
                z["floor"],
                z["zone_type"],
                z["capacity"],
                z["area_sqft"],
                z["occupancy"],
                z["occupancy_mode"],
                grid_mode,
                vacancy_started,
                z["baseline_watts"],
                z["grid_x"],
                z["grid_y"],
                now,
                now,
            ),
        )
        zid = cur.lastrowid
        zone_ids[z["name"]] = zid

        sample_path = str(config.SAMPLE_VIDEOS_DIR / z["sample_video"])
        conn.execute(
            """
            INSERT INTO camera_sources (
                zone_id, source_type, source_uri, display_label, status,
                detection_enabled, last_detected_count, last_confidence, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                zid,
                "SAMPLE",
                sample_path,
                f"Sample CCTV ({z['code']})",
                "FALLBACK / DEMO MODE",
                1,
                z["occupancy"],
                0.88 if z["occupancy"] > 0 else 0.92,
                now,
            ),
        )

        conn.execute(
            """
            INSERT INTO occupancy_history (zone_id, occupancy, source, confidence, recorded_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (zid, z["occupancy"], "DEMO_SEED", 1.0, now),
        )

        # Appliances for this zone
        for app in config.DEMO_APPLIANCES.get(z["name"], []):
            # Give slight realistic initial cumulative values for today's demo start
            initial_op_sec = 3600.0 if app["status"] == "ON" else (1800.0 if app["status"] == "STANDBY" else 0.0)
            initial_watts = (
                app["rated_watts"]
                if app["status"] == "ON"
                else (app["standby_watts"] if app["status"] == "STANDBY" else 0.0)
            )
            initial_kwh = round((initial_watts * (initial_op_sec / 3600.0)) / 1000.0, 6)
            initial_saved = 0.45 if app["status"] == "OFF" and z["occupancy"] == 0 else 0.0
            conn.execute(
                """
                INSERT INTO appliances (
                    zone_id, name, appliance_type, rated_watts, standby_watts,
                    status, control_mode, cumulative_kwh, saved_kwh,
                    operating_seconds, last_state_change, last_energy_update, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    zid,
                    app["name"],
                    app["appliance_type"],
                    app["rated_watts"],
                    app["standby_watts"],
                    app["status"],
                    app["control_mode"],
                    initial_kwh,
                    initial_saved,
                    initial_op_sec,
                    now,
                    now,
                    now,
                ),
            )

    # 4. Seed 7 days of historical hourly energy records (clearly marked DEMO_BASELINE)
    # so daily, weekly, hourly charts & 7-day baseline comparisons work out of the box.
    zone_profiles = {
        "Classroom 101": 0.42,
        "Classroom 102": 1.65,
        "Computer Laboratory": 2.15,
        "Main Library": 1.95,
        "Seminar Hall": 0.85,
    }
    for day_offset in range(7, 0, -1):
        day_dt = (local_dt - timedelta(days=day_offset)).replace(minute=0, second=0, microsecond=0)
        is_weekend = day_dt.weekday() >= 5
        day_factor = 0.35 if is_weekend else 1.0
        for hour in range(24):
            ts = day_dt.replace(hour=hour).isoformat(timespec="seconds")
            # Campus activity curve peaking 9am-4pm
            if 8 <= hour <= 17:
                hour_factor = 0.65 + 0.45 * math.sin(((hour - 8) / 9.0) * math.pi)
            elif 18 <= hour <= 21:
                hour_factor = 0.35
            else:
                hour_factor = 0.10

            for z_name, base_kw in zone_profiles.items():
                zid = zone_ids[z_name]
                kwh = round(base_kw * day_factor * hour_factor, 4)
                power_w = round(kwh * 1000.0, 2)
                saved_kwh = round(kwh * 0.22, 4)
                cost = round(kwh * tariff, 2)
                est_occ = int(20 * day_factor * hour_factor) if 8 <= hour <= 17 else 0
                conn.execute(
                    """
                    INSERT INTO energy_records (
                        zone_id, appliance_id, power_watts, energy_kwh,
                        saved_kwh, cost_inr, occupancy, record_type, recorded_at
                    ) VALUES (?, NULL, ?, ?, ?, ?, ?, 'DEMO_BASELINE', ?)
                    """,
                    (zid, power_w, kwh, saved_kwh, cost, est_occ, ts),
                )

    # 5. Seed today's earlier hourly buckets up to current hour - 1
    today_start = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    for hour in range(max(0, local_dt.hour)):
        ts = today_start.replace(hour=hour).isoformat(timespec="seconds")
        hour_factor = 0.72 if 8 <= hour <= 17 else 0.14
        for z_name, base_kw in zone_profiles.items():
            zid = zone_ids[z_name]
            kwh = round(base_kw * hour_factor * 0.85, 4)
            power_w = round(kwh * 1000.0, 2)
            saved_kwh = round(kwh * 0.24, 4)
            cost = round(kwh * tariff, 2)
            est_occ = 18 if 8 <= hour <= 17 else 0
            conn.execute(
                """
                INSERT INTO energy_records (
                    zone_id, appliance_id, power_watts, energy_kwh,
                    saved_kwh, cost_inr, occupancy, record_type, recorded_at
                ) VALUES (?, NULL, ?, ?, ?, ?, ?, 'DEMO_BASELINE', ?)
                """,
                (zid, power_w, kwh, saved_kwh, cost, est_occ, ts),
            )

    # 6. Initial system log event
    conn.execute(
        """
        INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
        VALUES (NULL, NULL, 'SYSTEM', 'INFO', ?, ?)
        """,
        ("Simulation environment initialized with 5 campus zones and 26 software-modeled appliances.", now),
    )


def get_setting(key: str, default: str = "") -> str:
    """Fetch a single application setting value."""
    with db_session() as conn:
        row = conn.execute("SELECT value FROM application_settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def get_all_settings(mask_secrets: bool = True) -> dict:
    """Return all application settings as a dictionary."""
    with db_session() as conn:
        rows = conn.execute("SELECT key, value FROM application_settings").fetchall()
        result = {row["key"]: row["value"] for row in rows}
    if mask_secrets and "llm_api_key" in result:
        has_key = bool(result["llm_api_key"])
        result["llm_api_key_configured"] = has_key
        result["llm_api_key"] = "••••••••" if has_key else ""
    return result


def update_settings(updates: dict) -> dict:
    """Persist validated settings updates."""
    now = utc_now_iso()
    with db_session() as conn:
        for k, v in updates.items():
            conn.execute(
                """
                INSERT OR REPLACE INTO application_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                """,
                (str(k), str(v), now),
            )
    return get_all_settings(mask_secrets=True)
