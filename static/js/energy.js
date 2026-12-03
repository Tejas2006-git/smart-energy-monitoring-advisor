/* Energy Waste Detection, Carbon Footprint, Comparison & What-If, Event History, and Settings */

window.renderAnomaliesView = async function renderAnomaliesView() {
  const listEl = document.getElementById("anomalies-list");
  if (!listEl) return;
  const status = document.getElementById("anomaly-status-filter")?.value || "ACTIVE";
  try {
    const res = await apiFetch(`/api/anomalies?status=${encodeURIComponent(status)}`);
    const items = res.anomalies || [];
    listEl.innerHTML = items.length
      ? items.map((a) => {
        const ev = a.evidence || {};
        return `
        <div class="kpi-card ${a.severity === "CRITICAL" || a.severity === "HIGH" ? "warn" : "info"}" style="padding:14px 16px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <div style="display:flex;align-items:center;gap:8px;">
              ${severityBadge(a.severity)}
              <strong style="font-size:13.5px;">${escapeHtml(a.anomaly_type)}</strong>
              <span class="badge badge-slate">${escapeHtml(a.zone_name)}${a.appliance_name ? " · " + escapeHtml(a.appliance_name) : ""}</span>
              <span class="badge badge-cyan">Confidence: ${ev.confidence_pct ?? 80}%</span>
            </div>
            <div style="font-size:11px;color:#94a3b8;">Detected: ${escapeHtml((a.detected_at || "").replace("T", " ").slice(0, 19))} UTC · Duration: ${Math.round((a.duration_seconds || 0) / 60)} min · Status: <strong>${escapeHtml(a.status)}</strong></div>
          </div>
          <div style="font-size:13px;margin-bottom:8px;">${escapeHtml(a.description)}</div>
          <div style="padding:9px 11px;border-radius:9px;background:rgba(6,11,24,0.72);border:1px solid rgba(148,163,184,0.16);margin-bottom:8px;font-size:11.5px;">
            <div style="font-weight:700;color:#67e8f9;margin-bottom:4px;">AI Evidence &amp; Confidence Panel</div>
            <div>${escapeHtml(ev.observed || "")}</div>
            <div>${escapeHtml(ev.inferred || "")}</div>
            <div>${escapeHtml(ev.simulated_basis || "")}</div>
            <div style="color:#94a3b8;margin-top:3px;"><strong>To Confirm:</strong> ${escapeHtml(ev.confirmation_needed || "")}</div>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;font-size:12px;">
            <div style="color:#6ee7b7;"><strong>Recommended:</strong> ${escapeHtml(a.recommended_action)}</div>
            <div style="display:flex;gap:10px;align-items:center;">
              <span>Power (SIM): <strong>${Number(a.current_power_w).toFixed(0)} W</strong></span>
              <span>Est. Waste (SIM): <strong>${Number(a.estimated_wasted_kwh).toFixed(3)} kWh (₹${Number(a.estimated_wasted_cost).toFixed(2)})</strong></span>
              ${a.status === "ACTIVE" ? `<button class="btn btn-primary btn-sm" onclick="triggerZonePowerSaver(${a.zone_id})">Apply Zone Power Saver</button>` : ""}
            </div>
          </div>
        </div>
      `;
      }).join("")
      : `<div style="padding:20px;text-align:center;color:#6ee7b7;">No ${status.toLowerCase()} energy anomalies found.</div>`;
  } catch (e) {
    console.error(e);
  }
};

window.renderCarbonView = function renderCarbonView() {
  const c = APP_STATE.dashboard?.carbon;
  if (!c) return;

  document.getElementById("carbon-methodology").textContent = c.methodology_note;
  document.getElementById("carbon-today").textContent = `${c.today_co2_avoided_kg.toFixed(3)} kg`;
  document.getElementById("carbon-weekly").textContent = `${c.weekly_co2_avoided_kg.toFixed(2)} kg`;
  document.getElementById("carbon-monthly").textContent = `${c.monthly_co2_avoided_kg.toFixed(2)} kg`;
  document.getElementById("carbon-emitted-today").textContent = `${c.today_co2_emitted_kg.toFixed(3)} kg`;
  document.getElementById("carbon-factor").textContent = `${c.emission_factor_kg_per_kwh}`;
  document.getElementById("carbon-progress-pct").textContent = `${c.sustainability_progress_pct}%`;
  document.getElementById("carbon-progress-bar").style.width = `${c.sustainability_progress_pct}%`;

  const zb = c.zone_breakdown || [];
  upsertChart("chart-carbon-zones", {
    type: "bar",
    data: {
      labels: zb.map((z) => z.zone_name),
      datasets: [
        {
          label: "Est. CO2 Avoided (kg)",
          data: zb.map((z) => z.co2_avoided_kg),
          backgroundColor: "rgba(16, 185, 129, 0.78)",
          borderRadius: 6,
        },
      ],
    },
    options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
  });

  const tbody = document.getElementById("carbon-zones-tbody");
  if (tbody) {
    tbody.innerHTML = zb.map((z) => `
      <tr>
        <td><strong>${escapeHtml(z.zone_name)}</strong></td>
        <td>${z.saved_kwh.toFixed(4)} kWh</td>
        <td>₹${z.cost_saved_inr.toFixed(2)}</td>
        <td><strong style="color:#6ee7b7;">${z.co2_avoided_kg.toFixed(3)} kg</strong></td>
      </tr>
    `).join("");
  }
};

