/* CCTV & Occupancy Intelligence, Campus Digital Twin, and Automation Center */

function ensureCctvStreamBound(zoneId) {
  const img = document.getElementById("cctv-stream-img");
  if (!img || !zoneId) return;
  const targetPath = `/api/video-feed/${zoneId}`;
  if (img.dataset.boundZone !== String(zoneId)) {
    img.dataset.boundZone = String(zoneId);
    img.src = `${targetPath}?t=${Date.now()}`;
  }
}

window.occupancyAction = async function occupancyAction(action, explicitZoneId = null) {
  const sel = document.getElementById("cctv-zone-select");
  const zoneId = explicitZoneId || Number(sel?.value || APP_STATE.selectedCctvZoneId || 1);
  try {
    await apiFetch("/api/occupancy/override", {
      method: "POST",
      body: { zone_id: zoneId, action },
    });
    showToast(`Updated occupancy (${action.toUpperCase()}) for zone #${zoneId}.`);
    refreshCoreTelemetry(true);
  } catch (e) {
    showToast(e.message, true);
  }
};

window.renderOccupancyView = async function renderOccupancyView() {
  try {
    const res = await apiFetch("/api/live-occupancy");
    const zones = res.zones || [];
    const sel = document.getElementById("cctv-zone-select");
    if (sel && !APP_STATE.selectedCctvZoneId && zones.length) {
      APP_STATE.selectedCctvZoneId = zones[0].zone_id;
    }
    const activeId = Number(sel?.value || APP_STATE.selectedCctvZoneId || (zones[0]?.zone_id || 1));
    APP_STATE.selectedCctvZoneId = activeId;
    ensureCctvStreamBound(activeId);

    const activeZone = zones.find((z) => z.zone_id === activeId);
    if (activeZone) {
      const pill = document.getElementById("cctv-status-pill");
      if (pill) {
        pill.textContent = activeZone.camera_status || "FALLBACK / DEMO MODE";
        pill.className = "badge " + (
          activeZone.camera_status === "CAMERA CONNECTED"
            ? "badge-emerald"
            : activeZone.camera_status === "STREAM OFFLINE"
            ? "badge-slate"
            : "badge-cyan"
        );
      }
      const meta = document.getElementById("cctv-zone-meta");
      if (meta) {
        meta.textContent = `${activeZone.zone_name} · Current Headcount: ${activeZone.occupancy} (${activeZone.occupancy_mode}) · CV Detected: ${activeZone.last_detected_count} (${Math.round((activeZone.last_confidence || 0) * 100)}%)`;
      }
    }

    const listEl = document.getElementById("occupancy-cards-list");
    if (listEl) {
      listEl.innerHTML = zones.map((z) => `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 10px;border-radius:9px;background:rgba(8,13,28,0.65);border:1px solid rgba(148,163,184,0.14);">
          <div>
            <strong style="font-size:12px;">${escapeHtml(z.zone_name)}</strong>
            <div style="font-size:10.5px;color:#94a3b8;">${escapeHtml(z.camera_status)} · ${escapeHtml(z.occupancy_mode)}</div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;">
            <span class="badge badge-emerald">${z.occupancy} / ${z.capacity}</span>
            <button class="btn btn-sm" onclick="occupancyAction('increment', ${z.zone_id})">+</button>
            <button class="btn btn-sm" onclick="occupancyAction('decrement', ${z.zone_id})">-</button>
            <button class="btn btn-sm" onclick="occupancyAction('clear', ${z.zone_id})">C</button>
            <button class="btn btn-cyan btn-sm" onclick="occupancyAction('auto', ${z.zone_id})">A</button>
          </div>
        </div>
      `).join("");
    }
  } catch (e) {
    console.error(e);
  }
};

window.selectTwinZone = function selectTwinZone(zoneId) {
  APP_STATE.selectedTwinZoneId = Number(zoneId);
  window.renderDigitalTwinView();
};

