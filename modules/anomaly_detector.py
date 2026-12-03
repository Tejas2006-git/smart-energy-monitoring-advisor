"""Rule-based energy waste and anomaly detection engine combining telemetry, CV, and timetable."""

from datetime import datetime, timezone
from typing import Dict, List, Optional

import database as db
from modules import timetable_manager
from modules.energy_engine import energy_engine


def _elapsed_seconds(iso_ts: Optional[str]) -> float:
    if not iso_ts:
        return 0.0
    try:
        dt = datetime.fromisoformat(iso_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
    except Exception:
        return 0.0


def analyze_anomalies() -> List[Dict]:
    """Evaluate all zones and appliances against deterministic energy-waste rules.

    Combines occupancy, vacancy duration, CV light/fan/daylight observations,
    classroom timetable status, simulated appliance states, and 7-day baselines.
    """
    live = energy_engine.get_live_snapshot()
    settings = db.get_all_settings()
    tariff = live["tariff_inr"]
    sched_start = int(float(settings.get("schedule_start_hour", "8")))
    sched_end = int(float(settings.get("schedule_end_hour", "18")))
    inactivity_min = float(settings.get("inactivity_minutes_threshold", "15"))
    local_hour = db.local_now().hour
    outside_schedule = local_hour < sched_start or local_hour >= sched_end
    now = db.utc_now_iso()

    zones = live["zones"]
    appliances = live["appliances"]
    schedules = {s["zone_id"]: s for s in timetable_manager.evaluate_all_schedules()}

    # Historical 7-day average power per zone & latest CV observations
    current_hr_str = f"{local_hour:02d}"
    with db.db_session() as conn:
        hist_rows = conn.execute(
            """
            SELECT zone_id, COALESCE(AVG(power_watts), 0.0) AS avg_w
            FROM energy_records
            WHERE substr(recorded_at, 12, 2) = ? AND record_type = 'DEMO_BASELINE'
            GROUP BY zone_id
            """,
            (current_hr_str,),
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
    hist_avg_by_zone = {r["zone_id"]: float(r["avg_w"]) for r in hist_rows}
    latest_cv_by_zone = {r["zone_id"]: dict(r) for r in cv_rows}

    apps_by_zone: Dict[int, List[Dict]] = {z["id"]: [] for z in zones}
    for app in appliances:
        apps_by_zone.setdefault(app["zone_id"], []).append(app)

    detected: Dict[str, Dict] = {}

    for z in zones:
        zid = z["id"]
        zname = z["name"]
        occ = int(z["occupancy"])
        z_apps = apps_by_zone.get(zid, [])

        # 1, 3, 4. Empty room with lights, fans, AC, or projector ON
        empty_on_lights = [a for a in z_apps if a["status"] == "ON" and a["appliance_type"] == "Light"]
        empty_on_fans = [a for a in z_apps if a["status"] == "ON" and a["appliance_type"] == "Fan"]
        empty_on_heavy = [
            a for a in z_apps if a["status"] == "ON" and a["appliance_type"] in ("Air Conditioner", "Projector")
        ]

        if occ == 0:
            wasted_on_apps = empty_on_lights + empty_on_fans + empty_on_heavy
            if wasted_on_apps:
                total_waste_w = sum(a["current_watts"] for a in wasted_on_apps)
                # Estimate 2 hours of potential waste if unaddressed
                est_kwh = round((total_waste_w * 2.0) / 1000.0, 4)
                est_cost = round(est_kwh * tariff, 2)

                parts = []
                if empty_on_lights:
                    parts.append(f"{len(empty_on_lights)} light(s)")
                if empty_on_fans:
                    parts.append(f"{len(empty_on_fans)} fan(s)")
                if empty_on_heavy:
                    parts.append(f"{len(empty_on_heavy)} HVAC/AV unit(s)")
                items_str = ", ".join(parts)

                if empty_on_heavy and total_waste_w >= 1000:
                    severity = "CRITICAL"
                elif total_waste_w >= 200 or (empty_on_lights and empty_on_fans):
                    severity = "HIGH"
                else:
                    severity = "MEDIUM"

                if empty_on_lights and not empty_on_fans and not empty_on_heavy:
                    atype = "UNNECESSARY_LIGHTING"
                elif empty_on_fans and not empty_on_lights and not empty_on_heavy:
                    atype = "EMPTY_ROOM_FANS"
                else:
                    atype = "OCCUPIED_ZERO_ACTIVE"

                key = f"empty_active_{zid}"
                detected[key] = {
                    "anomaly_key": key,
                    "anomaly_type": atype,
                    "zone_id": zid,
                    "zone_name": zname,
                    "appliance_id": wasted_on_apps[0]["id"],
                    "appliance_name": ", ".join(a["name"] for a in wasted_on_apps[:3]),
                    "current_power_w": round(total_waste_w, 2),
                    "estimated_wasted_kwh": est_kwh,
                    "estimated_wasted_cost": est_cost,
                    "severity": severity,
                    "description": (
                        f"ENERGY WASTE DETECTED: {zname} has zero occupants, but {items_str} "
                        f"are still consuming an estimated {total_waste_w:.0f} W."
                    ),
                    "recommended_action": (
                        f"Switch OFF {items_str} in {zname} or enable AUTO Power Saver mode to save {total_waste_w:.0f} W."
                    ),
                }

        # 2. Computers consuming power during extended inactivity / empty zone
        inactive_pcs = [
            a
            for a in z_apps
            if a["appliance_type"] == "Computer"
            and a["status"] == "ON"
            and (occ == 0 or (a["operating_hours"] * 60.0 >= inactivity_min and occ < 2))
        ]
        if inactive_pcs:
            pc_w = sum(a["current_watts"] for a in inactive_pcs)
            est_kwh = round((pc_w * 2.0) / 1000.0, 4)
            key = f"pc_inactivity_{zid}"
            detected[key] = {
                "anomaly_key": key,
                "anomaly_type": "COMPUTER_INACTIVITY",
                "zone_id": zid,
                "zone_name": zname,
                "appliance_id": inactive_pcs[0]["id"],
                "appliance_name": ", ".join(a["name"] for a in inactive_pcs),
                "current_power_w": round(pc_w, 2),
                "estimated_wasted_kwh": est_kwh,
                "estimated_wasted_cost": round(est_kwh * tariff, 2),
                "severity": "HIGH" if pc_w >= 300 else "MEDIUM",
                "description": (
                    f"COMPUTER INACTIVITY: {len(inactive_pcs)} workstation cluster(s) in {zname} "
                    f"are consuming an estimated {pc_w:.0f} W during low/zero occupancy."
                ),
                "recommended_action": f"Put idle computers in {zname} into sleep or power-off state.",
            }

        # 5. Standby power waste
        standby_apps = [a for a in z_apps if a["status"] == "STANDBY" and a["current_watts"] > 0]
        if standby_apps:
            sb_w = sum(a["current_watts"] for a in standby_apps)
            est_kwh = round((sb_w * 8.0) / 1000.0, 4)  # 8h standby window
            key = f"standby_waste_{zid}"
            detected[key] = {
                "anomaly_key": key,
                "anomaly_type": "STANDBY_WASTE",
                "zone_id": zid,
                "zone_name": zname,
                "appliance_id": standby_apps[0]["id"],
                "appliance_name": ", ".join(a["name"] for a in standby_apps),
                "current_power_w": round(sb_w, 2),
                "estimated_wasted_kwh": est_kwh,
                "estimated_wasted_cost": round(est_kwh * tariff, 2),
                "severity": "MEDIUM" if sb_w >= 25 else "LOW",
                "description": (
                    f"STANDBY WASTE: {zname} equipment ({', '.join(a['name'] for a in standby_apps)}) "
                    f"is consuming {sb_w:.0f} W of configured standby power despite being inactive."
                ),
                "recommended_action": f"Switch standby devices in {zname} completely OFF to eliminate phantom load.",
            }

        # 6. Unexpected power consumption spike vs zone baseline
        z_power = float(z["power_watts"])
        baseline_w = max(100.0, float(z["baseline_watts"]))
        if z_power > baseline_w * 1.35:
            excess_w = z_power - baseline_w
            est_kwh = round((excess_w * 1.5) / 1000.0, 4)
            key = f"power_spike_{zid}"
            detected[key] = {
                "anomaly_key": key,
                "anomaly_type": "UNEXPECTED_POWER_SPIKE",
                "zone_id": zid,
                "zone_name": zname,
                "appliance_id": None,
                "appliance_name": f"{zname} Total Load",
                "current_power_w": round(z_power, 2),
                "estimated_wasted_kwh": est_kwh,
                "estimated_wasted_cost": round(est_kwh * tariff, 2),
                "severity": "CRITICAL" if z_power > baseline_w * 1.75 else "HIGH",
                "description": (
                    f"POWER SPIKE: {zname} simulated demand ({z_power:.0f} W) exceeds its configured "
                    f"baseline ({baseline_w:.0f} W) by {((z_power / baseline_w) - 1) * 100:.0f}%."
                ),
                "recommended_action": f"Inspect high-wattage loads (AC/Projector) in {zname} and shed non-essential demand.",
            }

        # 7. After-hours operation
        non_continuous_on = [
            a
            for a in z_apps
            if a["status"] == "ON" and a["appliance_type"] not in ("Refrigerator",)
        ]
        if outside_schedule and non_continuous_on and occ == 0:
            ah_w = sum(a["current_watts"] for a in non_continuous_on)
            est_kwh = round((ah_w * 3.0) / 1000.0, 4)
            key = f"after_hours_{zid}"
            detected[key] = {
                "anomaly_key": key,
                "anomaly_type": "AFTER_HOURS_OPERATION",
                "zone_id": zid,
                "zone_name": zname,
                "appliance_id": non_continuous_on[0]["id"],
                "appliance_name": ", ".join(a["name"] for a in non_continuous_on[:3]),
                "current_power_w": round(ah_w, 2),
                "estimated_wasted_kwh": est_kwh,
                "estimated_wasted_cost": round(est_kwh * tariff, 2),
                "severity": "HIGH",
                "description": (
                    f"SCHEDULE VIOLATION: {len(non_continuous_on)} appliance(s) in {zname} ({ah_w:.0f} W) "
                    f"are operating outside campus hours ({sched_start:02d}:00–{sched_end:02d}:00) with 0 occupants."
                ),
                "recommended_action": f"Activate after-hours shutdown schedule for {zname}.",
            }

        # 8. Unusual consumption compared to 7-day historical average
        hist_w = hist_avg_by_zone.get(zid, 0.0)
        if hist_w >= 80.0 and z_power > hist_w * 1.65 and z_power > baseline_w * 0.5 and f"power_spike_{zid}" not in detected:
            excess_w = z_power - hist_w
            est_kwh = round((excess_w * 2.0) / 1000.0, 4)
            key = f"historical_dev_{zid}"
            detected[key] = {
                "anomaly_key": key,
                "anomaly_type": "HISTORICAL_DEVIATION",
                "zone_id": zid,
                "zone_name": zname,
                "appliance_id": None,
                "appliance_name": f"{zname} Load Profile",
                "current_power_w": round(z_power, 2),
                "estimated_wasted_kwh": est_kwh,
                "estimated_wasted_cost": round(est_kwh * tariff, 2),
                "severity": "MEDIUM",
                "description": (
                    f"HISTORICAL ANOMALY: {zname} is consuming {z_power:.0f} W vs its 7-day "
                    f"historical average of {hist_w:.0f} W for this hour."
                ),
                "recommended_action": f"Review active equipment in {zname} against expected occupancy.",
            }

        # 9. CV Visual Light / Fan Empty-Room & Daylight Intelligence
        cv = latest_cv_by_zone.get(zid)
        vacant_sec = _elapsed_seconds(z.get("vacancy_started_at")) if occ == 0 else 0.0
        if cv:
            if int(cv.get("total_people", 0)) == 0 and (
                cv.get("light_status") == "ON" or cv.get("fan_status") == "ROTATING"
            ):
                vis_items = []
                est_vis_w = 0.0
                if cv.get("light_status") == "ON":
                    vis_items.append("visible light(s) ON")
                    est_vis_w += sum(a["rated_watts"] for a in z_apps if a["appliance_type"] == "Light") or 80.0
                if cv.get("fan_status") == "ROTATING":
                    vis_items.append("ceiling fan(s) ROTATING")
                    est_vis_w += sum(a["rated_watts"] for a in z_apps if a["appliance_type"] == "Fan") or 75.0
                est_kwh = round((est_vis_w * max(0.25, vacant_sec / 3600.0 if vacant_sec > 0 else 1.0)) / 1000.0, 4)
                key = f"cv_empty_visual_{zid}"
                dur_min = round(vacant_sec / 60.0, 1)
                detected[key] = {
                    "anomaly_key": key,
                    "anomaly_type": "CV_EMPTY_VISUAL_WASTE",
                    "zone_id": zid,
                    "zone_name": zname,
                    "appliance_id": None,
                    "appliance_name": ", ".join(vis_items),
                    "current_power_w": round(est_vis_w, 2),
                    "estimated_wasted_kwh": est_kwh,
                    "estimated_wasted_cost": round(est_kwh * tariff, 2),
                    "duration_seconds": vacant_sec,
                    "severity": "HIGH" if vacant_sec >= 300 else "MEDIUM",
                    "description": (
                        f"CV VISUAL WASTE: {zname} has 0 detected people (vacant {dur_min:.1f} min), "
                        f"while {' and '.join(vis_items)} (Visual Estimate — simulated wattage {est_vis_w:.0f} W)."
                    ),
                    "recommended_action": f"Verify {zname} visually and switch OFF idle lights/fans.",
                }

            if cv.get("daylight_status") == "SUFFICIENT" and cv.get("light_status") == "ON":
                light_w = sum(a["rated_watts"] for a in z_apps if a["appliance_type"] == "Light") or 80.0
                est_kwh = round((light_w * 2.0) / 1000.0, 4)
                key = f"daylight_waste_{zid}"
                detected[key] = {
                    "anomaly_key": key,
                    "anomaly_type": "DAYLIGHT_LIGHTING_WASTE",
                    "zone_id": zid,
                    "zone_name": zname,
                    "appliance_id": None,
                    "appliance_name": "Artificial Lighting vs Daylight",
                    "current_power_w": round(light_w, 2),
                    "estimated_wasted_kwh": est_kwh,
                    "estimated_wasted_cost": round(est_kwh * tariff, 2),
                    "duration_seconds": 0.0,
                    "severity": "LOW",
                    "description": (
                        f"DAYLIGHT OPPORTUNITY: {zname} window brightness ({cv.get('daylight_brightness', 0):.0f}/255) "
                        f"appears SUFFICIENT while visible light(s) appear ON."
                    ),
                    "recommended_action": f"Switch OFF or dim artificial lights in {zname} to utilize natural daylight.",
                }

        # 10. Timetable-based Intelligence alerts
        sched = schedules.get(zid)
        if sched and not sched.get("compliant", True) and sched.get("alert_type"):
            key = f"timetable_{sched['alert_type'].lower()}_{zid}"
            w_val = float(sched.get("active_watts", 0.0))
            est_kwh = round((w_val * 1.0) / 1000.0, 4)
            detected[key] = {
                "anomaly_key": key,
                "anomaly_type": sched["alert_type"],
                "zone_id": zid,
                "zone_name": zname,
                "appliance_id": None,
                "appliance_name": f"Schedule ({sched['schedule_status']})",
                "current_power_w": round(w_val, 2),
                "estimated_wasted_kwh": est_kwh,
                "estimated_wasted_cost": round(est_kwh * tariff, 2),
                "duration_seconds": vacant_sec,
                "severity": "HIGH" if w_val >= 200 else "MEDIUM",
                "description": sched["alert_message"],
                "recommended_action": (
                    f"Confirm class attendance or activate Power Saver in {zname}."
                    if sched["alert_type"] == "SCHEDULE_EMPTY_CLASS"
                    else f"Turn OFF appliances in {zname} during {sched['schedule_status'].replace('_', ' ')}."
                ),
            }

    # Synchronize detected anomalies with SQLite cleanly
    with db.db_session() as conn:
        existing_active = conn.execute(
            "SELECT * FROM anomalies WHERE status = 'ACTIVE'"
        ).fetchall()
        existing_by_key = {r["anomaly_key"]: dict(r) for r in existing_active}

        # Resolve cleared anomalies
        for key, row in existing_by_key.items():
            if key not in detected:
                conn.execute(
                    "UPDATE anomalies SET status = 'RESOLVED', resolved_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                conn.execute(
                    """
                    INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                    VALUES (?, ?, 'ANOMALY_RESOLVED', 'INFO', ?, ?)
                    """,
                    (row["zone_id"], row["appliance_id"], f"Resolved anomaly in zone #{row['zone_id']}: {row['anomaly_type']}.", now),
                )

        # Insert or update active anomalies
        for key, item in detected.items():
            dur_sec = float(item.get("duration_seconds", 0.0))
            if key in existing_by_key:
                # Compute continuous duration since detection if not explicitly provided
                if dur_sec <= 0.0:
                    dur_sec = _elapsed_seconds(existing_by_key[key].get("detected_at"))
                conn.execute(
                    """
                    UPDATE anomalies
                    SET current_power_w = ?, estimated_wasted_kwh = ?, estimated_wasted_cost = ?,
                        severity = ?, description = ?, recommended_action = ?, duration_seconds = ?
                    WHERE id = ?
                    """,
                    (
                        item["current_power_w"],
                        item["estimated_wasted_kwh"],
                        item["estimated_wasted_cost"],
                        item["severity"],
                        item["description"],
                        item["recommended_action"],
                        round(dur_sec, 1),
                        existing_by_key[key]["id"],
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO anomalies (
                        anomaly_key, anomaly_type, zone_id, appliance_id,
                        current_power_w, estimated_wasted_kwh, estimated_wasted_cost,
                        severity, description, recommended_action, status, duration_seconds, detected_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?)
                    """,
                    (
                        item["anomaly_key"],
                        item["anomaly_type"],
                        item["zone_id"],
                        item["appliance_id"],
                        item["current_power_w"],
                        item["estimated_wasted_kwh"],
                        item["estimated_wasted_cost"],
                        item["severity"],
                        item["description"],
                        item["recommended_action"],
                        round(dur_sec, 1),
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
                    VALUES (?, ?, 'ANOMALY_DETECTED', ?, ?, ?)
                    """,
                    (item["zone_id"], item["appliance_id"], item["severity"], item["description"], now),
                )

    return get_anomalies(status="ACTIVE")


def get_anomalies(
    status: str = "ACTIVE",
    zone_id: Optional[int] = None,
    building: Optional[str] = None,
    severity: Optional[str] = None,
    date_str: Optional[str] = None,
) -> List[Dict]:
    """Retrieve anomalies joined with zone and appliance names, with optional Command Centre filters."""
    where = ["1=1"]
    params: List = []
    if status and status != "ALL":
        where.append("an.status = ?")
        params.append(status.upper())
    if zone_id:
        where.append("an.zone_id = ?")
        params.append(int(zone_id))
    if building:
        where.append("z.building = ?")
        params.append(building)
    if severity:
        where.append("an.severity = ?")
        params.append(severity.upper())
    if date_str:
        where.append("substr(an.detected_at, 1, 10) = ?")
        params.append(date_str)

    sql = f"""
        SELECT an.*, z.name AS zone_name, z.building AS building, z.occupancy AS zone_occupancy,
               z.occupancy_mode AS zone_occupancy_mode, a.name AS appliance_name
        FROM anomalies an
        JOIN zones z ON z.id = an.zone_id
        LEFT JOIN appliances a ON a.id = an.appliance_id
        WHERE {' AND '.join(where)}
        ORDER BY
            CASE an.severity
                WHEN 'CRITICAL' THEN 1
                WHEN 'HIGH' THEN 2
                WHEN 'MEDIUM' THEN 3
                ELSE 4
            END,
            an.detected_at DESC
        LIMIT 120
    """
    with db.db_session() as conn:
        rows = conn.execute(sql, params).fetchall()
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
    cv_by_zone = {r["zone_id"]: dict(r) for r in cv_rows}

    enriched: List[Dict] = []
    for r in rows:
        d = dict(r)
        cv = cv_by_zone.get(d["zone_id"])
        dur_min = round(float(d.get("duration_seconds") or 0.0) / 60.0, 1)
        occ_cnt = int(d.get("zone_occupancy") or 0)
        occ_src = d.get("zone_occupancy_mode") or "MANUAL"

        obs_parts = [f"Occupancy ({occ_src}): {occ_cnt} person(s)"]
        if cv:
            obs_parts.append(f"Visual Light Est.: {cv.get('light_status', 'UNCERTAIN')} ({int(float(cv.get('light_confidence') or 0)*100)}%)")
            obs_parts.append(f"Fan Motion Est.: {cv.get('fan_status', 'UNCERTAIN')}")
            obs_parts.append(f"Daylight Est.: {cv.get('daylight_status', 'UNCERTAIN')}")

        atype = d.get("anomaly_type", "")
        conf_pct = 90 if occ_src == "WEBCAM_YOLO" and cv else (82 if d["severity"] in ("HIGH", "CRITICAL") else 74)
        if atype == "DAYLIGHT_LIGHTING_WASTE":
            conf_pct = int(round(float(cv.get("daylight_confidence") or 0.72) * 100)) if cv else 70

        d["evidence"] = {
            "observed": f"[OBSERVED] {' · '.join(obs_parts)}",
            "inferred": f"[ESTIMATED] Possible energy wastage in {d['zone_name']} ({atype.replace('_', ' ').title()}) over {dur_min:.1f} min.",
            "simulated_basis": f"[SIMULATED] Configured load {d['current_power_w']:.0f} W -> est. {d['estimated_wasted_kwh']:.4f} kWh (₹{d['estimated_wasted_cost']:.2f}) wasted.",
            "confidence_pct": conf_pct,
            "why_generated": d["description"],
            "confirmation_needed": "A physical smart meter or circuit relay sensor would confirm exact electrical current draw.",
        }
        enriched.append(d)
    return enriched
