"""Real-time software-based elapsed-time energy simulator and analytics engine."""

from collections import deque
from datetime import datetime, timedelta, timezone
import threading
import time
from typing import Dict, List, Optional

import config
import database as db


class EnergyEngine:
    """Thread-safe elapsed-time energy measurement simulator.

    All power and energy figures are software-simulated estimates computed from
    configured appliance wattages and real elapsed operating durations:
        Energy (kWh) = Power (W) * Operating Time (hours) / 1000
        Cost (INR)   = Energy (kWh) * Electricity Tariff (INR/kWh)
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._last_tick_mono: float = time.monotonic()
        self._last_db_record_mono: float = time.monotonic()
        self._live_series: deque = deque(maxlen=120)  # Last 120 samples (~2 min at 1s interval)

    @staticmethod
    def _effective_watts(status: str, rated_watts: float, standby_watts: float) -> float:
        if status == "ON":
            return max(0.0, float(rated_watts))
        if status == "STANDBY":
            return max(0.0, float(standby_watts))
        return 0.0

    def reset_clock(self) -> None:
        """Reset monotonic timers after a demo reset."""
        with self._lock:
            self._last_tick_mono = time.monotonic()
            self._last_db_record_mono = time.monotonic()
            self._live_series.clear()

    def tick(self, force_record_snapshot: bool = False) -> Dict:
        """Advance simulated energy accumulation using exact elapsed time."""
        with self._lock:
            now_mono = time.monotonic()
            raw_elapsed = max(0.0, now_mono - self._last_tick_mono)
            self._last_tick_mono = now_mono

            settings = db.get_all_settings()
            sim_running = settings.get("simulation_running", "true").lower() == "true"
            speed = max(0.1, min(120.0, float(settings.get("simulation_speed", "1.0"))))
            tariff = max(0.0, float(settings.get("electricity_tariff_inr", "8.0")))
            elapsed_sec = (raw_elapsed * speed) if sim_running else 0.0
            elapsed_hours = elapsed_sec / 3600.0
            now_iso = db.utc_now_iso()
            local_iso = db.local_now().isoformat(timespec="seconds")

            total_power_w = 0.0
            total_standby_w = 0.0
            active_count = 0
            standby_count = 0
            zone_power: Dict[int, float] = {}
            zone_energy_delta: Dict[int, float] = {}
            zone_saved_delta: Dict[int, float] = {}

            with db.db_session() as conn:
                zones = {
                    row["id"]: dict(row)
                    for row in conn.execute("SELECT * FROM zones").fetchall()
                }
                appliances = conn.execute("SELECT * FROM appliances").fetchall()

                for row in appliances:
                    app = dict(row)
                    zid = app["zone_id"]
                    zone = zones.get(zid, {})
                    watts = self._effective_watts(app["status"], app["rated_watts"], app["standby_watts"])
                    total_power_w += watts
                    zone_power[zid] = zone_power.get(zid, 0.0) + watts

                    if app["status"] == "ON":
                        active_count += 1
                    elif app["status"] == "STANDBY":
                        standby_count += 1
                        total_standby_w += watts

                    delta_kwh = 0.0
                    delta_saved_kwh = 0.0
                    new_op_sec = float(app["operating_seconds"])

                    if sim_running and elapsed_hours > 0:
                        if watts > 0:
                            delta_kwh = max(0.0, (watts * elapsed_hours) / 1000.0)
                            new_op_sec += elapsed_sec
                        elif (
                            app["status"] == "OFF"
                            and zone.get("occupancy", 0) == 0
                            and zone.get("grid_mode") == "POWER_SAVER"
                            and config.APPLIANCE_TYPES.get(app["appliance_type"], {}).get("auto_controllable", False)
                        ):
                            # Track electricity avoided while Power Saver keeps auto-controllable load OFF
                            delta_saved_kwh = max(0.0, (float(app["rated_watts"]) * elapsed_hours) / 1000.0)

                        new_cum_kwh = max(0.0, float(app["cumulative_kwh"]) + delta_kwh)
                        new_saved_kwh = max(0.0, float(app["saved_kwh"]) + delta_saved_kwh)

                        conn.execute(
                            """
                            UPDATE appliances
                            SET cumulative_kwh = ?, saved_kwh = ?, operating_seconds = ?, last_energy_update = ?
                            WHERE id = ?
                            """,
                            (new_cum_kwh, new_saved_kwh, new_op_sec, now_iso, app["id"]),
                        )

                    zone_energy_delta[zid] = zone_energy_delta.get(zid, 0.0) + delta_kwh
                    zone_saved_delta[zid] = zone_saved_delta.get(zid, 0.0) + delta_saved_kwh

                # Persist periodic time-series snapshot to energy_records (every 15s or forced)
                should_snapshot = force_record_snapshot or ((now_mono - self._last_db_record_mono) >= 15.0)
                if sim_running and should_snapshot:
                    self._last_db_record_mono = now_mono
                    for zid, z in zones.items():
                        zp = round(zone_power.get(zid, 0.0), 2)
                        zkwh = round(zone_energy_delta.get(zid, 0.0), 6)
                        zsaved = round(zone_saved_delta.get(zid, 0.0), 6)
                        zcost = round(zkwh * tariff, 4)
                        conn.execute(
                            """
                            INSERT INTO energy_records (
                                zone_id, appliance_id, power_watts, energy_kwh,
                                saved_kwh, cost_inr, occupancy, record_type, recorded_at
                            ) VALUES (?, NULL, ?, ?, ?, ?, ?, 'LIVE_SIMULATION', ?)
                            """,
                            (zid, zp, zkwh, zsaved, zcost, z["occupancy"], local_iso),
                        )

            sample = {
                "timestamp": db.local_now().strftime("%H:%M:%S"),
                "iso": local_iso,
                "total_power_w": round(total_power_w, 2),
                "standby_power_w": round(total_standby_w, 2),
                "active_appliances": active_count,
                "simulation_running": sim_running,
            }
            self._live_series.append(sample)
            return sample

    def get_live_snapshot(self) -> Dict:
        """Flush elapsed energy and return complete live energy telemetry."""
        with self._lock:
            self.tick()
            settings = db.get_all_settings()
            tariff = max(0.0, float(settings.get("electricity_tariff_inr", "8.0")))
            sim_running = settings.get("simulation_running", "true").lower() == "true"
            speed = float(settings.get("simulation_speed", "1.0"))
            today_prefix = db.local_now().strftime("%Y-%m-%d")

            with db.db_session() as conn:
                zones = [dict(r) for r in conn.execute("SELECT * FROM zones ORDER BY id").fetchall()]
                appliances = [dict(r) for r in conn.execute("SELECT * FROM appliances ORDER BY zone_id, id").fetchall()]
                hist_today = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(energy_kwh), 0.0) AS base_kwh,
                        COALESCE(SUM(saved_kwh), 0.0) AS base_saved_kwh
                    FROM energy_records
                    WHERE substr(recorded_at, 1, 10) = ? AND record_type = 'DEMO_BASELINE'
                    """,
                    (today_prefix,),
                ).fetchone()

            zone_map = {
                z["id"]: {
                    **z,
                    "power_watts": 0.0,
                    "standby_watts": 0.0,
                    "active_appliances": 0,
                    "total_appliances": 0,
                    "cumulative_kwh": 0.0,
                    "saved_kwh": 0.0,
                    "estimated_cost_inr": 0.0,
                }
                for z in zones
            }

            total_power_w = 0.0
            total_standby_w = 0.0
            live_kwh = 0.0
            live_saved_kwh = 0.0
            active_count = 0
            standby_count = 0

            enriched_appliances = []
            for app in appliances:
                watts = self._effective_watts(app["status"], app["rated_watts"], app["standby_watts"])
                cum_kwh = float(app["cumulative_kwh"])
                saved_kwh = float(app["saved_kwh"])
                cost_inr = cum_kwh * tariff

                total_power_w += watts
                live_kwh += cum_kwh
                live_saved_kwh += saved_kwh
                if app["status"] == "ON":
                    active_count += 1
                elif app["status"] == "STANDBY":
                    standby_count += 1
                    total_standby_w += watts

                zm = zone_map.get(app["zone_id"])
                if zm:
                    zm["power_watts"] += watts
                    if app["status"] == "STANDBY":
                        zm["standby_watts"] += watts
                    if app["status"] == "ON":
                        zm["active_appliances"] += 1
                    zm["total_appliances"] += 1
                    zm["cumulative_kwh"] += cum_kwh
                    zm["saved_kwh"] += saved_kwh
                    zm["estimated_cost_inr"] += cost_inr

                enriched_appliances.append(
                    {
                        **app,
                        "zone_name": zm["name"] if zm else "Unknown",
                        "current_watts": round(watts, 2),
                        "cumulative_kwh": round(cum_kwh, 6),
                        "saved_kwh": round(saved_kwh, 6),
                        "estimated_cost_inr": round(cost_inr, 4),
                        "operating_hours": round(float(app["operating_seconds"]) / 3600.0, 4),
                    }
                )

            for zm in zone_map.values():
                zm["power_watts"] = round(zm["power_watts"], 2)
                zm["standby_watts"] = round(zm["standby_watts"], 2)
                zm["cumulative_kwh"] = round(zm["cumulative_kwh"], 6)
                zm["saved_kwh"] = round(zm["saved_kwh"], 6)
                zm["estimated_cost_inr"] = round(zm["estimated_cost_inr"], 4)

            today_total_kwh = live_kwh + float(hist_today["base_kwh"])
            today_saved_kwh = live_saved_kwh + float(hist_today["base_saved_kwh"])

            return {
                "simulation_mode": True,
                "simulation_label": "SIMULATION MODE (Software-Estimated Telemetry)",
                "simulation_running": sim_running,
                "simulation_speed": speed,
                "tariff_inr": tariff,
                "total_zones": len(zones),
                "total_appliances": len(appliances),
                "active_appliances": active_count,
                "standby_appliances": standby_count,
                "total_power_watts": round(total_power_w, 2),
                "standby_power_watts": round(total_standby_w, 2),
                "live_session_kwh": round(live_kwh, 6),
                "live_session_cost_inr": round(live_kwh * tariff, 4),
                "today_energy_kwh": round(today_total_kwh, 4),
                "today_cost_inr": round(today_total_kwh * tariff, 2),
                "today_saved_kwh": round(today_saved_kwh, 4),
                "today_money_saved_inr": round(today_saved_kwh * tariff, 2),
                "live_series": list(self._live_series),
                "zones": list(zone_map.values()),
                "appliances": enriched_appliances,
            }

    def get_energy_analytics(
        self,
        zone_id: Optional[int] = None,
        appliance_type: Optional[str] = None,
        date_str: Optional[str] = None,
    ) -> Dict:
        """Compute hourly, daily, weekly, appliance-wise, wastage, and comparison analytics."""
        live = self.get_live_snapshot()
        tariff = live["tariff_inr"]
        now_local = db.local_now()
        target_date = date_str or now_local.strftime("%Y-%m-%d")

        with db.db_session() as conn:
            zone_filter_sql = " AND zone_id = ?" if zone_id else ""
            params_day = [target_date] + ([zone_id] if zone_id else [])

            hourly_rows = conn.execute(
                f"""
                SELECT substr(recorded_at, 12, 2) AS hr,
                       COALESCE(SUM(energy_kwh), 0.0) AS kwh,
                       COALESCE(SUM(saved_kwh), 0.0) AS saved_kwh,
                       COALESCE(AVG(power_watts), 0.0) AS avg_watts
                FROM energy_records
                WHERE substr(recorded_at, 1, 10) = ? {zone_filter_sql}
                GROUP BY hr
                ORDER BY hr
                """,
                params_day,
            ).fetchall()

            week_start = (now_local - timedelta(days=6)).strftime("%Y-%m-%d")
            params_week = [week_start] + ([zone_id] if zone_id else [])
            daily_rows = conn.execute(
                f"""
                SELECT substr(recorded_at, 1, 10) AS dt,
                       COALESCE(SUM(energy_kwh), 0.0) AS kwh,
                       COALESCE(SUM(saved_kwh), 0.0) AS saved_kwh,
                       COALESCE(SUM(cost_inr), 0.0) AS cost_inr
                FROM energy_records
                WHERE substr(recorded_at, 1, 10) >= ? {zone_filter_sql}
                GROUP BY dt
                ORDER BY dt
                """,
                params_week,
            ).fetchall()

            active_anomalies = conn.execute(
                """
                SELECT COALESCE(SUM(current_power_w), 0.0) AS waste_w,
                       COALESCE(SUM(estimated_wasted_kwh), 0.0) AS waste_kwh,
                       COALESCE(SUM(estimated_wasted_cost), 0.0) AS waste_cost
                FROM anomalies
                WHERE status = 'ACTIVE'
                """
            ).fetchone()

        # Hourly 00-23 series
        hourly_map = {r["hr"]: dict(r) for r in hourly_rows}
        hourly_series = []
        current_hr_str = f"{now_local.hour:02d}"
        for h in range(24):
            h_str = f"{h:02d}"
            row = hourly_map.get(h_str, {})
            kwh_val = float(row.get("kwh", 0.0))
            saved_val = float(row.get("saved_kwh", 0.0))
            # Add live session accumulation to current hour
            if h_str == current_hr_str and target_date == now_local.strftime("%Y-%m-%d"):
                if zone_id:
                    z_obj = next((z for z in live["zones"] if z["id"] == zone_id), None)
                    if z_obj:
                        kwh_val += z_obj["cumulative_kwh"]
                        saved_val += z_obj["saved_kwh"]
                else:
                    kwh_val += live["live_session_kwh"]
                    saved_val += sum(z["saved_kwh"] for z in live["zones"])
            hourly_series.append(
                {
                    "hour": f"{h_str}:00",
                    "energy_kwh": round(kwh_val, 4),
                    "saved_kwh": round(saved_val, 4),
                    "avg_watts": round(float(row.get("avg_watts", 0.0)), 1),
                }
            )

        # Daily / Weekly 7-day series
        daily_map = {r["dt"]: dict(r) for r in daily_rows}
        daily_series = []
        for offset in range(6, -1, -1):
            d_obj = now_local - timedelta(days=offset)
            d_key = d_obj.strftime("%Y-%m-%d")
            row = daily_map.get(d_key, {})
            kwh_val = float(row.get("kwh", 0.0))
            saved_val = float(row.get("saved_kwh", 0.0))
            if offset == 0:
                kwh_val += live["live_session_kwh"]
                saved_val += sum(z["saved_kwh"] for z in live["zones"])
            # Normal operation baseline = smart consumption + avoided energy
            normal_kwh = kwh_val + saved_val
            daily_series.append(
                {
                    "date": d_key,
                    "label": d_obj.strftime("%a %d"),
                    "smart_kwh": round(kwh_val, 3),
                    "normal_kwh": round(normal_kwh, 3),
                    "saved_kwh": round(saved_val, 3),
                    "cost_inr": round(kwh_val * tariff, 2),
                }
            )

        # Per-appliance intelligence (filtered optionally by zone_id & appliance_type)
        filtered_apps = [
            a
            for a in live["appliances"]
            if (zone_id is None or a["zone_id"] == zone_id)
            and (not appliance_type or a["appliance_type"] == appliance_type)
        ]

        zone_lookup = {z["id"]: z for z in live["zones"]}
        type_agg: Dict[str, Dict] = {}
        ranking_list = []

        total_filtered_kwh = sum(a["cumulative_kwh"] for a in filtered_apps) or 1e-9

        for a in filtered_apps:
            t = a["appliance_type"]
            if t not in type_agg:
                type_agg[t] = {
                    "appliance_type": t,
                    "count": 0,
                    "active_count": 0,
                    "current_watts": 0.0,
                    "total_kwh": 0.0,
                    "standby_kwh": 0.0,
                    "waste_watts": 0.0,
                    "cost_inr": 0.0,
                    "total_op_seconds": 0.0,
                }
            agg = type_agg[t]
            agg["count"] += 1
            if a["status"] == "ON":
                agg["active_count"] += 1
            agg["current_watts"] += a["current_watts"]
            agg["total_kwh"] += a["cumulative_kwh"]
            if a["status"] == "STANDBY":
                agg["standby_kwh"] += a["cumulative_kwh"]
                agg["waste_watts"] += a["current_watts"]
            z_occ = zone_lookup.get(a["zone_id"], {}).get("occupancy", 0)
            if a["status"] == "ON" and z_occ == 0 and t in ("Light", "Fan", "Air Conditioner", "Projector"):
                agg["waste_watts"] += a["current_watts"]
            agg["cost_inr"] += a["estimated_cost_inr"]
            agg["total_op_seconds"] += float(a["operating_seconds"])

            ranking_list.append(
                {
                    "appliance_id": a["id"],
                    "name": a["name"],
                    "appliance_type": t,
                    "zone_id": a["zone_id"],
                    "zone_name": a["zone_name"],
                    "status": a["status"],
                    "rated_watts": a["rated_watts"],
                    "current_watts": a["current_watts"],
                    "cumulative_kwh": round(a["cumulative_kwh"], 6),
                    "pct_of_total": round((a["cumulative_kwh"] / total_filtered_kwh) * 100.0, 1),
                    "estimated_cost_inr": round(a["estimated_cost_inr"], 4),
                    "operating_hours": round(float(a["operating_seconds"]) / 3600.0, 3),
                }
            )

        appliance_breakdown = []
        for t, agg in type_agg.items():
            cnt = max(1, agg["count"])
            appliance_breakdown.append(
                {
                    "appliance_type": t,
                    "count": agg["count"],
                    "active_count": agg["active_count"],
                    "current_watts": round(agg["current_watts"], 2),
                    "total_kwh": round(agg["total_kwh"], 6),
                    "pct_of_total": round((agg["total_kwh"] / total_filtered_kwh) * 100.0, 1),
                    "cost_inr": round(agg["cost_inr"], 4),
                    "avg_operating_hours": round((agg["total_op_seconds"] / cnt) / 3600.0, 3),
                    "standby_kwh": round(agg["standby_kwh"], 6),
                    "waste_watts": round(agg["waste_watts"], 2),
                }
            )

        appliance_breakdown.sort(key=lambda x: (-x["total_kwh"], -x["current_watts"]))
        ranking_list.sort(key=lambda x: (-x["cumulative_kwh"], -x["current_watts"]))

        # Wastage breakdown
        productive_watts = max(0.0, live["total_power_watts"] - float(active_anomalies["waste_w"]))
        wastage_summary = {
            "productive_watts": round(productive_watts, 2),
            "standby_watts": round(live["standby_power_watts"], 2),
            "unnecessary_active_watts": round(max(0.0, float(active_anomalies["waste_w"]) - live["standby_power_watts"]), 2),
            "total_waste_watts": round(float(active_anomalies["waste_w"]), 2),
            "estimated_daily_waste_kwh": round(float(active_anomalies["waste_kwh"]), 3),
            "estimated_daily_waste_cost_inr": round(float(active_anomalies["waste_cost"]), 2),
        }

        # Normal vs Smart comparison (weekly & today)
        weekly_smart_kwh = sum(d["smart_kwh"] for d in daily_series)
        weekly_normal_kwh = sum(d["normal_kwh"] for d in daily_series)
        weekly_saved_kwh = max(0.0, weekly_normal_kwh - weekly_smart_kwh)
        pct_reduction = round((weekly_saved_kwh / weekly_normal_kwh) * 100.0, 1) if weekly_normal_kwh > 0 else 0.0

        emission_factor = float(db.get_setting("emission_factor_kg_per_kwh", "0.82"))
        comparison = {
            "today": {
                "normal_kwh": round(live["today_energy_kwh"] + live["today_saved_kwh"], 3),
                "smart_kwh": round(live["today_energy_kwh"], 3),
                "saved_kwh": round(live["today_saved_kwh"], 3),
                "cost_saved_inr": round(live["today_money_saved_inr"], 2),
                "co2_avoided_kg": round(live["today_saved_kwh"] * emission_factor, 3),
                "reduction_pct": round(
                    (live["today_saved_kwh"] / max(1e-6, live["today_energy_kwh"] + live["today_saved_kwh"])) * 100.0,
                    1,
                ),
            },
            "weekly": {
                "normal_kwh": round(weekly_normal_kwh, 3),
                "smart_kwh": round(weekly_smart_kwh, 3),
                "saved_kwh": round(weekly_saved_kwh, 3),
                "cost_saved_inr": round(weekly_saved_kwh * tariff, 2),
                "co2_avoided_kg": round(weekly_saved_kwh * emission_factor, 3),
                "reduction_pct": pct_reduction,
            },
        }

        return {
            "simulation_mode": True,
            "date": target_date,
            "hourly": hourly_series,
            "daily_weekly": daily_series,
            "appliance_breakdown": appliance_breakdown,
            "most_consuming_appliances": ranking_list[:10],
            "wastage_analysis": wastage_summary,
            "comparison": comparison,
        }

    def get_energy_history(self, zone_id: Optional[int] = None, limit: int = 100) -> List[Dict]:
        """Return recent persisted energy records."""
        limit = max(1, min(500, int(limit)))
        with db.db_session() as conn:
            if zone_id:
                rows = conn.execute(
                    """
                    SELECT er.*, z.name AS zone_name
                    FROM energy_records er
                    JOIN zones z ON z.id = er.zone_id
                    WHERE er.zone_id = ?
                    ORDER BY er.recorded_at DESC, er.id DESC
                    LIMIT ?
                    """,
                    (zone_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT er.*, z.name AS zone_name
                    FROM energy_records er
                    JOIN zones z ON z.id = er.zone_id
                    ORDER BY er.recorded_at DESC, er.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def compute_what_if(
        self,
        lights_off_minutes: float = 5.0,
        fans_off_minutes: float = 10.0,
        ac_reduction_pct: float = 20.0,
        power_saver_unused: bool = True,
        vacancy_grace_minutes: Optional[float] = None,
        fan_hours_per_day: float = 6.0,
        lighting_policy: str = "auto_off",
        schedule_hours_per_day: float = 8.0,
        appliance_watts_scale: float = 1.0,
        save_history: bool = False,
    ) -> Dict:
        """Compute hypothetical projected daily/monthly savings without altering realized totals."""
        live = self.get_live_snapshot()
        tariff = live["tariff_inr"]
        emission_factor = float(db.get_setting("emission_factor_kg_per_kwh", "0.82"))

        scale = max(0.25, min(3.0, float(appliance_watts_scale)))
        grace_min = float(vacancy_grace_minutes if vacancy_grace_minutes is not None else lights_off_minutes)
        grace_min = max(0.5, min(60.0, grace_min))
        fan_hrs = max(0.5, min(24.0, float(fan_hours_per_day)))
        sched_hrs = max(1.0, min(24.0, float(schedule_hours_per_day)))
        l_policy = (lighting_policy or "auto_off").lower().strip()

        lights_watts = sum(a["rated_watts"] for a in live["appliances"] if a["appliance_type"] == "Light") * scale
        fans_watts = sum(a["rated_watts"] for a in live["appliances"] if a["appliance_type"] == "Fan") * scale
        ac_watts = sum(a["rated_watts"] for a in live["appliances"] if a["appliance_type"] == "Air Conditioner") * scale
        standby_watts = sum(a["standby_watts"] for a in live["appliances"] if a["standby_watts"] > 0) * scale

        # Baseline normal campus day: 10h schedule, 45m grace waste, 8h fans, 6h AC
        lights_factor = max(0.0, min(1.0, (45.0 - grace_min) / 45.0))
        if l_policy == "daylight_dim":
            lights_policy_bonus = 1.35
        elif l_policy == "manual":
            lights_policy_bonus = 0.50
        else:
            lights_policy_bonus = 1.0

        fans_grace_factor = max(0.0, min(1.0, (45.0 - float(fans_off_minutes)) / 45.0))
        fan_hours_saved = max(0.0, 8.0 - fan_hrs)
        sched_hours_saved = max(0.0, 10.0 - sched_hrs) * 0.35

        ac_factor = max(0.0, min(0.8, float(ac_reduction_pct) / 100.0))

        daily_lights_saved_kwh = ((lights_watts * (2.0 * lights_factor + sched_hours_saved)) * lights_policy_bonus) / 1000.0
        daily_fans_saved_kwh = (fans_watts * (2.0 * fans_grace_factor + fan_hours_saved)) / 1000.0
        daily_ac_saved_kwh = (ac_watts * (6.0 * ac_factor + sched_hours_saved * 0.5)) / 1000.0
        daily_standby_saved_kwh = ((standby_watts * 12.0) / 1000.0) if power_saver_unused else 0.0

        projected_daily_kwh = round(
            daily_lights_saved_kwh + daily_fans_saved_kwh + daily_ac_saved_kwh + daily_standby_saved_kwh,
            3,
        )
        projected_monthly_kwh = round(projected_daily_kwh * 30.0, 2)
        projected_monthly_cost = round(projected_monthly_kwh * tariff, 2)
        projected_monthly_co2 = round(projected_monthly_kwh * emission_factor, 2)

        baseline_daily_kwh = max(1.0, (live["today_energy_kwh"] + live["today_saved_kwh"]) * scale)
        projected_reduction_pct = min(85.0, round((projected_daily_kwh / baseline_daily_kwh) * 100.0, 1))

        if save_history:
            now_iso = db.utc_now_iso()
            with db.db_session() as conn:
                conn.execute(
                    """
                    INSERT INTO what_if_simulations (
                        vacancy_grace_minutes, fan_hours_per_day, lighting_policy,
                        schedule_hours_per_day, appliance_watts_scale,
                        projected_daily_kwh, projected_monthly_kwh,
                        projected_monthly_inr, projected_monthly_co2,
                        improvement_pct, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        grace_min,
                        fan_hrs,
                        l_policy,
                        sched_hrs,
                        scale,
                        projected_daily_kwh,
                        projected_monthly_kwh,
                        projected_monthly_cost,
                        projected_monthly_co2,
                        projected_reduction_pct,
                        now_iso,
                    ),
                )

        return {
            "is_hypothetical": True,
            "label": "PROJECTED SAVINGS (Not Actual Measured Savings)",
            "disclaimer": "WHAT-IF PROJECTION: Hypothetical projected savings based on policy inputs and simulated wattages — not actual measured savings.",
            "inputs": {
                "lights_off_minutes": lights_off_minutes,
                "fans_off_minutes": fans_off_minutes,
                "ac_reduction_pct": ac_reduction_pct,
                "power_saver_unused": power_saver_unused,
                "vacancy_grace_minutes": grace_min,
                "fan_hours_per_day": fan_hrs,
                "lighting_policy": l_policy,
                "schedule_hours_per_day": sched_hrs,
                "appliance_watts_scale": scale,
            },
            "breakdown_daily_kwh": {
                "lights": round(daily_lights_saved_kwh, 3),
                "fans": round(daily_fans_saved_kwh, 3),
                "air_conditioning": round(daily_ac_saved_kwh, 3),
                "standby_power_saver": round(daily_standby_saved_kwh, 3),
            },
            "projected_daily_kwh": projected_daily_kwh,
            "projected_daily_cost_inr": round(projected_daily_kwh * tariff, 2),
            "projected_monthly_kwh": projected_monthly_kwh,
            "projected_monthly_cost_inr": projected_monthly_cost,
            "projected_monthly_co2_kg": projected_monthly_co2,
            "projected_reduction_pct": projected_reduction_pct,
        }


energy_engine = EnergyEngine()
