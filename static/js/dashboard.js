/* Overview Dashboard: 10 KPIs, 8 interactive Chart.js charts, and live operational feeds */

window.renderOverviewDashboard = function renderOverviewDashboard() {
  const dash = APP_STATE.dashboard;
  const analytics = APP_STATE.analytics;
  const preds = APP_STATE.predictions;
  if (!dash) return;

  const k = dash.kpis;
  const live = dash.live;

  // 10 KPI cards
  document.getElementById("kpi-zones").textContent = k.total_zones;
  document.getElementById("kpi-appliances").textContent = k.total_appliances;
  document.getElementById("kpi-active").textContent = k.active_appliances;
  document.getElementById("kpi-standby-meta").textContent = `${k.standby_appliances} in standby`;
  document.getElementById("kpi-power").textContent = `${k.total_power_watts.toFixed(0)} W`;
  document.getElementById("kpi-kwh").textContent = k.today_energy_kwh.toFixed(4);
  document.getElementById("kpi-cost").textContent = `₹${k.today_cost_inr.toFixed(2)}`;
  document.getElementById("kpi-tariff-meta").textContent = `Tariff: ₹${live.tariff_inr.toFixed(2)}/kWh`;
  document.getElementById("kpi-saved-kwh").textContent = `${k.today_saved_kwh.toFixed(4)} kWh`;
  document.getElementById("kpi-saved-inr").textContent = `₹${k.today_money_saved_inr.toFixed(2)}`;
  document.getElementById("kpi-anomalies").textContent = k.detected_anomalies;
  document.getElementById("kpi-co2").textContent = `${k.co2_avoided_kg.toFixed(3)} kg`;

  // 1. Live power consumption graph
  const series = live.live_series || [];
  upsertChart("chart-live-power", {
    type: "line",
    data: {
      labels: series.map((s) => s.timestamp),
      datasets: [
        {
          label: "Simulated Load (W)",
          data: series.map((s) => s.total_power_w),
          borderColor: "#10b981",
          backgroundColor: "rgba(16, 185, 129, 0.16)",
          fill: true,
          tension: 0.35,
          pointRadius: 1.5,
        },
        {
          label: "Standby Drain (W)",
          data: series.map((s) => s.standby_power_w),
          borderColor: "#f59e0b",
          backgroundColor: "rgba(245, 158, 11, 0.08)",
          fill: false,
          tension: 0.35,
          pointRadius: 0,
        },
      ],
    },
    options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
  });

  if (analytics) {
    // 2. Hourly energy consumption
    upsertChart("chart-hourly", {
      type: "bar",
      data: {
        labels: analytics.hourly.map((h) => h.hour),
        datasets: [
          {
            label: "Simulated kWh",
            data: analytics.hourly.map((h) => h.energy_kwh),
            backgroundColor: "rgba(6, 182, 212, 0.72)",
            borderRadius: 4,
          },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
    });

    // 3. Daily energy consumption
    upsertChart("chart-daily", {
      type: "bar",
      data: {
        labels: analytics.daily_weekly.map((d) => d.label),
        datasets: [
          {
            label: "Smart Consumption (kWh)",
            data: analytics.daily_weekly.map((d) => d.smart_kwh),
            backgroundColor: "rgba(16, 185, 129, 0.75)",
            borderRadius: 5,
          },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
    });

    // 4. Weekly energy comparison (Normal vs Smart)
    upsertChart("chart-weekly-compare", {
      type: "bar",
      data: {
        labels: analytics.daily_weekly.map((d) => d.label),
        datasets: [
          {
            label: "Normal Baseline (kWh)",
            data: analytics.daily_weekly.map((d) => d.normal_kwh),
            backgroundColor: "rgba(244, 63, 94, 0.55)",
            borderRadius: 4,
          },
          {
            label: "Smart Operation (kWh)",
            data: analytics.daily_weekly.map((d) => d.smart_kwh),
            backgroundColor: "rgba(16, 185, 129, 0.8)",
            borderRadius: 4,
          },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
    });

    // 6. Appliance-wise consumption
    const bd = analytics.appliance_breakdown || [];
    upsertChart("chart-appliance-wise", {
      type: "doughnut",
      data: {
        labels: bd.map((b) => b.appliance_type),
        datasets: [
          {
            data: bd.map((b) => Number(b.total_kwh.toFixed(4)) || 0.001),
            backgroundColor: ["#10b981", "#06b6d4", "#3b82f6", "#f59e0b", "#f43f5e", "#8b5cf6", "#ec4899"],
            borderWidth: 0,
          },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { position: "right" } } },
    });

    // 7. Energy wastage analysis
    const ws = analytics.wastage_analysis || {};
    upsertChart("chart-wastage", {
      type: "doughnut",
      data: {
        labels: ["Productive Load (W)", "Standby Waste (W)", "Idle/Unnecessary Active (W)"],
        datasets: [
          {
            data: [ws.productive_watts || 0, ws.standby_watts || 0, ws.unnecessary_active_watts || 0],
            backgroundColor: ["#10b981", "#f59e0b", "#f43f5e"],
            borderWidth: 0,
          },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { position: "right" } } },
    });

    // 8. Energy savings progress
    upsertChart("chart-savings-progress", {
      type: "line",
      data: {
        labels: analytics.daily_weekly.map((d) => d.label),
        datasets: [
          {
            label: "Energy Saved (kWh)",
            data: analytics.daily_weekly.map((d) => d.saved_kwh),
            borderColor: "#10b981",
            backgroundColor: "rgba(16, 185, 129, 0.22)",
            fill: true,
            tension: 0.35,
          },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
    });
  }

  // 5. Monthly energy forecast chart
  if (preds) {
    const fBadge = document.getElementById("overview-forecast-badge");
    if (fBadge) fBadge.textContent = preds.is_demo_forecast ? "DEMO FORECAST" : "MODEL FORECAST";
    upsertChart("chart-monthly-forecast", {
      type: "line",
      data: {
        labels: preds.daily_forecast.map((d) => d.label),
        datasets: [
          {
            label: "Forecasted Daily kWh",
            data: preds.daily_forecast.map((d) => d.predicted_kwh),
            borderColor: "#06b6d4",
            borderDash: [5, 5],
            backgroundColor: "rgba(6, 182, 212, 0.14)",
            fill: true,
            tension: 0.3,
          },
          {
            label: "Potential Savings (kWh)",
            data: preds.daily_forecast.map((d) => d.potential_savings_kwh),
            borderColor: "#10b981",
            tension: 0.3,
          },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
    });
  }

  // Recent Energy Alerts
  const alertsEl = document.getElementById("overview-alerts-list");
  if (alertsEl) {
    const anomalies = dash.anomalies || [];
    alertsEl.innerHTML = anomalies.length
      ? anomalies.slice(0, 4).map((a) => `
          <div style="padding:8px 0;border-bottom:1px solid rgba(148,163,184,0.1);">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:3px;">
              <strong style="font-size:12px;">${escapeHtml(a.zone_name)}</strong>
              ${severityBadge(a.severity)}
            </div>
            <div style="font-size:11.5px;color:#cbd5e1;">${escapeHtml(a.description)}</div>
          </div>
        `).join("")
      : `<div style="font-size:12px;color:#6ee7b7;padding:10px 0;">No active energy waste alerts detected.</div>`;
  }

  // Latest AI Recommendations
  const recsEl = document.getElementById("overview-recs-list");
  if (recsEl) {
    const recs = dash.recommendations || [];
    recsEl.innerHTML = recs.length
      ? recs.slice(0, 4).map((r) => `
          <div style="padding:8px 0;border-bottom:1px solid rgba(148,163,184,0.1);">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:3px;">
              <strong style="font-size:12px;">${escapeHtml(r.title)}</strong>
              <span class="badge badge-emerald">Save ${r.estimated_power_savings_w.toFixed(0)} W</span>
            </div>
            <div style="font-size:11.5px;color:#94a3b8;">${escapeHtml(r.suggested_action)}</div>
          </div>
        `).join("")
      : `<div style="font-size:12px;color:#94a3b8;">All zones operating at peak efficiency.</div>`;
  }

  // Active Automation Events
  const evEl = document.getElementById("overview-events-list");
  if (evEl) {
    const evs = dash.automation?.recent_events || [];
    evEl.innerHTML = evs.length
      ? evs.slice(0, 5).map((ev) => `
          <div style="padding:7px 0;border-bottom:1px solid rgba(148,163,184,0.09);font-size:11.5px;">
            <div style="display:flex;justify-content:space-between;color:#94a3b8;font-size:10px;">
              <span>${escapeHtml(ev.category)}</span>
              <span>${escapeHtml((ev.created_at || "").slice(11, 19))}</span>
            </div>
            <div>${escapeHtml(ev.description)}</div>
          </div>
        `).join("")
      : `<div style="font-size:12px;color:#94a3b8;">No automation events logged yet.</div>`;
  }

  // Room-Wise Overview Table
  const zTbody = document.getElementById("overview-zones-tbody");
  if (zTbody) {
    zTbody.innerHTML = (live.zones || []).map((z) => `
      <tr>
        <td><strong>${escapeHtml(z.name)}</strong> <span style="color:#64748b;font-size:11px;">(${escapeHtml(z.code)})</span></td>
        <td>${escapeHtml(z.building)} · F${z.floor}</td>
        <td>${z.occupancy} / ${z.capacity} <span class="badge badge-slate">${escapeHtml(z.occupancy_mode)}</span></td>
        <td><span class="badge ${z.grid_mode === "POWER_SAVER" ? "badge-blue" : "badge-emerald"}">${escapeHtml(z.grid_mode)}</span></td>
        <td>${z.active_appliances} / ${z.total_appliances}</td>
        <td><strong>${z.power_watts.toFixed(0)} W</strong></td>
        <td>${z.cumulative_kwh.toFixed(4)} kWh</td>
        <td>₹${z.estimated_cost_inr.toFixed(2)}</td>
      </tr>
    `).join("");
  }
};
