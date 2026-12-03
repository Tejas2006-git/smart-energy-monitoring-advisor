"""Classroom timetable management and schedule-vs-occupancy compliance engine."""

from datetime import datetime
import re
from typing import Dict, List, Optional

import database as db

VALID_DAYS = {"ALL", "MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _validate_time(t_str: str) -> str:
    s = (t_str or "").strip()
    if not TIME_RE.match(s):
        raise ValueError(f"Invalid time '{t_str}'. Use 24-hour HH:MM format (e.g., 09:00).")
    return s


def list_timetables(zone_id: Optional[int] = None) -> List[Dict]:
    """Return all timetable entries joined with classroom name."""
    with db.db_session() as conn:
        if zone_id is not None:
            rows = conn.execute(
                """
                SELECT ct.*, z.name AS zone_name, z.code AS zone_code
                FROM classroom_timetables ct
                JOIN zones z ON z.id = ct.zone_id
                WHERE ct.zone_id = ?
                ORDER BY ct.day_of_week, ct.start_time
                """,
                (int(zone_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT ct.*, z.name AS zone_name, z.code AS zone_code
                FROM classroom_timetables ct
                JOIN zones z ON z.id = ct.zone_id
                ORDER BY ct.zone_id, ct.day_of_week, ct.start_time
                """
            ).fetchall()
    return [dict(r) for r in rows]


def add_timetable_entry(
    zone_id: int,
    subject: str,
    start_time: str,
    end_time: str,
    day_of_week: str = "ALL",
    is_free_period: bool = False,
    is_holiday: bool = False,
    manual_occupancy_override: Optional[int] = None,
    notes: str = "",
) -> Dict:
    """Create a new timetable schedule entry for a classroom."""
    subj = (subject or "").strip()
    if not subj or len(subj) > 100:
        raise ValueError("Subject/label must be between 1 and 100 characters.")
    st = _validate_time(start_time)
    et = _validate_time(end_time)
    if st >= et:
        raise ValueError("start_time must be earlier than end_time.")

    dow = (day_of_week or "ALL").upper().strip()
    if dow not in VALID_DAYS:
        raise ValueError(f"day_of_week must be one of {sorted(VALID_DAYS)}.")

    manual_val = None
    if manual_occupancy_override is not None and str(manual_occupancy_override).strip() != "":
        manual_val = max(0, int(manual_occupancy_override))

    now = db.utc_now_iso()
    with db.db_session() as conn:
        zone = conn.execute("SELECT id, name FROM zones WHERE id = ?", (int(zone_id),)).fetchone()
        if not zone:
            raise ValueError(f"Zone {zone_id} does not exist.")
        cur = conn.execute(
            """
            INSERT INTO classroom_timetables (
                zone_id, day_of_week, subject, start_time, end_time,
                is_free_period, is_holiday, manual_occupancy_override, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(zone_id),
                dow,
                subj,
                st,
                et,
                1 if is_free_period else 0,
                1 if is_holiday else 0,
                manual_val,
                (notes or "").strip()[:200],
                now,
            ),
        )
        new_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
            VALUES (?, NULL, 'TIMETABLE', 'INFO', ?, ?)
            """,
            (int(zone_id), f"Scheduled '{subj}' ({st}-{et}, {dow}) for {zone['name']}.", now),
        )
        row = conn.execute(
            """
            SELECT ct.*, z.name AS zone_name, z.code AS zone_code
            FROM classroom_timetables ct
            JOIN zones z ON z.id = ct.zone_id
            WHERE ct.id = ?
            """,
            (new_id,),
        ).fetchone()
    return dict(row)


def update_timetable_entry(entry_id: int, updates: Dict) -> Dict:
    """Update manual occupancy correction, holiday, or free-period flag on a schedule."""
    with db.db_session() as conn:
        row = conn.execute("SELECT * FROM classroom_timetables WHERE id = ?", (int(entry_id),)).fetchone()
        if not row:
            raise ValueError(f"Timetable entry {entry_id} not found.")

        is_free = int(bool(updates["is_free_period"])) if "is_free_period" in updates else row["is_free_period"]
        is_hol = int(bool(updates["is_holiday"])) if "is_holiday" in updates else row["is_holiday"]
        manual_ov = row["manual_occupancy_override"]
        if "manual_occupancy_override" in updates:
            raw = updates["manual_occupancy_override"]
            manual_ov = None if raw is None or str(raw).strip() == "" else max(0, int(raw))

        conn.execute(
            """
            UPDATE classroom_timetables
            SET is_free_period = ?, is_holiday = ?, manual_occupancy_override = ?
            WHERE id = ?
            """,
            (is_free, is_hol, manual_ov, int(entry_id)),
        )
        updated = conn.execute(
            """
            SELECT ct.*, z.name AS zone_name, z.code AS zone_code
            FROM classroom_timetables ct
            JOIN zones z ON z.id = ct.zone_id
            WHERE ct.id = ?
            """,
            (int(entry_id),),
        ).fetchone()
    return dict(updated)


def delete_timetable_entry(entry_id: int) -> bool:
    with db.db_session() as conn:
        cur = conn.execute("DELETE FROM classroom_timetables WHERE id = ?", (int(entry_id),))
        return cur.rowcount > 0


def evaluate_all_schedules(now_dt: Optional[datetime] = None) -> List[Dict]:
    """Compare observed classroom occupancy & active appliances against scheduled usage."""
    dt = now_dt or db.local_now()
    day_abbr = dt.strftime("%a").upper()[:3]
    hhmm = dt.strftime("%H:%M")
    settings = db.get_all_settings()
    sched_start = int(float(settings.get("schedule_start_hour", "8")))
    sched_end = int(float(settings.get("schedule_end_hour", "18")))
    outside_hours = dt.hour < sched_start or dt.hour >= sched_end

    with db.db_session() as conn:
        zones = [dict(r) for r in conn.execute("SELECT * FROM zones ORDER BY id").fetchall()]
        tt_rows = [dict(r) for r in conn.execute("SELECT * FROM classroom_timetables ORDER BY start_time").fetchall()]
        app_rows = [dict(r) for r in conn.execute("SELECT * FROM appliances").fetchall()]

    tt_by_zone: Dict[int, List[Dict]] = {z["id"]: [] for z in zones}
    for t in tt_rows:
        tt_by_zone.setdefault(t["zone_id"], []).append(t)

    apps_by_zone: Dict[int, List[Dict]] = {z["id"]: [] for z in zones}
    for a in app_rows:
        apps_by_zone.setdefault(a["zone_id"], []).append(a)

    results: List[Dict] = []
    for z in zones:
        zid = z["id"]
        entries = tt_by_zone.get(zid, [])
        z_apps = apps_by_zone.get(zid, [])
        active_on = [a for a in z_apps if a["status"] == "ON" and a["appliance_type"] != "Refrigerator"]
        active_watts = sum(float(a["rated_watts"]) for a in active_on)

        active_slot = None
        for e in entries:
            if e["day_of_week"] in ("ALL", day_abbr) and e["start_time"] <= hhmm < e["end_time"]:
                active_slot = e
                break

        manual_override = active_slot["manual_occupancy_override"] if active_slot else None
        detected_occ = int(z["occupancy"])
        effective_occ = int(manual_override) if manual_override is not None else detected_occ

        if active_slot:
            if active_slot["is_holiday"]:
                sched_status = "HOLIDAY"
            elif active_slot["is_free_period"]:
                sched_status = "FREE_PERIOD"
            else:
                sched_status = "IN_CLASS"
        elif outside_hours:
            sched_status = "AFTER_HOURS"
        else:
            sched_status = "UNSCHEDULED_GAP"

        alert_type = None
        alert_message = ""
        compliant = True

        if sched_status == "IN_CLASS" and effective_occ == 0:
            compliant = False
            alert_type = "SCHEDULE_EMPTY_CLASS"
            alert_message = (
                f"Scheduled class '{active_slot['subject']}' ({active_slot['start_time']}–{active_slot['end_time']}) "
                f"in {z['name']} has 0 detected occupants."
            )
            if active_on:
                alert_message += f" {len(active_on)} appliance(s) ({active_watts:.0f} W sim) are ON."
        elif sched_status in ("FREE_PERIOD", "HOLIDAY", "AFTER_HOURS", "UNSCHEDULED_GAP") and effective_occ == 0 and active_on:
            compliant = False
            alert_type = "AFTER_HOURS_ACTIVE" if sched_status == "AFTER_HOURS" else "UNOCCUPIED_SCHEDULE_WASTE"
            alert_message = (
                f"{z['name']} is in {sched_status.replace('_', ' ')} with 0 occupants, "
                f"yet {len(active_on)} appliance(s) ({active_watts:.0f} W sim) remain ON."
            )

        results.append(
            {
                "zone_id": zid,
                "zone_name": z["name"],
                "building": z["building"],
                "schedule_status": sched_status,
                "active_entry": active_slot,
                "detected_occupancy": detected_occ,
                "manual_occupancy_override": manual_override,
                "effective_occupancy": effective_occ,
                "active_appliances_count": len(active_on),
                "active_watts": round(active_watts, 1),
                "compliant": compliant,
                "alert_type": alert_type,
                "alert_message": alert_message,
            }
        )

    return results
