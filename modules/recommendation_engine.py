"""Rule-based AI Energy Saving Advisor and data-grounded Q&A assistant."""

from typing import Dict, List, Optional

import requests

import database as db
from modules import anomaly_detector, carbon_calculator
from modules.energy_engine import energy_engine


def generate_recommendations() -> List[Dict]:
    """Analyze live simulation state, anomalies, occupancy, and history to generate
    concrete, actionable saving recommendations across all 6 advisor categories.
    """
    live = energy_engine.get_live_snapshot()
    anomalies = anomaly_detector.analyze_anomalies()
    analytics = energy_engine.get_energy_analytics()
    settings = db.get_all_settings()
    tariff = live["tariff_inr"]
    sched_start = int(float(settings.get("schedule_start_hour", "8")))
    sched_end = int(float(settings.get("schedule_end_hour", "18")))
    local_hour = db.local_now().hour
    now = db.utc_now_iso()

    zones = live["zones"]
    appliances = live["appliances"]
    apps_by_zone: Dict[int, List[Dict]] = {z["id"]: [] for z in zones}
    for a in appliances:
        apps_by_zone.setdefault(a["zone_id"], []).append(a)

    recs: List[Dict] = []

    # 1. Immediate Savings from empty rooms with active lights/fans/AC/projector
    for z in zones:
        zid = z["id"]
        zname = z["name"]
        z_apps = apps_by_zone.get(zid, [])
        if z["occupancy"] == 0:
            wasted = [
                a
                for a in z_apps
                if a["status"] == "ON"
                and a["appliance_type"] in ("Light", "Fan", "Air Conditioner", "Projector")
            ]
            if wasted:
                save_w = sum(a["current_watts"] for a in wasted)
                save_kwh_day = round((save_w * 4.0) / 1000.0, 3)
                save_cost = round(save_kwh_day * tariff, 2)
                lights_n = sum(1 for a in wasted if a["appliance_type"] == "Light")
                fans_n = sum(1 for a in wasted if a["appliance_type"] == "Fan")
                other_n = len(wasted) - lights_n - fans_n
                desc_items = []
                if lights_n:
                    desc_items.append(f"{lights_n} light(s)")
                if fans_n:
                    desc_items.append(f"{fans_n} fan(s)")
                if other_n:
                    desc_items.append(f"{other_n} HVAC/AV unit(s)")
                items_txt = " and ".join(desc_items)

                recs.append(
                    {
                        "rec_key": f"imm_empty_{zid}",
                        "category": "Immediate Savings",
                        "title": f"Turn OFF idle loads in {zname}",
                        "reason": f"{zname} is empty (0 occupants), yet {items_txt} remain ON.",
                        "zone_id": zid,
                        "zone_name": zname,
                        "appliance_id": wasted[0]["id"],
                        "appliance_name": ", ".join(a["name"] for a in wasted[:3]),
                        "suggested_action": (
                            f"Switching OFF {items_txt} in {zname} saves an estimated {save_w:.0f} W immediately."
                        ),
                        "estimated_power_savings_w": round(save_w, 2),
                        "estimated_kwh_savings": save_kwh_day,
                        "estimated_cost_savings": save_cost,
                        "priority": "CRITICAL" if save_w >= 1000 else "HIGH",
                    }
                )

    # 2. Standby Waste elimination
    for z in zones:
        zid = z["id"]
        zname = z["name"]
        sb_apps = [a for a in apps_by_zone.get(zid, []) if a["status"] == "STANDBY" and a["current_watts"] > 0]
        if sb_apps:
            sb_w = sum(a["current_watts"] for a in sb_apps)
            save_kwh = round((sb_w * 10.0) / 1000.0, 3)
            recs.append(
                {
                    "rec_key": f"standby_{zid}",
                    "category": "Standby Waste",
                    "title": f"Eliminate phantom standby load in {zname}",
                    "reason": (
                        f"{len(sb_apps)} device(s) in {zname} ({', '.join(a['name'] for a in sb_apps)}) "
                        f"are drawing {sb_w:.0f} W in STANDBY."
                    ),
                    "zone_id": zid,
                    "zone_name": zname,
                    "appliance_id": sb_apps[0]["id"],
                    "appliance_name": ", ".join(a["name"] for a in sb_apps),
                    "suggested_action": f"Power down standby equipment in {zname} completely to save {sb_w:.0f} W continuously.",
                    "estimated_power_savings_w": round(sb_w, 2),
                    "estimated_kwh_savings": save_kwh,
                    "estimated_cost_savings": round(save_kwh * tariff, 2),
                    "priority": "MEDIUM",
                }
            )

    # 3. Occupancy Optimization (Power Saver mode for unoccupied rooms not yet in POWER_SAVER)
    for z in zones:
        if z["occupancy"] == 0 and z["grid_mode"] != "POWER_SAVER":
            z_apps = apps_by_zone.get(z["id"], [])
            potential_w = sum(a["current_watts"] for a in z_apps if a["status"] != "OFF")
            if potential_w > 0:
                save_kwh = round((potential_w * 3.0) / 1000.0, 3)
                recs.append(
                    {
                        "rec_key": f"occ_opt_{z['id']}",
                        "category": "Occupancy Optimization",
                        "title": f"Activate Power Saver in {z['name']}",
                        "reason": f"{z['name']} currently has 0 occupants and Grid Mode is {z['grid_mode']}.",
                        "zone_id": z["id"],
                        "zone_name": z["name"],
                        "appliance_id": None,
                        "appliance_name": "Zone Automation",
                        "suggested_action": f"Transition {z['name']} to POWER_SAVER mode to shed {potential_w:.0f} W.",
                        "estimated_power_savings_w": round(potential_w, 2),
                        "estimated_kwh_savings": save_kwh,
                        "estimated_cost_savings": round(save_kwh * tariff, 2),
                        "priority": "HIGH",
                    }
                )

    # 4. High Consumption (AC optimization & historical comparison)
    ac_on = [a for a in appliances if a["appliance_type"] == "Air Conditioner" and a["status"] == "ON"]
    for ac in ac_on:
        z_obj = next((z for z in zones if z["id"] == ac["zone_id"]), {})
        occ = int(z_obj.get("occupancy", 0))
        cap = max(1, int(z_obj.get("capacity", 40)))
        util = occ / cap
        # Recommend setpoint/duty optimization (~20% savings)
        save_w = round(ac["rated_watts"] * (0.35 if util < 0.35 else 0.20), 2)
        save_kwh = round((save_w * 4.0) / 1000.0, 3)
        recs.append(
            {
                "rec_key": f"high_ac_{ac['id']}",
                "category": "High Consumption",
                "title": f"Optimize {ac['name']} runtime in {ac['zone_name']}",
                "reason": (
                    f"{ac['name']} draws {ac['rated_watts']:.0f} W while room utilization is "
                    f"{util * 100:.0f}% ({occ}/{cap} seats)."
                ),
                "zone_id": ac["zone_id"],
                "zone_name": ac["zone_name"],
                "appliance_id": ac["id"],
                "appliance_name": ac["name"],
                "suggested_action": (
                    f"Raise cooling setpoint by 2°C or schedule 15-min compressor cycling to save ~{save_w:.0f} W."
                ),
                "estimated_power_savings_w": save_w,
                "estimated_kwh_savings": save_kwh,
                "estimated_cost_savings": round(save_kwh * tariff, 2),
                "priority": "HIGH" if occ == 0 or util < 0.3 else "MEDIUM",
            }
        )

    # Historical comparison recommendation
    with db.db_session() as conn:
        avg_rows = conn.execute(
            """
            SELECT zone_id, COALESCE(AVG(power_watts), 0.0) AS avg_w
            FROM energy_records
            WHERE record_type = 'DEMO_BASELINE'
            GROUP BY zone_id
            """
        ).fetchall()
    avg_by_zone = {r["zone_id"]: float(r["avg_w"]) for r in avg_rows}

    for z in zones:
        hist_w = avg_by_zone.get(z["id"], 0.0)
        if hist_w > 50 and z["power_watts"] > hist_w * 1.25:
            diff_w = round(z["power_watts"] - hist_w, 2)
            save_kwh = round((diff_w * 3.0) / 1000.0, 3)
            recs.append(
                {
                    "rec_key": f"hist_high_{z['id']}",
                    "category": "High Consumption",
                    "title": f"{z['name']} exceeds 7-day average load",
                    "reason": (
                        f"Current simulated draw ({z['power_watts']:.0f} W) is "
                        f"{((z['power_watts'] / hist_w) - 1) * 100:.0f}% above its 7-day average ({hist_w:.0f} W)."
                    ),
                    "zone_id": z["id"],
                    "zone_name": z["name"],
                    "appliance_id": None,
                    "appliance_name": "Zone Load Profile",
                    "suggested_action": f"Audit active appliances in {z['name']} and trim non-essential devices.",
                    "estimated_power_savings_w": diff_w,
                    "estimated_kwh_savings": save_kwh,
                    "estimated_cost_savings": round(save_kwh * tariff, 2),
                    "priority": "HIGH",
                }
            )

    # 5. Scheduling Improvements
    grace_sec = int(float(settings.get("vacancy_grace_seconds", "30")))
    if local_hour < sched_start or local_hour >= sched_end:
        active_non_fridge = [
            a for a in appliances if a["status"] == "ON" and a["appliance_type"] != "Refrigerator"
        ]
        if active_non_fridge:
            ah_w = sum(a["current_watts"] for a in active_non_fridge)
            save_kwh = round((ah_w * 4.0) / 1000.0, 3)
            recs.append(
                {
                    "rec_key": "sched_after_hours",
                    "category": "Scheduling Improvements",
                    "title": "Enforce after-hours automated campus cutoff",
                    "reason": (
                        f"{len(active_non_fridge)} appliance(s) ({ah_w:.0f} W) remain active outside "
                        f"configured hours ({sched_start:02d}:00–{sched_end:02d}:00)."
                    ),
                    "zone_id": active_non_fridge[0]["zone_id"],
                    "zone_name": "Campus-Wide",
                    "appliance_id": None,
                    "appliance_name": "Schedule Policy",
                    "suggested_action": "Enable automated after-hours shutdown for unoccupied rooms.",
                    "estimated_power_savings_w": round(ah_w, 2),
                    "estimated_kwh_savings": save_kwh,
                    "estimated_cost_savings": round(save_kwh * tariff, 2),
                    "priority": "HIGH",
                }
            )
    elif grace_sec > 60:
        recs.append(
            {
                "rec_key": "sched_grace_opt",
                "category": "Scheduling Improvements",
                "title": "Tighten vacancy grace period from 60s+ to 30s",
                "reason": f"Current vacancy grace timer is {grace_sec}s; shortening to 30s cuts transition drift.",
                "zone_id": None,
                "zone_name": "Campus Automation",
                "appliance_id": None,
                "appliance_name": "Vacancy Timer",
                "suggested_action": "Set Vacancy Grace Period to 30 seconds in Automation Center.",
                "estimated_power_savings_w": 120.0,
                "estimated_kwh_savings": 0.48,
                "estimated_cost_savings": round(0.48 * tariff, 2),
                "priority": "LOW",
            }
        )

    # 5b. CV-Observed Empty Room Lights/Fans, Daylight Intelligence & Timetable Compliance
    with db.db_session() as conn:
        cv_rows = conn.execute(
            """
            SELECT cv.*, z.name AS zname
            FROM cv_observations cv
            JOIN zones z ON z.id = cv.zone_id
            INNER JOIN (
                SELECT zone_id, MAX(id) AS max_id
                FROM cv_observations
                GROUP BY zone_id
            ) latest ON latest.max_id = cv.id
            """
        ).fetchall()

    for cv in cv_rows:
        zid = cv["zone_id"]
        zname = cv["zname"]
        z_obj = next((z for z in zones if z["id"] == zid), {})
        vac_sec = anomaly_detector._elapsed_seconds(z_obj.get("vacancy_started_at")) if z_obj.get("occupancy", 0) == 0 else 0.0
        dur_txt = f"{vac_sec / 60.0:.1f} min" if vac_sec >= 60 else f"{int(vac_sec)}s"

        if int(cv["total_people"]) == 0 and (cv["light_status"] == "ON" or cv["fan_status"] == "ROTATING"):
            parts = []
            est_w = 0.0
            conf_vals = []
            if cv["light_status"] == "ON":
                parts.append("visible light(s) appear illuminated")
                est_w += 80.0
                conf_vals.append(float(cv["light_confidence"] or 0.7))
            if cv["fan_status"] == "ROTATING":
                parts.append("ceiling fan(s) appear rotating")
                est_w += 75.0
                conf_vals.append(float(cv["fan_confidence"] or 0.7))
            obs_conf = round(sum(conf_vals) / max(1, len(conf_vals)), 2)
            save_kwh = round((est_w * 3.0) / 1000.0, 3)
            recs.append(
                {
                    "rec_key": f"cv_empty_{zid}",
                    "category": "Occupancy Optimization",
                    "title": f"Turn OFF visually active loads in unoccupied {zname}",
                    "reason": (
                        f"{zname} has 0 detected people (vacant {dur_txt}), while {' and '.join(parts)} "
                        f"(CV observation confidence {int(obs_conf * 100)}%)."
                    ),
                    "zone_id": zid,
                    "zone_name": zname,
                    "appliance_id": None,
                    "appliance_name": "CV-Observed Lights/Fans",
                    "suggested_action": f"Inspect {zname} and switch OFF unnecessary lights/fans.",
                    "estimated_power_savings_w": est_w,
                    "estimated_kwh_savings": save_kwh,
                    "estimated_cost_savings": round(save_kwh * tariff, 2),
                    "priority": "HIGH",
                    "confidence": obs_conf,
                }
            )

        if cv["daylight_status"] == "SUFFICIENT" and cv["light_status"] == "ON":
            obs_conf = round(float(cv["daylight_confidence"] or 0.75), 2)
            save_kwh = round((80.0 * 3.0) / 1000.0, 3)
            recs.append(
                {
                    "rec_key": f"daylight_rec_{zid}",
                    "category": "Sustainability Suggestions",
                    "title": f"Use natural daylight in {zname}",
                    "reason": (
                        f"Window brightness ({cv['daylight_brightness']:.0f}/255) in {zname} appears SUFFICIENT, "
                        f"while artificial ceiling light(s) appear ON (confidence {int(obs_conf * 100)}%)."
                    ),
                    "zone_id": zid,
                    "zone_name": zname,
                    "appliance_id": None,
                    "appliance_name": "Classroom Lighting",
                    "suggested_action": f"Turn OFF window-side artificial lights in {zname} during daylight hours.",
                    "estimated_power_savings_w": 80.0,
                    "estimated_kwh_savings": save_kwh,
                    "estimated_cost_savings": round(save_kwh * tariff, 2),
                    "priority": "MEDIUM",
                    "confidence": obs_conf,
                }
            )

    # 6. Sustainability Suggestions
    carbon = carbon_calculator.get_carbon_summary()
    override_count = sum(1 for a in appliances if a["control_mode"] != "AUTO")
    recs.append(
        {
            "rec_key": "sustain_auto_mode",
            "category": "Sustainability Suggestions",
            "title": "Maximize AUTO occupancy mode across campus zones",
            "reason": (
                f"{override_count} appliance(s) are currently in manual override mode; returning unused overrides "
                f"to AUTO increases estimated CO2 avoidance (currently {carbon['today_co2_avoided_kg']} kg today)."
            ),
            "zone_id": None,
            "zone_name": "Campus Sustainability",
            "appliance_id": None,
            "appliance_name": "Campus Grid Policy",
            "suggested_action": "Audit manual FORCE_ON devices and revert idle rooms to AUTO occupancy control.",
            "estimated_power_savings_w": round(
                sum(a["current_watts"] for a in appliances if a["control_mode"] == "FORCE_ON"), 2
            ),
            "estimated_kwh_savings": 1.25,
            "estimated_cost_savings": round(1.25 * tariff, 2),
            "priority": "LOW",
            "confidence": 0.90,
        }
    )

    # Rank recommendations using energy savings, financial impact, urgency, and confidence
    urgency_weight = {"CRITICAL": 4.0, "HIGH": 3.0, "MEDIUM": 2.0, "LOW": 1.0}
    for r in recs:
        conf = float(r.get("confidence", 0.88))
        r["confidence"] = round(conf, 2)
        urg = urgency_weight.get(r["priority"], 1.0)
        r["ranking_score"] = round(
            (urg * 25.0)
            + (float(r["estimated_kwh_savings"]) * 8.0)
            + (float(r["estimated_cost_savings"]) * 1.2)
            + (conf * 15.0),
            2,
        )

    recs.sort(key=lambda r: (-r["ranking_score"], -r["estimated_power_savings_w"]))

    with db.db_session() as conn:
        conn.execute("DELETE FROM recommendations WHERE status = 'OPEN'")
        for r in recs:
            conn.execute(
                """
                INSERT INTO recommendations (
                    rec_key, category, title, reason, zone_id, appliance_id,
                    suggested_action, estimated_power_savings_w, estimated_kwh_savings,
                    estimated_cost_savings, priority, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (
                    r["rec_key"],
                    r["category"],
                    r["title"],
                    r["reason"],
                    r["zone_id"],
                    r["appliance_id"],
                    r["suggested_action"],
                    r["estimated_power_savings_w"],
                    r["estimated_kwh_savings"],
                    r["estimated_cost_savings"],
                    r["priority"],
                    now,
                ),
            )
            r["status"] = "OPEN"
            r["created_at"] = now

    return recs


def get_recommendations() -> List[Dict]:
    """Return current open recommendations or generate them if empty."""
    with db.db_session() as conn:
        rows = conn.execute(
            """
            SELECT r.*, COALESCE(z.name, 'Campus-Wide') AS zone_name
            FROM recommendations r
            LEFT JOIN zones z ON z.id = r.zone_id
            WHERE r.status = 'OPEN'
            ORDER BY
                CASE r.priority
                    WHEN 'CRITICAL' THEN 1
                    WHEN 'HIGH' THEN 2
                    WHEN 'MEDIUM' THEN 3
                    ELSE 4
                END,
                r.estimated_power_savings_w DESC
            """
        ).fetchall()
    if not rows:
        return generate_recommendations()
    return [dict(r) for r in rows]


def answer_question(question: str) -> Dict:
    """Answer user energy questions using live data, anomalies, and optional LLM enhancement."""
    q = (question or "").strip()
    if not q:
        raise ValueError("Question cannot be empty.")

    ql = q.lower()
    live = energy_engine.get_live_snapshot()
    anomalies = anomaly_detector.analyze_anomalies()
    recs = generate_recommendations()
    carbon = carbon_calculator.get_carbon_summary()
    analytics = energy_engine.get_energy_analytics()
    settings = db.get_all_settings(mask_secrets=False)

    # Build grounded context summary
    zones_sorted_power = sorted(live["zones"], key=lambda z: z["power_watts"], reverse=True)
    top_zone = zones_sorted_power[0] if zones_sorted_power else None
    top_apps = analytics["most_consuming_appliances"][:5]

    # Identify zone wasting the most energy
    waste_by_zone: Dict[str, float] = {}
    for an in anomalies:
        waste_by_zone[an["zone_name"]] = waste_by_zone.get(an["zone_name"], 0.0) + float(an["current_power_w"])
    worst_waste_zone = max(waste_by_zone.items(), key=lambda x: x[1]) if waste_by_zone else None

    empty_not_saver = [z for z in live["zones"] if z["occupancy"] == 0 and z["grid_mode"] != "POWER_SAVER"]

    # Deterministic rule-based response tailored to user intent
    answer_parts: List[str] = []
    matched_topic = "general"

    if any(k in ql for k in ("waste", "wasting", "most energy waste", "classroom is wasting")):
        matched_topic = "waste"
        if worst_waste_zone:
            zname, zw = worst_waste_zone
            zone_ans = [a for a in anomalies if a["zone_name"] == zname]
            answer_parts.append(
                f"Based on live simulated telemetry, **{zname}** is currently wasting the most energy "
                f"(approx. **{zw:.0f} W** flagged across {len(zone_ans)} active anomaly rule(s))."
            )
            for a in zone_ans[:2]:
                answer_parts.append(f"- {a['description']} Recommended: {a['recommended_action']}")
        else:
            answer_parts.append(
                "No empty-room or standby energy wastage is currently detected across the 5 monitored zones."
            )

    elif any(k in ql for k in ("reduce", "cost", "save money", "bill", "cut")):
        matched_topic = "cost_reduction"
        total_pot_w = sum(r["estimated_power_savings_w"] for r in recs[:3])
        total_pot_inr = sum(r["estimated_cost_savings"] for r in recs[:3])
        answer_parts.append(
            f"At the configured tariff of **₹{live['tariff_inr']:.2f}/kWh**, your top 3 immediate saving actions "
            f"can cut up to **{total_pot_w:.0f} W** and save an estimated **₹{total_pot_inr:.2f}/day**:"
        )
        for r in recs[:3]:
            answer_parts.append(
                f"- **{r['title']}** ({r['zone_name']}): {r['suggested_action']} "
                f"(Est. ₹{r['estimated_cost_savings']:.2f}/day)"
            )

    elif any(k in ql for k in ("which appliances", "consume the most", "most power", "highest load", "top appliance")):
        matched_topic = "top_appliances"
        answer_parts.append("Here are the highest energy-consuming simulated appliances right now:")
        for idx, a in enumerate(top_apps, 1):
            answer_parts.append(
                f"{idx}. **{a['name']}** ({a['appliance_type']} in {a['zone_name']}) — "
                f"Status: `{a['status']}`, Current: **{a['current_watts']:.0f} W**, "
                f"Cumulative: **{a['cumulative_kwh']:.4f} kWh** (Est. ₹{a['estimated_cost_inr']:.2f})"
            )

    elif any(k in ql for k in ("save today", "saved today", "how much energy did we save", "co2", "carbon")):
        matched_topic = "savings_today"
        answer_parts.append(
            f"Today's simulated savings stand at **{live['today_saved_kwh']:.4f} kWh**, avoiding an estimated "
            f"**₹{live['today_money_saved_inr']:.2f}** in electricity costs and **{carbon['today_co2_avoided_kg']} kg CO2** "
            f"(using emission factor {carbon['emission_factor_kg_per_kwh']} kg CO2/kWh)."
        )

    elif any(k in ql for k in ("why", "anomaly", "alert")):
        matched_topic = "anomaly_explanation"
        if anomalies:
            answer_parts.append(f"There are currently **{len(anomalies)} active energy anomaly alert(s)**:")
            for a in anomalies[:4]:
                answer_parts.append(
                    f"- **[{a['severity']}] {a['zone_name']} ({a['anomaly_type']})**: {a['description']} "
                    f"Action: {a['recommended_action']}"
                )
        else:
            answer_parts.append("All zones are currently operating normally with zero active anomalies.")

    elif any(k in ql for k in ("power saver", "which rooms", "empty", "unoccupied")):
        matched_topic = "power_saver"
        if empty_not_saver:
            names = ", ".join(z["name"] for z in empty_not_saver)
            answer_parts.append(
                f"The following unoccupied rooms have not yet entered **POWER_SAVER** mode: **{names}**. "
                f"Activating Power Saver will turn OFF AUTO-mode lights, fans, and idle HVAC loads."
            )
        else:
            saver_rooms = [z["name"] for z in live["zones"] if z["grid_mode"] == "POWER_SAVER"]
            answer_parts.append(
                f"All currently empty rooms are either in vacancy grace or already in POWER_SAVER "
                f"({', '.join(saver_rooms) if saver_rooms else 'none empty'})."
            )
    else:
        answer_parts.append(
            f"Campus simulation overview: **{live['active_appliances']}/{live['total_appliances']}** appliances active, "
            f"drawing **{live['total_power_watts']:.0f} W** simulated load across **{live['total_zones']}** zones. "
            f"Highest load zone: **{top_zone['name'] if top_zone else 'N/A'}** "
            f"({top_zone['power_watts'] if top_zone else 0:.0f} W). "
            f"Active anomalies: **{len(anomalies)}**. Open recommendations: **{len(recs)}**."
        )
        if recs:
            answer_parts.append(f"Top recommendation: **{recs[0]['title']}** — {recs[0]['suggested_action']}")

    built_in_answer = "\n".join(answer_parts)

    # Optional LLM enhancement if explicitly enabled and API key is configured
    llm_used = False
    if settings.get("llm_enabled", "false").lower() == "true" and settings.get("llm_api_key"):
        try:
            api_key = settings["llm_api_key"]
            model = settings.get("llm_model") or "gpt-4o-mini"
            context_blob = (
                f"Total power: {live['total_power_watts']} W, Today kWh: {live['today_energy_kwh']}, "
                f"Saved kWh: {live['today_saved_kwh']}, Anomalies: {len(anomalies)}, "
                f"Baseline grounded answer:\n{built_in_answer}"
            )
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "You are the Smart Energy Saving Advisor. Rephrase and concisely enhance the "
                                "provided grounded telemetry answer without inventing any numbers."
                            ),
                        },
                        {"role": "user", "content": f"Question: {q}\n\nTelemetry:\n{context_blob}"},
                    ],
                    "max_tokens": 280,
                    "temperature": 0.2,
                },
                timeout=6,
            )
            if resp.ok:
                llm_text = resp.json()["choices"][0]["message"]["content"].strip()
                if llm_text:
                    built_in_answer = llm_text
                    llm_used = True
        except Exception:
            # Always fall back cleanly to built-in engine
            pass

    return {
        "question": q,
        "topic": matched_topic,
        "answer": built_in_answer,
        "engine": "Optional LLM + Grounded Telemetry" if llm_used else "Built-in Rule & Data Intelligence Engine",
        "disclaimer": "Recommendations are calculated from simulated/stored software telemetry.",
    }