window.renderDigitalTwinView = function renderDigitalTwinView() {
  const dash = APP_STATE.dashboard;
  if (!dash) return;
  const twinZones = dash.digital_twin_zones || [];
  const bFilter = document.getElementById("twin-building-filter")?.value || "";
  const fFilter = document.getElementById("twin-floor-filter")?.value || "";

  const visible = twinZones.filter((z) => {
    if (bFilter && z.building !== bFilter) return false;
    if (fFilter && String(z.floor) !== fFilter) return false;
    return true;
  });

  if (!APP_STATE.selectedTwinZoneId && visible.length) {
    APP_STATE.selectedTwinZoneId = visible[0].id;
  }

  const statusLabels = {
    OCCUPIED: ["Occupied (Active)", "badge-emerald"],
    POWER_SAVER: ["Power Saver", "badge-blue"],
    GRACE_PERIOD: ["Vacancy Grace", "badge-amber"],
    WASTE_DETECTED: ["Waste Detected", "badge-rose"],
    CAMERA_OFFLINE: ["Camera Offline", "badge-slate"],
  };

  const floorEl = document.getElementById("twin-floorplan");
  if (floorEl) {
    floorEl.innerHTML = visible.map((z) => {
      const [lbl, bCls] = statusLabels[z.twin_status] || ["Active", "badge-emerald"];
      const isSelected = z.id === APP_STATE.selectedTwinZoneId;
      return `
        <div class="twin-room status-${escapeHtml(z.twin_status)} ${isSelected ? "selected" : ""}" onclick="selectTwinZone(${z.id})">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
            <span style="font-size:11px;color:#94a3b8;font-weight:700;">${escapeHtml(z.code)} · F${z.floor}</span>
            <span class="badge ${bCls}">${escapeHtml(lbl)}</span>
          </div>
          <div style="font-size:15px;font-weight:700;margin-bottom:4px;">${escapeHtml(z.name)}</div>
          <div style="font-size:11px;color:#94a3b8;margin-bottom:10px;">${escapeHtml(z.building)}</div>
          <div style="display:grid;grid-template-columns:repeat(2,1fr);gap:6px;font-size:11.5px;">
            <div>Occupancy: <strong>${z.occupancy}/${z.capacity}</strong></div>
            <div>Power: <strong style="color:#67e8f9;">${z.power_watts.toFixed(0)} W</strong></div>
            <div>Active: <strong>${z.active_appliances}/${z.total_appliances}</strong></div>
            <div>Cost: <strong>₹${z.estimated_cost_inr.toFixed(2)}</strong></div>
          </div>
          ${z.vacancy_timer_active ? `<div style="margin-top:8px;font-size:11px;color:#fcd34d;">Grace timer: ${z.vacancy_remaining_seconds}s</div>` : ""}
        </div>
      `;
    }).join("") || `<div style="color:#94a3b8;">No rooms match building/floor filter.</div>`;
  }

  // Room Inspector
  const selZone = twinZones.find((z) => z.id === APP_STATE.selectedTwinZoneId);
  if (!selZone) return;

  const [lbl, bCls] = statusLabels[selZone.twin_status] || ["Active", "badge-emerald"];
  document.getElementById("twin-insp-title").textContent = `${selZone.name} (${selZone.code}) Inspector`;
  const badge = document.getElementById("twin-insp-badge");
  badge.textContent = lbl;
  badge.className = `badge ${bCls}`;

  const zoneApps = (dash.live.appliances || []).filter((a) => a.zone_id === selZone.id);
  const zoneAnomalies = (dash.anomalies || []).filter((a) => a.zone_id === selZone.id);
  const zoneRecs = (dash.recommendations || []).filter((r) => r.zone_id === selZone.id);

  const inspBody = document.getElementById("twin-insp-body");
  if (inspBody) {
    inspBody.innerHTML = `
      <div class="grid-2" style="margin-bottom:12px;">
        <div>
          <div class="video-stage" style="margin-bottom:8px;">
            <img id="twin-insp-cam" src="/api/video-feed/${selZone.id}" alt="${escapeHtml(selZone.name)} feed" />
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
            <span style="font-size:11.5px;color:#94a3b8;">Occupancy (${selZone.occupancy} · ${escapeHtml(selZone.occupancy_mode)}):</span>
            <button class="btn btn-primary btn-sm" onclick="occupancyAction('increment', ${selZone.id})">+</button>
            <button class="btn btn-amber btn-sm" onclick="occupancyAction('decrement', ${selZone.id})">-</button>
            <button class="btn btn-danger btn-sm" onclick="occupancyAction('clear', ${selZone.id})">Clear (0)</button>
            <button class="btn btn-cyan btn-sm" onclick="occupancyAction('auto', ${selZone.id})">Auto CV</button>
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:8px;">
          <div style="display:grid;grid-template-columns:repeat(2,1fr);gap:8px;">
            <div class="kpi-card" style="padding:10px;"><div class="kpi-label">Simulated Power</div><div style="font-size:18px;font-weight:800;">${selZone.power_watts.toFixed(0)} W</div></div>
            <div class="kpi-card" style="padding:10px;"><div class="kpi-label">Session Energy</div><div style="font-size:18px;font-weight:800;">${selZone.cumulative_kwh.toFixed(4)} kWh</div></div>
          </div>
          <div style="font-size:12px;color:#cbd5e1;">
            <strong>Active Alerts (${zoneAnomalies.length}):</strong>
            ${zoneAnomalies.length ? zoneAnomalies.map((a) => `<div>• ${escapeHtml(a.description)}</div>`).join("") : "None"}
          </div>
          <div style="font-size:12px;color:#6ee7b7;">
            <strong>Recommendations (${zoneRecs.length}):</strong>
            ${zoneRecs.length ? zoneRecs.slice(0, 2).map((r) => `<div>• ${escapeHtml(r.suggested_action)}</div>`).join("") : "Operating efficiently"}
          </div>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>Appliance</th><th>Type</th><th>Mode</th><th>Power</th><th>Switch</th></tr></thead>
          <tbody>
            ${zoneApps.map((a) => `
              <tr>
                <td><strong>${escapeHtml(a.name)}</strong></td>
                <td>${escapeHtml(a.appliance_type)}</td>
                <td><span class="badge badge-slate">${escapeHtml(a.control_mode)}</span></td>
                <td>${a.current_watts.toFixed(0)} W</td>
                <td>
                  <div class="switch-group">
                    <button class="switch-btn ${a.status === "ON" ? "active-on" : ""}" onclick="switchAppliance(${a.id}, 'ON')">ON</button>
                    <button class="switch-btn ${a.status === "STANDBY" ? "active-standby" : ""}" onclick="switchAppliance(${a.id}, 'STANDBY')">STBY</button>
                    <button class="switch-btn ${a.status === "OFF" ? "active-off" : ""}" onclick="switchAppliance(${a.id}, 'OFF')">OFF</button>
                  </div>
                </td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  }
};