window.renderComparisonView = function renderComparisonView() {
  const comp = APP_STATE.analytics?.comparison;
  if (!comp) return;
  const w = comp.weekly;
  document.getElementById("comp-normal-kwh").textContent = `${w.normal_kwh} kWh`;
  document.getElementById("comp-smart-kwh").textContent = `${w.smart_kwh} kWh`;
  document.getElementById("comp-saved-kwh").textContent = `${w.saved_kwh} kWh`;
  document.getElementById("comp-reduction-pct").textContent = `${w.reduction_pct}% energy reduction`;
  document.getElementById("comp-cost-saved").textContent = `₹${w.cost_saved_inr}`;
  document.getElementById("comp-co2-saved").textContent = `${w.co2_avoided_kg} kg CO2 avoided (est.)`;

  upsertChart("chart-normal-vs-smart", {
    type: "bar",
    data: {
      labels: ["Today", "Weekly Total"],
      datasets: [
        {
          label: "Normal Operation Est. (kWh)",
          data: [comp.today.normal_kwh, comp.weekly.normal_kwh],
          backgroundColor: "rgba(244, 63, 94, 0.65)",
          borderRadius: 6,
        },
        {
          label: "Smart Operation (kWh)",
          data: [comp.today.smart_kwh, comp.weekly.smart_kwh],
          backgroundColor: "rgba(16, 185, 129, 0.82)",
          borderRadius: 6,
        },
      ],
    },
    options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
  });
};

window.runWhatIfSimulation = async function runWhatIfSimulation(saveHistory = false) {
  const lights = Number(document.getElementById("whatif-lights")?.value || 5);
  const fans = Number(document.getElementById("whatif-fans")?.value || 10);
  const ac = Number(document.getElementById("whatif-ac")?.value || 20);
  const ps = Boolean(document.getElementById("whatif-powersaver")?.checked ?? true);
  const fanHours = Number(document.getElementById("whatif-fan-hours")?.value || 6);
  const schedHours = Number(document.getElementById("whatif-sched-hours")?.value || 8);
  const lightPolicy = document.getElementById("whatif-lighting-policy")?.value || "auto_off";
  const wattScale = Number(document.getElementById("whatif-watt-scale")?.value || 100) / 100.0;

  document.getElementById("lbl-whatif-lights").textContent = `${lights} min`;
  document.getElementById("lbl-whatif-fans").textContent = `${fans} min`;
  document.getElementById("lbl-whatif-ac").textContent = `${ac}%`;

  try {
    const res = await apiFetch("/api/energy/what-if", {
      method: "POST",
      body: {
        lights_off_minutes: lights,
        fans_off_minutes: fans,
        ac_reduction_pct: ac,
        power_saver_unused: ps,
        vacancy_grace_minutes: lights,
        fan_hours_per_day: fanHours,
        schedule_hours_per_day: schedHours,
        lighting_policy: lightPolicy,
        appliance_watts_scale: wattScale,
        save_history: saveHistory,
      },
    });
    document.getElementById("whatif-monthly-kwh").textContent = `${res.projected_monthly_kwh} kWh`;
    document.getElementById("whatif-monthly-inr").textContent = `₹${res.projected_monthly_cost_inr}/month`;
    document.getElementById("whatif-monthly-co2").textContent = `${res.projected_monthly_co2_kg} kg`;
    document.getElementById("whatif-reduction").textContent = `${res.projected_reduction_pct}% projected cut`;
    document.getElementById("whatif-disclaimer").textContent = res.disclaimer;
    if (saveHistory) showToast("What-If scenario snapshot saved to database.");
  } catch (e) {
    showToast(e.message, true);
  }
};

