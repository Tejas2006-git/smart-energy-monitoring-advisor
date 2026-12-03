/* Predictive Analytics and Per-Appliance Energy Intelligence */

window.renderPredictiveAnalyticsView = function renderPredictiveAnalyticsView() {
  const preds = APP_STATE.predictions;
  const analytics = APP_STATE.analytics;
  if (!preds) return;

  document.getElementById("pred-badge").textContent = preds.insufficient_data
    ? "Insufficient historical data"
    : `${preds.is_demo_forecast ? "DEMO FORECAST" : "MODEL FORECAST"} · ${preds.trend_direction || "STABLE"} (±${preds.uncertainty_pct || 15}%)`;
  document.getElementById("pred-disclaimer").textContent = preds.disclaimer;

  document.getElementById("pred-weekly-kwh").textContent = `${preds.weekly_summary.predicted_kwh} kWh`;
  document.getElementById("pred-weekly-cost").textContent = `Est. ₹${preds.weekly_summary.predicted_cost_inr}`;
  document.getElementById("pred-monthly-kwh").textContent = `${preds.monthly_summary.predicted_kwh} kWh`;
  document.getElementById("pred-monthly-cost").textContent = `Est. ₹${preds.monthly_summary.predicted_cost_inr}`;
  document.getElementById("pred-savings-kwh").textContent = `${preds.monthly_summary.potential_savings_kwh} kWh`;
  document.getElementById("pred-savings-cost").textContent = `Est. ₹${preds.monthly_summary.potential_savings_inr} saved`;
  document.getElementById("pred-peak-hours").textContent = (preds.peak_hours || [])
    .map((p) => `${p.hour} (${Math.round(p.predicted_power_w)}W)`)
    .join(" · ") || "--";

  // 24h Power Forecast vs Historical Average
  upsertChart("chart-pred-hourly", {
    type: "line",
    data: {
      labels: preds.hourly_forecast.map((h) => h.timestamp),
      datasets: [
        {
          label: "Forecasted Power (W)",
          data: preds.hourly_forecast.map((h) => h.predicted_power_w),
          borderColor: "#06b6d4",
          backgroundColor: "rgba(6, 182, 212, 0.16)",
          fill: true,
          tension: 0.35,
        },
        {
          label: "Historical Avg (W)",
          data: preds.hourly_forecast.map((h) => h.historical_avg_watts),
          borderColor: "#94a3b8",
          borderDash: [4, 4],
          tension: 0.35,
        },
      ],
    },
    options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
  });

  // 7-day Forecast vs Potential Savings
  upsertChart("chart-pred-daily", {
    type: "bar",
    data: {
      labels: preds.daily_forecast.map((d) => d.label),
      datasets: [
        {
          label: "Predicted Demand (kWh)",
          data: preds.daily_forecast.map((d) => d.predicted_kwh),
          backgroundColor: "rgba(59, 130, 246, 0.72)",
          borderRadius: 5,
        },
        {
          label: "Potential Savings (kWh)",
          data: preds.daily_forecast.map((d) => d.potential_savings_kwh),
          backgroundColor: "rgba(16, 185, 129, 0.78)",
          borderRadius: 5,
        },
      ],
    },
    options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
  });

  // Likely unused rooms
  const unusedEl = document.getElementById("pred-unused-rooms");
  if (unusedEl) {
    const rooms = preds.likely_unused_rooms || [];
    unusedEl.innerHTML = rooms.length
      ? rooms.map((r) => `
        <div style="padding:10px 12px;border-radius:10px;background:rgba(8,13,28,0.65);border:1px solid rgba(148,163,184,0.14);">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
            <strong>${escapeHtml(r.zone_name)}</strong>
            <span class="badge badge-amber">${r.utilization_pct}% avg utilization</span>
          </div>
          <div style="font-size:12px;color:#94a3b8;">Avg Occupancy: ${r.avg_occupancy} · ${escapeHtml(r.recommendation)}</div>
        </div>
      `).join("")
      : `<div style="font-size:12px;color:#6ee7b7;">All rooms show healthy average occupancy utilization.</div>`;
  }

  // Per-Appliance Intelligence Ranking
  renderApplianceRanking(analytics);
};

async function renderApplianceRanking(fallbackAnalytics = null) {
  const tbody = document.getElementById("intel-ranking-tbody");
  if (!tbody) return;
  const zId = document.getElementById("intel-zone-filter")?.value || "";
  const aType = document.getElementById("intel-type-filter")?.value || "";

  let data = fallbackAnalytics;
  if (zId || aType || !data) {
    const params = new URLSearchParams();
    if (zId) params.set("zone_id", zId);
    if (aType) params.set("appliance_type", aType);
    try {
      data = await apiFetch(`/api/energy/analytics?${params.toString()}`);
    } catch (e) {
      return;
    }
  }

  const list = data?.most_consuming_appliances || [];
  tbody.innerHTML = list.map((a, idx) => `
    <tr>
      <td><strong>#${idx + 1} ${escapeHtml(a.name)}</strong> <span style="color:#64748b;font-size:11px;">(${escapeHtml(a.appliance_type)})</span></td>
      <td>${escapeHtml(a.zone_name)}</td>
      <td><span class="badge ${a.status === "ON" ? "badge-emerald" : a.status === "STANDBY" ? "badge-amber" : "badge-slate"}">${escapeHtml(a.status)}</span></td>
      <td>${a.cumulative_kwh.toFixed(5)}</td>
      <td>${a.pct_of_total}%</td>
      <td>₹${a.estimated_cost_inr.toFixed(3)}</td>
    </tr>
  `).join("") || `<tr><td colspan="6" style="text-align:center;color:#94a3b8;">No matching appliances.</td></tr>`;
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("intel-zone-filter")?.addEventListener("change", () => renderApplianceRanking());
  document.getElementById("intel-type-filter")?.addEventListener("change", () => renderApplianceRanking());
});
