/* Appliance Simulator and Live Energy Monitoring views */

const APPLIANCE_DEFAULT_WATTS = {
  "Light": [40, 0],
  "Fan": [75, 0],
  "Computer": [150, 15],
  "Air Conditioner": [1500, 10],
  "Projector": [250, 12],
  "Refrigerator": [180, 5],
  "Television": [100, 8],
  "Other": [100, 5],
};

window.switchAppliance = async function switchAppliance(id, status) {
  try {
    await apiFetch(`/api/appliances/${id}/control`, {
      method: "POST",
      body: { status },
    });
    showToast(`Appliance switched ${status} (simulated).`);
    refreshCoreTelemetry(true);
  } catch (e) {
    showToast(e.message, true);
  }
};

window.changeApplianceMode = async function changeApplianceMode(id, controlMode) {
  try {
    await apiFetch(`/api/appliances/${id}/control`, {
      method: "POST",
      body: { control_mode: controlMode },
    });
    showToast(`Control mode set to ${controlMode}.`);
    refreshCoreTelemetry(true);
  } catch (e) {
    showToast(e.message, true);
  }
};

window.saveApplianceWattage = async function saveApplianceWattage(id) {
  const inp = document.getElementById(`watts-input-${id}`);
  if (!inp) return;
  const watts = Number(inp.value);
  if (Number.isNaN(watts) || watts < 0) {
    showToast("Wattage must be >= 0.", true);
    return;
  }
  try {
    await apiFetch(`/api/appliances/${id}/control`, {
      method: "POST",
      body: { rated_watts: watts },
    });
    showToast(`Updated power rating to ${watts} W.`);
    refreshCoreTelemetry(true);
  } catch (e) {
    showToast(e.message, true);
  }
};

window.saveApplianceHours = async function saveApplianceHours(id) {
  const inp = document.getElementById(`hours-input-${id}`);
  if (!inp) return;
  const hrs = Number(inp.value);
  if (Number.isNaN(hrs) || hrs < 0) {
    showToast("Operating duration must be >= 0 hours.", true);
    return;
  }
  try {
    await apiFetch(`/api/appliances/${id}/control`, {
      method: "POST",
      body: { operating_hours: hrs },
    });
    showToast(`Simulated ${hrs}h operating duration.`);
    refreshCoreTelemetry(true);
  } catch (e) {
    showToast(e.message, true);
  }
};

window.deleteAppliance = async function deleteAppliance(id, name) {
  try {
    await apiFetch(`/api/appliances/${id}`, { method: "DELETE" });
    showToast(`Removed ${name}.`);
    refreshCoreTelemetry(true);
  } catch (e) {
    showToast(e.message, true);
  }
};

window.renderAppliancesView = function renderAppliancesView() {
  const live = APP_STATE.dashboard?.live;
  const tbody = document.getElementById("appliances-tbody");
  if (!live || !tbody) return;

  // Skip rebuilding DOM while user is typing into a wattage input or changing a mode select
  const activeEl = document.activeElement;
  if (activeEl && tbody.contains(activeEl) && (activeEl.tagName === "INPUT" || activeEl.tagName === "SELECT")) {
    return;
  }

  const zoneFilter = document.getElementById("filter-app-zone")?.value || "";
  const typeFilter = document.getElementById("filter-app-type")?.value || "";

  const filtered = (live.appliances || []).filter((a) => {
    if (zoneFilter && String(a.zone_id) !== zoneFilter) return false;
    if (typeFilter && a.appliance_type !== typeFilter) return false;
    return true;
  });

  tbody.innerHTML = filtered.map((a) => `
    <tr>
      <td>
        <strong>${escapeHtml(a.name)}</strong>
        <div style="font-size:10.5px;color:#94a3b8;">${escapeHtml(a.appliance_type)} · Standby ${a.standby_watts} W</div>
      </td>
      <td>${escapeHtml(a.zone_name)}</td>
      <td>
        <div class="switch-group">
          <button class="switch-btn ${a.status === "ON" ? "active-on" : ""}" onclick="switchAppliance(${a.id}, 'ON')">ON</button>
          <button class="switch-btn ${a.status === "STANDBY" ? "active-standby" : ""}" onclick="switchAppliance(${a.id}, 'STANDBY')">STBY</button>
          <button class="switch-btn ${a.status === "OFF" ? "active-off" : ""}" onclick="switchAppliance(${a.id}, 'OFF')">OFF</button>
        </div>
      </td>
      <td>
        <select class="form-select" style="padding:4px 7px;font-size:11px;" onchange="changeApplianceMode(${a.id}, this.value)">
          <option value="AUTO" ${a.control_mode === "AUTO" ? "selected" : ""}>AUTO</option>
          <option value="FORCE_ON" ${a.control_mode === "FORCE_ON" ? "selected" : ""}>FORCE_ON</option>
          <option value="FORCE_OFF" ${a.control_mode === "FORCE_OFF" ? "selected" : ""}>FORCE_OFF</option>
        </select>
      </td>
      <td>
        <div style="display:flex;gap:4px;align-items:center;">
          <input id="watts-input-${a.id}" type="number" min="0" max="50000" step="1" class="form-control" style="width:68px;padding:4px 6px;" value="${a.rated_watts}" />
          <button class="btn btn-sm" onclick="saveApplianceWattage(${a.id})">Set</button>
        </div>
      </td>
      <td>
        <div style="display:flex;gap:4px;align-items:center;">
          <input id="hours-input-${a.id}" type="number" min="0" max="8760" step="0.5" class="form-control" style="width:62px;padding:4px 6px;" value="${a.operating_hours.toFixed(2)}" />
          <button class="btn btn-sm" onclick="saveApplianceHours(${a.id})">Set</button>
        </div>
      </td>
      <td><strong style="color:${a.current_watts > 0 ? "#6ee7b7" : "#94a3b8"};">${a.current_watts.toFixed(0)} W</strong> <span style="font-size:9px;color:#64748b;">SIM</span></td>
      <td>${a.cumulative_kwh.toFixed(5)} kWh</td>
      <td>₹${a.estimated_cost_inr.toFixed(3)}</td>
      <td><button class="btn btn-danger btn-sm" onclick="deleteAppliance(${a.id}, '${escapeHtml(a.name)}')">Remove</button></td>
    </tr>
  `).join("") || `<tr><td colspan="10" style="text-align:center;color:#94a3b8;">No appliances match current filters.</td></tr>`;
};

