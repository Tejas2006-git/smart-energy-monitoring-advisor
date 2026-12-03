"""Lightweight predictive energy analytics using moving averages and linear regression."""

from datetime import timedelta
from typing import Dict, List

import numpy as np
from sklearn.linear_model import LinearRegression

import database as db
from modules.energy_engine import energy_engine


def generate_predictions() -> Dict:
    """Compute hourly, daily, weekly, and monthly forecasts from historical and live records."""
    live = energy_engine.get_live_snapshot()
    tariff = live["tariff_inr"]
    now_local = db.local_now()
    now_iso = db.utc_now_iso()

    with db.db_session() as conn:
        live_count = conn.execute(
            "SELECT COUNT(DISTINCT substr(recorded_at, 1, 13)) AS hrs FROM energy_records WHERE record_type = 'LIVE_SIMULATION'"
        ).fetchone()["hrs"]

        hourly_rows = conn.execute(
            """
            SELECT CAST(substr(recorded_at, 12, 2) AS INTEGER) AS hr,
                   AVG(power_watts) AS avg_watts,
                   AVG(energy_kwh) AS avg_kwh,
                   AVG(occupancy) AS avg_occ
            FROM (
                SELECT substr(recorded_at, 1, 13) AS hr_bucket,
                       recorded_at,
                       SUM(power_watts) AS power_watts,
                       SUM(energy_kwh) AS energy_kwh,
                       SUM(occupancy) AS occupancy
                FROM energy_records
                GROUP BY hr_bucket
            )
            GROUP BY hr
            ORDER BY hr
            """
        ).fetchall()

        daily_rows = conn.execute(
            """
            SELECT substr(recorded_at, 1, 10) AS dt,
                   SUM(energy_kwh) AS kwh,
                   SUM(saved_kwh) AS saved_kwh
            FROM energy_records
            GROUP BY dt
            ORDER BY dt
            """
        ).fetchall()

        zone_occ_rows = conn.execute(
            """
            SELECT z.id, z.name, z.capacity,
                   COALESCE(AVG(er.occupancy), z.occupancy) AS avg_occ,
                   COALESCE(SUM(er.energy_kwh), 0.0) AS total_kwh
            FROM zones z
            LEFT JOIN energy_records er ON er.zone_id = z.id
            GROUP BY z.id
            ORDER BY avg_occ ASC
            """
        ).fetchall()

    if len(daily_rows) < 3:
        return {
            "is_prediction": True,
            "insufficient_data": True,
            "is_demo_forecast": False,
            "forecast_label": "Insufficient historical data",
            "disclaimer": "Insufficient historical data: at least 3 distinct days of simulated or recorded energy history are required to compute a statistical trend forecast.",
            "model_name": "Insufficient Data Guard",
            "trend_direction": "UNKNOWN",
            "uncertainty_pct": None,
            "tariff_inr": tariff,
            "hourly_forecast": [],
            "daily_forecast": [],
            "peak_hours": [],
            "weekly_summary": {"predicted_kwh": 0.0, "predicted_cost_inr": 0.0},
            "monthly_summary": {
                "predicted_kwh": 0.0,
                "predicted_cost_inr": 0.0,
                "potential_savings_kwh": 0.0,
                "potential_savings_inr": 0.0,
            },
            "likely_unused_rooms": [],
            "generated_at": now_iso,
        }

    is_demo_forecast = int(live_count) < 24
    forecast_label = "DEMO FORECAST (Seeded Baseline + Live Simulation)" if is_demo_forecast else "MODEL FORECAST"

    # 1. Hourly next-24h forecast combining time-of-day profile + live scale adjustment
    hr_profile = {int(r["hr"]): dict(r) for r in hourly_rows}
    live_scale = 1.0
    cur_hr_base = hr_profile.get(now_local.hour, {}).get("avg_watts", 0.0)
    if cur_hr_base > 100 and live["total_power_watts"] > 0:
        # Smooth blend (20% live instantaneous influence, 80% historical profile)
        live_scale = max(0.65, min(1.45, 0.8 + 0.2 * (live["total_power_watts"] / cur_hr_base)))

    hourly_forecast: List[Dict] = []
    for step in range(1, 25):
        target_dt = (now_local + timedelta(hours=step)).replace(minute=0, second=0, microsecond=0)
        h = target_dt.hour
        prof = hr_profile.get(h, {"avg_watts": 650.0, "avg_kwh": 0.65, "avg_occ": 5.0})
        pred_w = round(max(50.0, float(prof["avg_watts"]) * live_scale), 1)
        pred_kwh = round(pred_w / 1000.0, 3)
        hourly_forecast.append(
            {
                "timestamp": target_dt.strftime("%H:%M"),
                "iso": target_dt.isoformat(timespec="seconds"),
                "historical_avg_watts": round(float(prof["avg_watts"]), 1),
                "predicted_power_w": pred_w,
                "predicted_kwh": pred_kwh,
                "predicted_cost_inr": round(pred_kwh * tariff, 2),
                "expected_occupancy": round(float(prof["avg_occ"]), 1),
            }
        )

    # Peak consumption hours (top 3)
    peak_hours = sorted(hourly_forecast, key=lambda x: x["predicted_power_w"], reverse=True)[:3]

    # 2. Daily & Weekly trend using Scikit-learn LinearRegression + Moving Average
    hist_daily_kwh = [float(r["kwh"]) for r in daily_rows[-7:]] or [24.0, 26.5, 25.0, 27.2, 23.8, 12.0, 14.5]
    hist_daily_saved = [float(r["saved_kwh"]) for r in daily_rows[-7:]] or [4.5]
    avg_daily_kwh = float(np.mean(hist_daily_kwh))
    avg_daily_saved = float(np.mean(hist_daily_saved))

    X = np.arange(len(hist_daily_kwh)).reshape(-1, 1)
    y = np.array(hist_daily_kwh, dtype=float)
    reg = LinearRegression().fit(X, y)

    daily_forecast: List[Dict] = []
    for d in range(1, 8):
        target_d = now_local + timedelta(days=d)
        idx = len(hist_daily_kwh) + d - 1
        reg_val = float(reg.predict(np.array([[idx]]))[0])
        # Blend moving average (65%) + linear trend (35%) and weekend damping
        blended = 0.65 * avg_daily_kwh + 0.35 * max(5.0, reg_val)
        if target_d.weekday() >= 5:
            blended *= 0.45
        pred_kwh = round(max(4.0, blended), 2)
        daily_forecast.append(
            {
                "date": target_d.strftime("%Y-%m-%d"),
                "label": target_d.strftime("%a %d"),
                "predicted_kwh": pred_kwh,
                "predicted_cost_inr": round(pred_kwh * tariff, 2),
                "potential_savings_kwh": round(pred_kwh * 0.22, 2),
            }
        )

    weekly_predicted_kwh = round(sum(d["predicted_kwh"] for d in daily_forecast), 2)
    weekly_predicted_cost = round(weekly_predicted_kwh * tariff, 2)

    # Monthly 30-day projection
    monthly_predicted_kwh = round((weekly_predicted_kwh / 7.0) * 30.0, 2)
    monthly_predicted_cost = round(monthly_predicted_kwh * tariff, 2)
    potential_monthly_savings_kwh = round((avg_daily_saved * 30.0) + (monthly_predicted_kwh * 0.12), 2)
    potential_monthly_savings_inr = round(potential_monthly_savings_kwh * tariff, 2)

    # Likely unused rooms
    likely_unused_rooms = []
    for zr in zone_occ_rows:
        cap = max(1, int(zr["capacity"]))
        avg_occ = float(zr["avg_occ"])
        util_pct = round(min(100.0, (avg_occ / cap) * 100.0), 1)
        if util_pct < 25.0:
            likely_unused_rooms.append(
                {
                    "zone_id": zr["id"],
                    "zone_name": zr["name"],
                    "avg_occupancy": round(avg_occ, 1),
                    "utilization_pct": util_pct,
                    "recommendation": f"Schedule aggressive Power Saver window for {zr['name']}.",
                }
            )

    # Persist summary forecast rows in predictions table
    with db.db_session() as conn:
        conn.execute("DELETE FROM predictions")
        for item in hourly_forecast[:12]:
            conn.execute(
                """
                INSERT INTO predictions (
                    horizon, target_timestamp, predicted_power_w, predicted_kwh,
                    predicted_cost_inr, confidence, is_demo_forecast, model_name, generated_at
                ) VALUES ('HOURLY', ?, ?, ?, ?, ?, ?, 'MovingAverage+LinearRegression', ?)
                """,
                (
                    item["iso"],
                    item["predicted_power_w"],
                    item["predicted_kwh"],
                    item["predicted_cost_inr"],
                    0.82 if is_demo_forecast else 0.89,
                    1 if is_demo_forecast else 0,
                    now_iso,
                ),
            )
        conn.execute(
            """
            INSERT INTO automation_events (zone_id, appliance_id, category, severity, description, created_at)
            VALUES (NULL, NULL, 'PREDICTION', 'INFO', ?, ?)
            """,
            (
                f"Generated {forecast_label}: projected monthly demand {monthly_predicted_kwh:.1f} kWh (₹{monthly_predicted_cost:.0f}).",
                now_iso,
            ),
        )

    slope = float(reg.coef_[0]) if len(reg.coef_) > 0 else 0.0
    trend_dir = "INCREASING" if slope > 0.35 else ("DECREASING" if slope < -0.35 else "STABLE")

    return {
        "is_prediction": True,
        "insufficient_data": False,
        "is_demo_forecast": is_demo_forecast,
        "forecast_label": forecast_label,
        "disclaimer": "All forecast figures are predictive estimates generated from historical averages and regression trends, not actual measurements.",
        "model_name": "Moving Average + Linear Regression",
        "trend_direction": trend_dir,
        "uncertainty_pct": 15 if is_demo_forecast else 10,
        "tariff_inr": tariff,
        "hourly_forecast": hourly_forecast,
        "daily_forecast": daily_forecast,
        "peak_hours": [
            {"hour": p["timestamp"], "predicted_power_w": p["predicted_power_w"]} for p in peak_hours
        ],
        "weekly_summary": {
            "predicted_kwh": weekly_predicted_kwh,
            "predicted_cost_inr": weekly_predicted_cost,
        },
        "monthly_summary": {
            "predicted_kwh": monthly_predicted_kwh,
            "predicted_cost_inr": monthly_predicted_cost,
            "potential_savings_kwh": potential_monthly_savings_kwh,
            "potential_savings_inr": potential_monthly_savings_inr,
        },
        "likely_unused_rooms": likely_unused_rooms,
        "generated_at": now_iso,
    }
