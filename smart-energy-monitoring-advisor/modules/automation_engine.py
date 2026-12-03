"""Occupancy-based automatic energy-saving automation engine."""

from datetime import datetime, timezone
import threading
from typing import Dict, List

import database as db
from modules import appliance_manager


class AutomationEngine:
    """Thread-safe rule engine controlling AUTO-mode appliances from occupancy state."""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    @staticmethod
    def _parse_iso(ts: str) -> datetime:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt

    def evaluate(self) -> Dict:
        """Run one automation evaluation cycle across all zones."""
        with self._lock:
            settings = db.get_all_settings()
            enabled = settings.get("automation_enabled", "true").lower() == "true"
            grace_sec = max(5, int(float(settings.get("vacancy_grace_seconds", "30"))))
            now_dt = datetime.now(timezone.utc)
            now_iso = now_dt.replace(microsecond=0).isoformat()

            if not enabled:
                return self.get_status()

            actions_taken: List[Dict] = []

            with db.db_session() as conn:
                zones = [dict(r) for r in conn.execute("SELECT * FROM zones ORDER BY id").fetchall()]
                appliances = [dict(r) for r in conn.execute("SELECT * FROM appliances ORDER BY id").fetchall()]

            apps_by_zone: Dict[int, List[Dict]] = {z["id"]: [] for z in zones}
            for app in appliances:
                apps_by_zone.setdefault(app["zone_id"], []).append(app)

            for z in zones:
                zid = z["id"]
                zname = z["name"]
                occ = int(z["occupancy"])
                z_apps = apps_by_zone.get(zid, [])

                if occ > 0:
                    # Occupied: clear vacancy timer, set ACTIVE, turn ON AUTO lights & fans
                    if z["vacancy_started_at"] is not None or z["grid_mode"] != "ACTIVE":
                        with db.db_session() as conn:
                            conn.execute(
                                """
                                UPDATE zones
                                SET vacancy_started_at = NULL, grid_mode = 'ACTIVE', updated_at = ?
                                WHERE id = ?
                                """,
                                (now_iso, zid),
                            )
                            if z["grid_mode"] != "ACTIVE":
                                conn.execute(
                                    """
                                    INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                                    VALUES (?, NULL, 'GRID_MODE', 'INFO', ?, ?)
                                    """,
                                    (zid, f"{zname} Grid Mode restored to ACTIVE (occupancy: {occ}).", now_iso),
                                )

                    for app in z_apps:
                        # Respect manual overrides (FORCE_ON / FORCE_OFF)
                        if app["control_mode"] != "AUTO":
                            continue
                        if app["appliance_type"] in ("Light", "Fan") and app["status"] != "ON":
                            appliance_manager.control_appliance(
                                app["id"], status="ON", triggered_by="AUTOMATION"
                            )
                            actions_taken.append(
                                {"zone": zname, "appliance": app["name"], "action": "ON"}
                            )

                else:
                    # Occupancy == 0: start or check vacancy grace timer
                    if z["vacancy_started_at"] is None:
                        with db.db_session() as conn:
                            conn.execute(
                                "UPDATE zones SET vacancy_started_at = ?, updated_at = ? WHERE id = ?",
                                (now_iso, now_iso, zid),
                            )
                            conn.execute(
                                """
                                INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                                VALUES (?, NULL, 'VACANCY_TIMER', 'INFO', ?, ?)
                                """,
                                (
                                    zid,
                                    f"Vacancy timer started for {zname} ({grace_sec}s grace period before Power Saver).",
                                    now_iso,
                                ),
                            )
                    else:
                        vacant_dt = self._parse_iso(z["vacancy_started_at"])
                        elapsed_vacant = (now_dt - vacant_dt).total_seconds()
                        if elapsed_vacant >= grace_sec:
                            if z["grid_mode"] != "POWER_SAVER":
                                with db.db_session() as conn:
                                    conn.execute(
                                        "UPDATE zones SET grid_mode = 'POWER_SAVER', updated_at = ? WHERE id = ?",
                                        (now_iso, zid),
                                    )
                                    conn.execute(
                                        """
                                        INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                                        VALUES (?, NULL, 'POWER_SAVER', 'INFO', ?, ?)
                                        """,
                                        (
                                            zid,
                                            f"Power Saver activated in {zname} after {grace_sec}s vacancy.",
                                            now_iso,
                                        ),
                                    )

                            # Turn OFF AUTO-mode lights, fans, projectors, and ACs
                            for app in z_apps:
                                if app["control_mode"] != "AUTO":
                                    continue
                                if (
                                    app["appliance_type"] in ("Light", "Fan", "Air Conditioner", "Projector")
                                    and app["status"] != "OFF"
                                ):
                                    appliance_manager.control_appliance(
                                        app["id"], status="OFF", triggered_by="AUTOMATION"
                                    )
                                    actions_taken.append(
                                        {"zone": zname, "appliance": app["name"], "action": "OFF"}
                                    )

            status = self.get_status()
            status["last_cycle_actions"] = actions_taken
            return status

    def get_status(self) -> Dict:
        """Return current automation configuration and per-zone vacancy/grid state."""
        settings = db.get_all_settings()
        enabled = settings.get("automation_enabled", "true").lower() == "true"
        grace_sec = max(5, int(float(settings.get("vacancy_grace_seconds", "30"))))
        now_dt = datetime.now(timezone.utc)

        with db.db_session() as conn:
            zones = [dict(r) for r in conn.execute("SELECT * FROM zones ORDER BY id").fetchall()]
            apps = [dict(r) for r in conn.execute("SELECT * FROM appliances ORDER BY id").fetchall()]
            recent_events = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT ae.*, z.name AS zone_name
                    FROM automation_events ae
                    LEFT JOIN zones z ON z.id = ae.zone_id
                    ORDER BY ae.id DESC
                    LIMIT 25
                    """
                ).fetchall()
            ]

        apps_by_zone: Dict[int, List[Dict]] = {z["id"]: [] for z in zones}
        for a in apps:
            apps_by_zone.setdefault(a["zone_id"], []).append(a)

        zone_states = []
        for z in zones:
            z_apps = apps_by_zone.get(z["id"], [])
            remaining_sec = 0
            timer_active = False
            if z["occupancy"] == 0 and z["vacancy_started_at"] and z["grid_mode"] != "POWER_SAVER":
                vacant_dt = self._parse_iso(z["vacancy_started_at"])
                elapsed = (now_dt - vacant_dt).total_seconds()
                remaining_sec = max(0, int(round(grace_sec - elapsed)))
                timer_active = True

            zone_states.append(
                {
                    "zone_id": z["id"],
                    "zone_name": z["name"],
                    "occupancy": z["occupancy"],
                    "grid_mode": z["grid_mode"],
                    "vacancy_timer_active": timer_active,
                    "vacancy_remaining_seconds": remaining_sec,
                    "auto_count": sum(1 for a in z_apps if a["control_mode"] == "AUTO"),
                    "override_count": sum(1 for a in z_apps if a["control_mode"] != "AUTO"),
                }
            )

        return {
            "automation_enabled": enabled,
            "vacancy_grace_seconds": grace_sec,
            "zones": zone_states,
            "recent_events": recent_events,
        }


automation_engine = AutomationEngine()