window.renderLiveMonitoring = function renderLiveMonitoring() {
  const live = APP_STATE.dashboard?.live;
  if (!live) return;

  const barsEl = document.getElementById("live-zone-bars");
  if (barsEl) {
    barsEl.innerHTML = (live.zones || []).map((z) => {
      const pct = Math.min(100, Math.round((z.power_watts / Math.max(100, z.baseline_watts * 1.5)) * 100));
      return `
        <div class="kpi-card" style="padding:12px 14px;">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
            <strong style="font-size:13px;">${escapeHtml(z.name)}</strong>
            <span class="badge ${z.grid_mode === "POWER_SAVER" ? "badge-blue" : "badge-emerald"}">${escapeHtml(z.grid_mode)}</span>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:6px;">
            <span style="color:#94a3b8;">Occ: ${z.occupancy} | Active: ${z.active_appliances}</span>
            <strong style="color:#67e8f9;">${z.power_watts.toFixed(0)} W</strong>
          </div>
          <div class="progress-track"><div class="progress-fill" style="width:${pct}%;"></div></div>
          <div style="font-size:11px;color:#94a3b8;margin-top:6px;">Session: ${z.cumulative_kwh.toFixed(5)} kWh · ₹${z.estimated_cost_inr.toFixed(3)}</div>
        </div>
      `;
    }).join("");
  }

  const series = live.live_series || [];
  upsertChart("chart-live-detail", {
    type: "line",
    data: {
      labels: series.map((s) => s.timestamp),
      datasets: [
        {
          label: "Total Simulated Load (W)",
          data: series.map((s) => s.total_power_w),
          borderColor: "#06b6d4",
          backgroundColor: "rgba(6, 182, 212, 0.18)",
          fill: true,
          tension: 0.3,
        },
        {
          label: "Standby Power (W)",
          data: series.map((s) => s.standby_power_w),
          borderColor: "#f59e0b",
          tension: 0.3,
        },
      ],
    },
    options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true } } },
  });
};

window.loadEnergyHistoryTable = async function loadEnergyHistoryTable() {
  const tbody = document.getElementById("live-history-tbody");
  if (!tbody) return;
  try {
    const res = await apiFetch("/api/energy/history?limit=40");
    tbody.innerHTML = (res.records || []).map((r) => `
      <tr>
        <td>${escapeHtml((r.recorded_at || "").slice(11, 19) || r.recorded_at)}</td>
        <td>${escapeHtml(r.zone_name)}</td>
        <td>${Number(r.power_watts).toFixed(1)} W</td>
        <td>${Number(r.energy_kwh).toFixed(5)}</td>
        <td><span class="badge ${r.record_type === "LIVE_SIMULATION" ? "badge-emerald" : "badge-slate"}">${escapeHtml(r.record_type)}</span></td>
      </tr>
    `).join("");
  } catch (e) {
    console.error(e);
  }
};

document.addEventListener("DOMContentLoaded", () => {
  // Auto-populate default wattages when selecting appliance type
  document.getElementById("add-app-type")?.addEventListener("change", (e) => {
    const pair = APPLIANCE_DEFAULT_WATTS[e.target.value] || [100, 5];
    document.getElementById("add-app-watts").value = pair[0];
    document.getElementById("add-app-standby").value = pair[1];
  });

  // Add appliance form
  document.getElementById("form-add-appliance")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/appliances", {
        method: "POST",
        body: {
          zone_id: Number(document.getElementById("add-app-zone").value),
          name: document.getElementById("add-app-name").value,
          appliance_type: document.getElementById("add-app-type").value,
          rated_watts: Number(document.getElementById("add-app-watts").value),
          standby_watts: Number(document.getElementById("add-app-standby").value),
          control_mode: document.getElementById("add-app-mode").value,
          status: "OFF",
        },
      });
      document.getElementById("add-app-name").value = "";
      showToast("Appliance added to simulator.");
      refreshCoreTelemetry(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("filter-app-zone")?.addEventListener("change", () => window.renderAppliancesView());
  document.getElementById("filter-app-type")?.addEventListener("change", () => window.renderAppliancesView());

  document.getElementById("sim-speed-select")?.addEventListener("change", async (e) => {
    try {
      await apiFetch("/api/settings", { method: "POST", body: { simulation_speed: Number(e.target.value) } });
      showToast(`Simulation speed set to ${e.target.value}x.`);
      refreshCoreTelemetry(false);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("btn-live-start")?.addEventListener("click", async () => {
    await apiFetch("/api/automation/control", { method: "POST", body: { action: "start_simulation" } });
    showToast("Simulation started.");
    refreshCoreTelemetry(false);
  });

  document.getElementById("btn-live-pause")?.addEventListener("click", async () => {
    await apiFetch("/api/automation/control", { method: "POST", body: { action: "pause_simulation" } });
    showToast("Simulation paused.");
    refreshCoreTelemetry(false);
  });

  document.getElementById("btn-refresh-history")?.addEventListener("click", () => window.loadEnergyHistoryTable());
});
