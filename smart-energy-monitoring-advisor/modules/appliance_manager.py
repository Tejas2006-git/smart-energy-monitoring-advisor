"""Appliance CRUD, software switching, wattage configuration, and event logging."""

from typing import Dict, List, Optional

import config
import database as db
from modules.energy_engine import energy_engine

VALID_STATUSES = {"ON", "OFF", "STANDBY"}
VALID_CONTROL_MODES = {"AUTO", "FORCE_ON", "FORCE_OFF"}


def list_appliances(zone_id: Optional[int] = None, appliance_type: Optional[str] = None) -> List[Dict]:
    """Return all appliances enriched with live simulated power and cost."""
    snapshot = energy_engine.get_live_snapshot()
    apps = snapshot["appliances"]
    if zone_id is not None:
        apps = [a for a in apps if a["zone_id"] == int(zone_id)]
    if appliance_type:
        apps = [a for a in apps if a["appliance_type"] == appliance_type]
    return apps


def get_appliance(appliance_id: int) -> Optional[Dict]:
    """Return a single enriched appliance or None."""
    for app in list_appliances():
        if app["id"] == int(appliance_id):
            return app
    return None


def add_appliance(
    zone_id: int,
    name: str,
    appliance_type: str,
    rated_watts: Optional[float] = None,
    standby_watts: Optional[float] = None,
    control_mode: str = "AUTO",
    status: str = "OFF",
) -> Dict:
    """Create a new software-simulated appliance in a zone."""
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise ValueError("Appliance name must be between 1 and 80 characters.")
    if appliance_type not in config.APPLIANCE_TYPES:
        raise ValueError(f"Unsupported appliance_type '{appliance_type}'.")

    defaults = config.APPLIANCE_TYPES[appliance_type]
    watts = float(rated_watts if rated_watts is not None else defaults["default_watts"])
    if watts < 0 or watts > 50000:
        raise ValueError("Rated wattage must be between 0 and 50,000 W.")

    sb_watts = float(standby_watts if standby_watts is not None else defaults["standby_watts"])
    if sb_watts < 0 or sb_watts > watts:
        raise ValueError("Standby wattage must be between 0 and rated wattage.")

    status = (status or "OFF").upper()
    if status not in VALID_STATUSES:
        raise ValueError("Status must be ON, OFF, or STANDBY.")

    control_mode = (control_mode or "AUTO").upper()
    if control_mode not in VALID_CONTROL_MODES:
        raise ValueError("control_mode must be AUTO, FORCE_ON, or FORCE_OFF.")

    now = db.utc_now_iso()
    with db.db_session() as conn:
        zone = conn.execute("SELECT id, name FROM zones WHERE id = ?", (int(zone_id),)).fetchone()
        if not zone:
            raise ValueError(f"Zone {zone_id} does not exist.")

        cur = conn.execute(
            """
            INSERT INTO appliances (
                zone_id, name, appliance_type, rated_watts, standby_watts,
                status, control_mode, cumulative_kwh, saved_kwh,
                operating_seconds, last_state_change, last_energy_update, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, 0.0, 0.0, ?, ?, ?)
            """,
            (int(zone_id), name, appliance_type, watts, sb_watts, status, control_mode, now, now, now),
        )
        new_id = cur.lastrowid

        conn.execute(
            """
            INSERT INTO appliance_events (
                zone_id, appliance_id, event_type, previous_state, new_state,
                power_watts, description, triggered_by, created_at
            ) VALUES (?, ?, 'APPLIANCE_ADDED', NULL, ?, ?, ?, 'USER', ?)
            """,
            (
                int(zone_id),
                new_id,
                status,
                watts if status == "ON" else (sb_watts if status == "STANDBY" else 0.0),
                f"Added {name} ({appliance_type}, {watts:.0f} W) to {zone['name']}.",
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
            VALUES (?, ?, 'APPLIANCE', 'INFO', ?, ?)
            """,
            (int(zone_id), new_id, f"Added appliance {name} ({watts:.0f} W) in {zone['name']}.", now),
        )

    return get_appliance(new_id)


def remove_appliance(appliance_id: int) -> bool:
    """Remove an appliance by ID and log the event."""
    energy_engine.tick()
    now = db.utc_now_iso()
    with db.db_session() as conn:
        row = conn.execute(
            """
            SELECT a.*, z.name AS zone_name
            FROM appliances a
            JOIN zones z ON z.id = a.zone_id
            WHERE a.id = ?
            """,
            (int(appliance_id),),
        ).fetchone()
        if not row:
            return False

        conn.execute("DELETE FROM appliances WHERE id = ?", (int(appliance_id),))
        conn.execute(
            """
            INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
            VALUES (?, NULL, 'APPLIANCE', 'INFO', ?, ?)
            """,
            (row["zone_id"], f"Removed appliance {row['name']} from {row['zone_name']}.", now),
        )
    return True


def control_appliance(
    appliance_id: int,
    status: Optional[str] = None,
    control_mode: Optional[str] = None,
    rated_watts: Optional[float] = None,
    standby_watts: Optional[float] = None,
    operating_hours: Optional[float] = None,
    name: Optional[str] = None,
    triggered_by: str = "USER",
) -> Dict:
    """Switch an appliance ON/OFF/STANDBY, update mode, or reconfigure wattage.

    Flushes elapsed simulated energy up to this instant before modifying state.
    """
    # Flush elapsed energy strictly before mutating state
    energy_engine.tick()
    now = db.utc_now_iso()

    with db.db_session() as conn:
        row = conn.execute(
            """
            SELECT a.*, z.name AS zone_name
            FROM appliances a
            JOIN zones z ON z.id = a.zone_id
            WHERE a.id = ?
            """,
            (int(appliance_id),),
        ).fetchone()
        if not row:
            raise ValueError(f"Appliance {appliance_id} not found.")

        old_status = row["status"]
        old_mode = row["control_mode"]
        new_status = old_status
        new_mode = old_mode
        new_watts = float(row["rated_watts"])
        new_standby = float(row["standby_watts"])
        new_name = row["name"]

        if name is not None:
            cleaned = name.strip()
            if not cleaned or len(cleaned) > 80:
                raise ValueError("Appliance name must be between 1 and 80 characters.")
            new_name = cleaned

        if rated_watts is not None:
            new_watts = float(rated_watts)
            if new_watts < 0 or new_watts > 50000:
                raise ValueError("Rated wattage must be between 0 and 50,000 W.")

        if standby_watts is not None:
            new_standby = float(standby_watts)
            if new_standby < 0 or new_standby > new_watts:
                raise ValueError("Standby wattage must be between 0 and rated wattage.")

        if control_mode is not None:
            cm = control_mode.upper()
            if cm not in VALID_CONTROL_MODES:
                raise ValueError("control_mode must be AUTO, FORCE_ON, or FORCE_OFF.")
            new_mode = cm
            # Applying FORCE_ON / FORCE_OFF updates status immediately unless status also passed
            if status is None:
                if cm == "FORCE_ON":
                    new_status = "ON"
                elif cm == "FORCE_OFF":
                    new_status = "OFF"

        if status is not None:
            st = status.upper()
            if st not in VALID_STATUSES:
                raise ValueError("Status must be ON, OFF, or STANDBY.")
            new_status = st

        new_op_sec = float(row["operating_seconds"])
        new_cum_kwh = float(row["cumulative_kwh"])
        if operating_hours is not None:
            hrs = float(operating_hours)
            if hrs < 0 or hrs > 8760:
                raise ValueError("operating_hours must be between 0 and 8760.")
            new_op_sec = hrs * 3600.0
            calc_watts = new_standby if new_status == "STANDBY" else new_watts
            new_cum_kwh = round((calc_watts * hrs) / 1000.0, 6)

        conn.execute(
            """
            UPDATE appliances
            SET name = ?, rated_watts = ?, standby_watts = ?, status = ?, control_mode = ?,
                operating_seconds = ?, cumulative_kwh = ?,
                last_state_change = CASE WHEN ? != ? THEN ? ELSE last_state_change END,
                last_energy_update = ?
            WHERE id = ?
            """,
            (
                new_name,
                new_watts,
                new_standby,
                new_status,
                new_mode,
                new_op_sec,
                new_cum_kwh,
                new_status,
                old_status,
                now,
                now,
                int(appliance_id),
            ),
        )

        eff_power = new_watts if new_status == "ON" else (new_standby if new_status == "STANDBY" else 0.0)

        if new_status != old_status:
            ev_type = (
                "APPLIANCE_ON"
                if new_status == "ON"
                else ("APPLIANCE_STANDBY" if new_status == "STANDBY" else "APPLIANCE_OFF")
            )
            desc = (
                f"{new_name} in {row['zone_name']} switched {new_status} "
                f"({eff_power:.0f} W simulated) by {triggered_by}."
            )
            conn.execute(
                """
                INSERT INTO appliance_events (
                    zone_id, appliance_id, event_type, previous_state, new_state,
                    power_watts, description, triggered_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (row["zone_id"], int(appliance_id), ev_type, old_status, new_status, eff_power, desc, triggered_by, now),
            )
            conn.execute(
                """
                INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                VALUES (?, ?, ?, 'INFO', ?, ?)
                """,
                (
                    row["zone_id"],
                    int(appliance_id),
                    "AUTOMATION" if triggered_by == "AUTOMATION" else "APPLIANCE",
                    desc,
                    now,
                ),
            )

        if new_mode != old_mode and triggered_by == "USER":
            mode_desc = (
                f"Manual override {new_mode} activated for {new_name} in {row['zone_name']}."
                if new_mode != "AUTO"
                else f"Returned {new_name} in {row['zone_name']} to AUTO occupancy control."
            )
            conn.execute(
                """
                INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                VALUES (?, ?, 'MANUAL_OVERRIDE', 'INFO', ?, ?)
                """,
                (row["zone_id"], int(appliance_id), mode_desc, now),
            )

        if rated_watts is not None and abs(new_watts - float(row["rated_watts"])) > 0.01:
            conn.execute(
                """
                INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                VALUES (?, ?, 'APPLIANCE', 'INFO', ?, ?)
                """,
                (
                    row["zone_id"],
                    int(appliance_id),
                    f"Updated {new_name} ({row['zone_name']}) power rating from {row['rated_watts']:.0f} W to {new_watts:.0f} W.",
                    now,
                ),
            )

    return get_appliance(int(appliance_id))
