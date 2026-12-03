"""Carbon footprint and sustainability impact calculator."""

from datetime import datetime, timedelta
from typing import Dict

import database as db


def get_carbon_summary() -> Dict:
    """Calculate estimated CO2 emissions avoided and environmental equivalents.

    All CO2 metrics are estimates computed as:
        CO2 avoided (kg) = Energy saved (kWh) * Emission Factor (kg CO2/kWh)
    """
    settings = db.get_all_settings()
    emission_factor = max(0.0, float(settings.get("emission_factor_kg_per_kwh", "0.82")))
    tariff = max(0.0, float(settings.get("electricity_tariff_inr", "8.0")))

    now_local = db.local_now()
    today_prefix = now_local.strftime("%Y-%m-%d")
    week_cutoff = (now_local - timedelta(days=7)).strftime("%Y-%m-%d")
    month_cutoff = (now_local - timedelta(days=30)).strftime("%Y-%m-%d")

    with db.db_session() as conn:
        app_totals = conn.execute(
            """
            SELECT
                COALESCE(SUM(cumulative_kwh), 0.0) AS live_consumed_kwh,
                COALESCE(SUM(saved_kwh), 0.0) AS live_saved_kwh
            FROM appliances
            """
        ).fetchone()

        hist_today = conn.execute(
            """
            SELECT
                COALESCE(SUM(energy_kwh), 0.0) AS consumed_kwh,
                COALESCE(SUM(saved_kwh), 0.0) AS saved_kwh
            FROM energy_records
            WHERE substr(recorded_at, 1, 10) = ? AND record_type = 'DEMO_BASELINE'
            """,
            (today_prefix,),
        ).fetchone()

        hist_week = conn.execute(
            """
            SELECT
                COALESCE(SUM(energy_kwh), 0.0) AS consumed_kwh,
                COALESCE(SUM(saved_kwh), 0.0) AS saved_kwh
            FROM energy_records
            WHERE substr(recorded_at, 1, 10) >= ?
            """,
            (week_cutoff,),
        ).fetchone()

        hist_month = conn.execute(
            """
            SELECT
                COALESCE(SUM(energy_kwh), 0.0) AS consumed_kwh,
                COALESCE(SUM(saved_kwh), 0.0) AS saved_kwh
            FROM energy_records
            WHERE substr(recorded_at, 1, 10) >= ?
            """,
            (month_cutoff,),
        ).fetchone()

        zone_rows = conn.execute(
            """
            SELECT z.id, z.name, z.code,
                   COALESCE(SUM(a.cumulative_kwh), 0.0) AS consumed_kwh,
                   COALESCE(SUM(a.saved_kwh), 0.0) AS saved_kwh
            FROM zones z
            LEFT JOIN appliances a ON a.zone_id = z.id
            GROUP BY z.id
            ORDER BY saved_kwh DESC
            """
        ).fetchall()

    live_consumed = float(app_totals["live_consumed_kwh"])
    live_saved = float(app_totals["live_saved_kwh"])

    today_consumed = live_consumed + float(hist_today["consumed_kwh"])
    today_saved = live_saved + float(hist_today["saved_kwh"])

    weekly_consumed = live_consumed + float(hist_week["consumed_kwh"])
    monthly_consumed = live_consumed + float(hist_month["consumed_kwh"])
    weekly_saved = live_saved + float(hist_week["saved_kwh"])
    monthly_saved = live_saved + float(hist_month["saved_kwh"])
    total_saved = monthly_saved

    today_co2_avoided = round(today_saved * emission_factor, 3)
    weekly_co2_avoided = round(weekly_saved * emission_factor, 3)
    monthly_co2_avoided = round(monthly_saved * emission_factor, 3)
    total_co2_avoided = round(total_saved * emission_factor, 3)

    today_co2_emitted = round(today_consumed * emission_factor, 3)
    weekly_co2_emitted = round(weekly_consumed * emission_factor, 3)
    monthly_co2_emitted = round(monthly_consumed * emission_factor, 3)

    monthly_target_kg = 50.0
    sustainability_progress_pct = min(100.0, round((monthly_co2_avoided / monthly_target_kg) * 100.0, 1))

    zone_breakdown = []
    for zr in zone_rows:
        z_saved = float(zr["saved_kwh"])
        z_cons = float(zr["consumed_kwh"])
        zone_breakdown.append(
            {
                "zone_id": zr["id"],
                "zone_name": zr["name"],
                "code": zr["code"],
                "consumed_kwh": round(z_cons, 4),
                "co2_emitted_kg": round(z_cons * emission_factor, 3),
                "saved_kwh": round(z_saved, 4),
                "co2_avoided_kg": round(z_saved * emission_factor, 3),
                "cost_saved_inr": round(z_saved * tariff, 2),
            }
        )

    return {
        "is_estimate": True,
        "methodology_note": (
            f"ESTIMATED ONLY: CO2 emissions (kg) = Energy (kWh) × {emission_factor} kg CO2/kWh. "
            f"Derived from simulated consumption and saved energy."
        ),
        "emission_factor_kg_per_kwh": emission_factor,
        "tariff_inr": tariff,
        "today_energy_consumed_kwh": round(today_consumed, 4),
        "today_energy_saved_kwh": round(today_saved, 4),
        "today_cost_saved_inr": round(today_saved * tariff, 2),
        "today_co2_avoided_kg": today_co2_avoided,
        "today_co2_emitted_kg": today_co2_emitted,
        "weekly_energy_saved_kwh": round(weekly_saved, 3),
        "weekly_co2_avoided_kg": weekly_co2_avoided,
        "weekly_co2_emitted_kg": weekly_co2_emitted,
        "monthly_energy_saved_kwh": round(monthly_saved, 3),
        "monthly_cost_saved_inr": round(monthly_saved * tariff, 2),
        "monthly_co2_avoided_kg": monthly_co2_avoided,
        "monthly_co2_emitted_kg": monthly_co2_emitted,
        "total_energy_saved_kwh": round(total_saved, 3),
        "total_cost_saved_inr": round(total_saved * tariff, 2),
        "total_co2_avoided_kg": total_co2_avoided,
        "sustainability_target_kg": monthly_target_kg,
        "sustainability_progress_pct": sustainability_progress_pct,
        "zone_breakdown": zone_breakdown,
    }