window.renderEventsView = async function renderEventsView() {
  const tbody = document.getElementById("events-tbody");
  if (!tbody) return;
  const params = new URLSearchParams();
  const z = document.getElementById("event-zone-filter")?.value;
  const c = document.getElementById("event-cat-filter")?.value;
  const s = document.getElementById("event-sev-filter")?.value;
  const d = document.getElementById("event-date-filter")?.value;
  if (z) params.set("zone_id", z);
  if (c) params.set("category", c);
  if (s) params.set("severity", s);
  if (d) params.set("date", d);
  params.set("limit", "100");

  try {
    const res = await apiFetch(`/api/events?${params.toString()}`);
    const evs = res.events || [];
    tbody.innerHTML = evs.length
      ? evs.map((ev) => `
        <tr>
          <td style="white-space:nowrap;">${escapeHtml((ev.created_at || "").replace("T", " ").slice(0, 19))}</td>
          <td><span class="badge badge-cyan">${escapeHtml(ev.category)}</span></td>
          <td>${escapeHtml(ev.zone_name || "Campus-Wide")}</td>
          <td>${escapeHtml(ev.appliance_name || "—")}</td>
          <td>${severityBadge(ev.severity)}</td>
          <td>${escapeHtml(ev.description)}</td>
        </tr>
      `).join("")
      : `<tr><td colspan="6" style="text-align:center;color:#94a3b8;">No events match the selected filters.</td></tr>`;
  } catch (e) {
    console.error(e);
  }
};

window.loadSettingsForm = async function loadSettingsForm() {
  try {
    const res = await apiFetch("/api/settings");
    const s = res.settings || {};
    document.getElementById("set-institution").value = s.institution_name || "";
    document.getElementById("set-tariff").value = s.electricity_tariff_inr || "8.0";
    document.getElementById("set-emission").value = s.emission_factor_kg_per_kwh || "0.82";
    document.getElementById("set-grace").value = s.vacancy_grace_seconds || "30";
    document.getElementById("set-speed").value = s.simulation_speed || "1.0";
    document.getElementById("set-sched-start").value = s.schedule_start_hour || "8";
    document.getElementById("set-sched-end").value = s.schedule_end_hour || "18";
    document.getElementById("set-inactivity").value = s.inactivity_minutes_threshold || "15";
    document.getElementById("set-llm-enabled").value = s.llm_enabled || "false";
    document.getElementById("set-llm-model").value = s.llm_model || "gpt-4o-mini";
    document.getElementById("set-llm-key").value = "";
  } catch (e) {
    console.error(e);
  }
};

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("btn-scan-anomalies")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/anomalies/analyze", { method: "POST" });
      showToast(`Anomaly scan complete: ${res.count} active issue(s).`);
      refreshCoreTelemetry(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("anomaly-status-filter")?.addEventListener("change", () => window.renderAnomaliesView());

  ["whatif-lights", "whatif-fans", "whatif-ac", "whatif-powersaver", "whatif-fan-hours", "whatif-sched-hours", "whatif-lighting-policy", "whatif-watt-scale"].forEach((id) => {
    document.getElementById(id)?.addEventListener("input", () => window.runWhatIfSimulation(false));
    document.getElementById(id)?.addEventListener("change", () => window.runWhatIfSimulation(false));
  });
  document.getElementById("btn-run-whatif")?.addEventListener("click", () => window.runWhatIfSimulation(false));
  document.getElementById("btn-save-whatif")?.addEventListener("click", () => window.runWhatIfSimulation(true));

  ["event-zone-filter", "event-cat-filter", "event-sev-filter", "event-date-filter"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", () => window.renderEventsView());
  });
  document.getElementById("btn-refresh-events")?.addEventListener("click", () => window.renderEventsView());

  document.getElementById("form-settings")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      institution_name: document.getElementById("set-institution").value,
      electricity_tariff_inr: Number(document.getElementById("set-tariff").value),
      emission_factor_kg_per_kwh: Number(document.getElementById("set-emission").value),
      vacancy_grace_seconds: Number(document.getElementById("set-grace").value),
      simulation_speed: Number(document.getElementById("set-speed").value),
      schedule_start_hour: Number(document.getElementById("set-sched-start").value),
      schedule_end_hour: Number(document.getElementById("set-sched-end").value),
      inactivity_minutes_threshold: Number(document.getElementById("set-inactivity").value),
      llm_enabled: document.getElementById("set-llm-enabled").value,
      llm_model: document.getElementById("set-llm-model").value,
    };
    const apiKey = document.getElementById("set-llm-key").value.trim();
    if (apiKey) payload.llm_api_key = apiKey;

    try {
      await apiFetch("/api/settings", { method: "POST", body: payload });
      showToast("Settings saved successfully.");
      refreshCoreTelemetry(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });
});