window.triggerZonePowerSaver = async function triggerZonePowerSaver(zoneId) {
  try {
    const res = await apiFetch("/api/automation/control", {
      method: "POST",
      body: { action: "power_saver_zone", zone_id: zoneId },
    });
    showToast(`Power Saver triggered (${res.turned_off} load(s) switched OFF).`);
    refreshCoreTelemetry(true);
  } catch (e) {
    showToast(e.message, true);
  }
};

window.renderAutomationView = function renderAutomationView() {
  const auto = APP_STATE.dashboard?.automation;
  const tbody = document.getElementById("automation-zones-tbody");
  if (!auto || !tbody) return;

  const toggle = document.getElementById("auto-enabled-toggle");
  if (toggle) toggle.checked = Boolean(auto.automation_enabled);

  const graceSel = document.getElementById("auto-grace-select");
  const customInp = document.getElementById("auto-grace-custom");
  if (graceSel && document.activeElement !== graceSel && document.activeElement !== customInp) {
    const gVal = String(auto.vacancy_grace_seconds);
    if (["30", "60", "120"].includes(gVal)) {
      graceSel.value = gVal;
      if (customInp) customInp.style.display = "none";
    } else {
      graceSel.value = "custom";
      if (customInp) {
        customInp.style.display = "inline-block";
        customInp.value = gVal;
      }
    }
  }

  tbody.innerHTML = (auto.zones || []).map((z) => `
    <tr>
      <td><strong>${escapeHtml(z.zone_name)}</strong></td>
      <td>${z.occupancy}</td>
      <td><span class="badge ${z.grid_mode === "POWER_SAVER" ? "badge-blue" : "badge-emerald"}">${escapeHtml(z.grid_mode)}</span></td>
      <td>${z.vacancy_timer_active ? `<span class="badge badge-amber">${z.vacancy_remaining_seconds}s left</span>` : (z.occupancy === 0 ? "Grace elapsed" : "Inactive")}</td>
      <td>${z.auto_count}</td>
      <td>${z.override_count}</td>
      <td><button class="btn btn-cyan btn-sm" onclick="triggerZonePowerSaver(${z.zone_id})">Activate Power Saver</button></td>
    </tr>
  `).join("");
};

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("cctv-zone-select")?.addEventListener("change", (e) => {
    APP_STATE.selectedCctvZoneId = Number(e.target.value);
    ensureCctvStreamBound(APP_STATE.selectedCctvZoneId);
    window.renderOccupancyView();
  });

  document.getElementById("cam-source-type")?.addEventListener("change", (e) => {
    const v = e.target.value;
    document.getElementById("cam-sample-group").style.display = v === "SAMPLE" ? "block" : "none";
    document.getElementById("cam-uri-group").style.display = ["WEBCAM", "RTSP", "HTTP"].includes(v) ? "block" : "none";
    document.getElementById("cam-upload-group").style.display = v === "UPLOAD" ? "block" : "none";
  });

  document.getElementById("form-camera-config")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const zoneId = Number(document.getElementById("cctv-zone-select").value || 1);
    const stype = document.getElementById("cam-source-type").value;
    try {
      if (stype === "UPLOAD") {
        const fileInp = document.getElementById("cam-upload-file");
        if (!fileInp.files.length) {
          showToast("Please select a video file to upload.", true);
          return;
        }
        const fd = new FormData();
        fd.append("zone_id", zoneId);
        fd.append("video", fileInp.files[0]);
        await apiFetch("/api/camera/configure", { method: "POST", body: fd });
      } else {
        const uri = stype === "SAMPLE"
          ? document.getElementById("cam-sample-select").value
          : document.getElementById("cam-source-uri").value;
        await apiFetch("/api/camera/configure", {
          method: "POST",
          body: { zone_id: zoneId, source_type: stype, source_uri: uri, auto_mode: true },
        });
      }
      const img = document.getElementById("cctv-stream-img");
      if (img) {
        img.dataset.boundZone = "";
        ensureCctvStreamBound(zoneId);
      }
      showToast("Camera configured and detection started.");
      refreshCoreTelemetry(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("btn-run-cv-once")?.addEventListener("click", async () => {
    const zoneId = Number(document.getElementById("cctv-zone-select").value || 1);
    try {
      const res = await apiFetch(`/api/camera/${zoneId}/detect`, { method: "POST" });
      showToast(`CV detection found ${res.detected_people} person(s).`);
      refreshCoreTelemetry(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("twin-building-filter")?.addEventListener("change", () => window.renderDigitalTwinView());
  document.getElementById("twin-floor-filter")?.addEventListener("change", () => window.renderDigitalTwinView());

  document.getElementById("form-add-zone")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/zones", {
        method: "POST",
        body: {
          name: document.getElementById("zone-name").value,
          building: document.getElementById("zone-building").value,
          floor: Number(document.getElementById("zone-floor").value),
          zone_type: document.getElementById("zone-type").value,
          capacity: Number(document.getElementById("zone-capacity").value),
        },
      });
      document.getElementById("zone-name").value = "";
      showToast("New campus zone added to Digital Twin.");
      refreshCoreTelemetry(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("auto-grace-select")?.addEventListener("change", (e) => {
    const customInp = document.getElementById("auto-grace-custom");
    if (customInp) customInp.style.display = e.target.value === "custom" ? "inline-block" : "none";
  });

  document.getElementById("btn-save-auto-settings")?.addEventListener("click", async () => {
    const selVal = document.getElementById("auto-grace-select").value;
    const grace = selVal === "custom"
      ? Number(document.getElementById("auto-grace-custom").value || 30)
      : Number(selVal);
    const enabled = document.getElementById("auto-enabled-toggle").checked;
    try {
      await apiFetch("/api/automation/settings", {
        method: "POST",
        body: { automation_enabled: enabled, vacancy_grace_seconds: grace },
      });
      showToast(`Automation settings saved (${grace}s grace).`);
      refreshCoreTelemetry(false);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("btn-run-auto-cycle")?.addEventListener("click", async () => {
    await apiFetch("/api/automation/control", { method: "POST", body: { action: "run_cycle" } });
    showToast("Automation evaluation cycle executed.");
    refreshCoreTelemetry(true);
  });

  document.getElementById("btn-power-saver-empty")?.addEventListener("click", async () => {
    const res = await apiFetch("/api/automation/control", { method: "POST", body: { action: "power_saver_all_empty" } });
    showToast(`Power Saver applied to empty zones (${res.turned_off} load(s) switched OFF).`);
    refreshCoreTelemetry(true);
  });
});
