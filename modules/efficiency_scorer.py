"""Documented 0-100 Classroom Energy Efficiency Scoring Engine."""

import time
from typing import Dict, List

import database as db
from modules import anomaly_detector, timetable_manager
from modules.energy_engine import energy_engine

_LAST_SCORE_LOG_MONO: float = 0.0


def compute_efficiency_scores(persist: bool = True) -> Dict:
    """Compute 0-100 efficiency score per classroom using actual observations and rules.

    Documented Formula:
        Score = 100 - (EmptyOpPenalty + WastagePenalty + LightingPenalty + SchedulePenalty + HistoricalPenalty)
    Max penalties:
        EmptyOpPenalty    (0-30): Active simulated load when occupancy == 0
        WastagePenalty    (0-25): Active anomaly count & standby phantom load
        LightingPenalty   (0-15): Unnecessary lights (empty room or sufficient daylight)
        SchedulePenalty   (0-15): Timetable non-compliance (e.g. free period/after-hours load)
        HistoricalPenalty (0-15): Load exceeding 7-day historical zone average
    """
    global _LAST_SCORE_LOG_MONO

    live = energy_engine.get_live_snapshot()
    anomalies = anomaly_detector.get_anomalies(status="ACTIVE")
    schedules = {s["zone_id"]: s for s in timetable_manager.evaluate_all_schedules()}
    now_iso = db.utc_now_iso()

    with db.db_session() as conn:
        hist_rows = conn.execute(
            """
            SELECT zone_id, COALESCE(AVG(power_watts), 0.0) AS avg_w
            FROM energy_records
            WHERE record_type = 'DEMO_BASELINE'
            GROUP BY zone_id
            """
        ).fetchall()
        cv_rows = conn.execute(
            """
            SELECT cv.*
            FROM cv_observations cv
            INNER JOIN (
                SELECT zone_id, MAX(id) AS max_id
                FROM cv_observations
                GROUP BY zone_id
            ) latest ON latest.max_id = cv.id
            """
        ).fetchall()
        score_history = [
            dict(r)
            for r in conn.execute(
                """
                SELECT es.*, z.name AS zone_name
                FROM efficiency_scores es
                JOIN zones z ON z.id = es.zone_id
                ORDER BY es.id DESC
                LIMIT 60
                """
            ).fetchall()
        ]

    hist_avg = {r["zone_id"]: float(r["avg_w"]) for r in hist_rows}
    latest_cv = {r["zone_id"]: dict(r) for r in cv_rows}
    apps_by_zone: Dict[int, List[Dict]] = {z["id"]: [] for z in live["zones"]}
    for a in live["appliances"]:
        apps_by_zone.setdefault(a["zone_id"], []).append(a)

    anomalies_by_zone: Dict[int, List[Dict]] = {}
    for an in anomalies:
        anomalies_by_zone.setdefault(an["zone_id"], []).append(an)

    classrooms: List[Dict] = []
    for z in live["zones"]:
        zid = z["id"]
        z_apps = apps_by_zone.get(zid, [])
        z_ans = anomalies_by_zone.get(zid, [])
        sched = schedules.get(zid, {})
        cv = latest_cv.get(zid, {})
        eff_occ = int(sched.get("effective_occupancy", z["occupancy"]))
        baseline_w = max(100.0, float(z["baseline_watts"]))

        # 1. Empty-room operation penalty (0 - 30)
        empty_on_w = (
            sum(a["current_watts"] for a in z_apps if a["status"] == "ON" and a["appliance_type"] != "Refrigerator")
            if eff_occ == 0
            else 0.0
        )
        empty_op_penalty = round(min(30.0, (empty_on_w / baseline_w) * 30.0), 1)

        # 2. Wastage & standby penalty (0 - 25)
        standby_w = sum(a["current_watts"] for a in z_apps if a["status"] == "STANDBY")
        wastage_penalty = round(min(25.0, len(z_ans) * 9.0 + (standby_w / 30.0) * 4.0), 1)

        # 3. Unnecessary lighting penalty (0 - 15)
        lights_on_empty = eff_occ == 0 and any(
            a["status"] == "ON" and a["appliance_type"] == "Light" for a in z_apps
        )
        cv_daylight_waste = cv.get("daylight_status") == "SUFFICIENT" and cv.get("light_status") == "ON"
        cv_empty_light = cv.get("total_people", eff_occ) == 0 and cv.get("light_status") == "ON"
        if lights_on_empty and cv_daylight_waste:
            lighting_penalty = 15.0
        elif lights_on_empty or cv_daylight_waste or cv_empty_light:
            lighting_penalty = 10.0
        else:
            lighting_penalty = 0.0

        # 4. Schedule compliance penalty (0 - 15)
        schedule_penalty = 15.0 if (sched and not sched.get("compliant", True)) else 0.0

        # 5. Historical energy deviation penalty (0 - 15)
        h_avg = hist_avg.get(zid, baseline_w)
        z_power = float(z["power_watts"])
        if h_avg > 50.0 and z_power > h_avg:
            historical_penalty = round(min(15.0, ((z_power - h_avg) / h_avg) * 15.0), 1)
        else:
            historical_penalty = 0.0

        total_penalty = empty_op_penalty + wastage_penalty + lighting_penalty + schedule_penalty + historical_penalty
        score = round(max(0.0, min(100.0, 100.0 - total_penalty)), 1)
        grade = "A" if score >= 85 else ("B" if score >= 70 else ("C" if score >= 50 else "D"))

        classrooms.append(
            {
                "zone_id": zid,
                "zone_name": z["name"],
                "code": z["code"],
                "building": z["building"],
                "score": score,
                "grade": grade,
                "penalties": {
                    "empty_operation": empty_op_penalty,
                    "wastage_standby": wastage_penalty,
                    "unnecessary_lighting": lighting_penalty,
                    "schedule_compliance": schedule_penalty,
                    "historical_excess": historical_penalty,
                },
                "active_anomalies": len(z_ans),
                "schedule_status": sched.get("schedule_status", "NO_SCHEDULE"),
                "current_power_watts": z_power,
            }
        )

    # Persist periodic score snapshots (every 30s or if table is empty)
    now_mono = time.monotonic()
    should_persist = persist and ((not score_history) or (now_mono - _LAST_SCORE_LOG_MONO >= 30.0))
    if should_persist and classrooms:
        _LAST_SCORE_LOG_MONO = now_mono
        with db.db_session() as conn:
            for c in classrooms:
                p = c["penalties"]
                conn.execute(
                    """
                    INSERT INTO efficiency_scores (
                        zone_id, score, empty_op_penalty, wastage_penalty,
                        lighting_penalty, schedule_penalty, historical_penalty, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        c["zone_id"],
                        c["score"],
                        p["empty_operation"],
                        p["wastage_standby"],
                        p["unnecessary_lighting"],
                        p["schedule_compliance"],
                        p["historical_excess"],
                        now_iso,
                    ),
                )

    classrooms_sorted = sorted(classrooms, key=lambda c: (-c["score"], c["zone_name"]))
    campus_avg = round(sum(c["score"] for c in classrooms) / max(1, len(classrooms)), 1)
    best = classrooms_sorted[0] if classrooms_sorted else None
    worst = classrooms_sorted[-1] if classrooms_sorted else None

    return {
        "formula_documentation": (
            "Score = 100 - (EmptyOpPenalty[0-30] + WastagePenalty[0-25] + "
            "LightingPenalty[0-15] + SchedulePenalty[0-15] + HistoricalPenalty[0-15])"
        ),
        "campus_average_score": campus_avg,
        "best_performing": best,
        "requires_improvement": worst,
        "classrooms": classrooms_sorted,
        "history": score_history,
    }
