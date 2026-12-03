/* Global state, API client, navigation, and 1-second live telemetry loop */

const APP_STATE = {
  activeSection: "overview",
  dashboard: null,
  analytics: null,
  predictions: null,
  selectedTwinZoneId: null,
  selectedCctvZoneId: null,
  recCategoryFilter: "ALL",
  charts: {},
  pollHandle: null,
  tickCounter: 0,
};

const SECTION_META = {
  "overview": ["Overview Dashboard", "Real-time software-simulated energy intelligence & waste prevention"],
  "command-centre": ["Campus Command Centre", "Unified occupancy, zone heatmaps, CV status, timetable compliance & efficiency"],
  "live-monitoring": ["Live Energy Monitoring", "1-second elapsed-time simulated power and energy telemetry"],
  "appliance-simulator": ["Appliance Simulator", "Interactive software switches, configurable wattages, and load tracking"],
  "classroom-webcam": ["Classroom Camera Monitoring", "Real-Time Laptop Webcam Person Detection (YOLO) & Energy Integration"],
  "cctv-occupancy": ["CCTV & Occupancy Intelligence", "OpenCV person detection, MJPEG streaming, and manual occupancy controls"],
  "digital-twin": ["Campus Digital Twin", "Spatial floor-plan visualization with real-time zone status and inspection"],
  "timetable-efficiency": ["Timetable & Efficiency Score", "Classroom schedules, manual attendance corrections, and 0–100 efficiency ratings"],
  "waste-detection": ["Energy Waste Detection", "Rule-based diagnostics for idle loads, standby drain, and spikes"],
  "ai-advisor": ["AI Saving Advisor", "Actionable savings recommendations and natural-language energy assistant"],
  "predictive-analytics": ["Predictive Analytics", "Moving-average & regression demand forecasting and appliance intelligence"],
  "carbon-footprint": ["Carbon Footprint", "Estimated CO2 emissions avoided and sustainability progress"],
  "energy-comparison": ["Energy Comparison & What-If", "Normal vs Smart operation and hypothetical policy simulation"],
  "automation-center": ["Automation Center", "Vacancy grace timer, Power Saver automation, and override protection"],
  "event-history": ["Event History", "Real-time audit trail of switching, occupancy, camera, and anomaly events"],
  "settings": ["Settings", "Configure electricity tariff, emission factor, schedule, and simulation parameters"],
};

if (window.Chart) {
  Chart.defaults.color = "#94a3b8";
  Chart.defaults.borderColor = "rgba(148, 163, 184, 0.12)";
  Chart.defaults.font.family = '"Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
}

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(message, isError = false) {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `toast ${isError ? "error" : ""}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 3600);
}

async function apiFetch(url, options = {}) {
  const cfg = { ...options };
  if (cfg.body && !(cfg.body instanceof FormData)) {
    cfg.headers = { "Content-Type": "application/json", ...(cfg.headers || {}) };
    if (typeof cfg.body !== "string") {
      cfg.body = JSON.stringify(cfg.body);
    }
  }
  const res = await fetch(url, cfg);
  let data = {};
  try {
    data = await res.json();
  } catch {
    throw new Error(`HTTP ${res.status}`);
  }
  if (!res.ok || data.ok === false) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

function formatDuration(hours) {
  const totalSec = Math.round((hours || 0) * 3600);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

function severityBadge(sev) {
  const s = (sev || "INFO").toUpperCase();
  const map = {
    CRITICAL: "badge-rose",
    HIGH: "badge-amber",
    MEDIUM: "badge-cyan",
    LOW: "badge-emerald",
    INFO: "badge-slate",
  };
  return `<span class="badge ${map[s] || "badge-slate"}">${escapeHtml(s)}</span>`;
}

function upsertChart(id, config) {
  const canvas = document.getElementById(id);
  if (!canvas || !window.Chart) return null;
  if (APP_STATE.charts[id]) {
    const chart = APP_STATE.charts[id];
    chart.data = config.data;
    if (config.options) {
      chart.options = config.options;
    }
    chart.update("none");
    return chart;
  }
  APP_STATE.charts[id] = new Chart(canvas.getContext("2d"), config);
  return APP_STATE.charts[id];
}

function navigateTo(sectionId) {
  APP_STATE.activeSection = sectionId;
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.section === sectionId);
  });
  document.querySelectorAll(".section-view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `section-${sectionId}`);
  });
  const meta = SECTION_META[sectionId] || [sectionId, ""];
  document.getElementById("topbar-title").textContent = meta[0];
  document.getElementById("topbar-subtitle").textContent = meta[1];
  document.getElementById("sidebar")?.classList.remove("open");

  // Trigger section-specific refresh immediately on switch
  refreshActiveSectionData();
}

function populateZoneSelects(zones) {
  const selectIds = [
    "add-app-zone",
    "filter-app-zone",
    "webcam-zone-select",
    "cctv-zone-select",
    "intel-zone-filter",
    "event-zone-filter",
    "cc-zone-filter",
    "tt-zone-id",
  ];
  selectIds.forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const prev = sel.value;
    const includeAll = !["add-app-zone", "cctv-zone-select", "webcam-zone-select", "tt-zone-id"].includes(id);
    let html = includeAll ? `<option value="">All Rooms</option>` : "";
    zones.forEach((z) => {
      html += `<option value="${z.id}">${escapeHtml(z.name)} (${escapeHtml(z.code)})</option>`;
    });
    if (sel.innerHTML !== html) {
      sel.innerHTML = html;
      if (prev && [...sel.options].some((o) => o.value === prev)) {
        sel.value = prev;
      }
    }
  });

  // Building filters for Digital Twin & Command Centre
  ["twin-building-filter", "cc-building-filter"].forEach((bId) => {
    const bSel = document.getElementById(bId);
    if (bSel) {
      const prevB = bSel.value;
      const buildings = [...new Set(zones.map((z) => z.building))];
      let bHtml = `<option value="">All Buildings</option>`;
      buildings.forEach((b) => {
        bHtml += `<option value="${escapeHtml(b)}">${escapeHtml(b)}</option>`;
      });
      if (bSel.innerHTML !== bHtml) {
        bSel.innerHTML = bHtml;
        if (prevB) bSel.value = prevB;
      }
    }
  });
}

function updateTopbarSimulationState(live) {
  if (!live) return;
  const dot = document.getElementById("sim-status-dot");
  const txt = document.getElementById("sim-status-text");
  const toggleBtn = document.getElementById("btn-toggle-sim");
  if (live.simulation_running) {
    dot?.classList.remove("paused");
    if (txt) txt.textContent = `SIMULATION MODE: RUNNING (${live.simulation_speed}x)`;
    if (toggleBtn) toggleBtn.textContent = "Pause Simulation";
  } else {
    dot?.classList.add("paused");
    if (txt) txt.textContent = "SIMULATION MODE: PAUSED";
    if (toggleBtn) toggleBtn.textContent = "Resume Simulation";
  }
  const speedSel = document.getElementById("sim-speed-select");
  if (speedSel && document.activeElement !== speedSel) {
    const val = String(Math.round(live.simulation_speed));
    if ([...speedSel.options].some((o) => o.value === val)) {
      speedSel.value = val;
    }
  }
}

async function refreshCoreTelemetry(includeAnalytics = false) {
  try {
    const dash = await apiFetch("/api/dashboard");
    APP_STATE.dashboard = dash;
    populateZoneSelects(dash.live.zones);
    updateTopbarSimulationState(dash.live);

    const badge = document.getElementById("nav-anomaly-badge");
    if (badge) {
      const cnt = dash.kpis.detected_anomalies;
      badge.textContent = cnt;
      badge.style.display = cnt > 0 ? "inline-flex" : "none";
    }

    if (includeAnalytics || !APP_STATE.analytics) {
      const [analytics, preds] = await Promise.all([
        apiFetch("/api/energy/analytics"),
        apiFetch("/api/predictions"),
      ]);
      APP_STATE.analytics = analytics;
      APP_STATE.predictions = preds;
    }

    renderSectionFromState();
  } catch (err) {
    console.error("Telemetry refresh error:", err);
  }
}

function renderSectionFromState() {
  const sec = APP_STATE.activeSection;
  if (sec === "overview" && window.renderOverviewDashboard) {
    window.renderOverviewDashboard();
  } else if (sec === "command-centre" && window.renderCommandCentreView) {
    window.renderCommandCentreView();
  } else if (sec === "live-monitoring" && window.renderLiveMonitoring) {
    window.renderLiveMonitoring();
  } else if (sec === "appliance-simulator" && window.renderAppliancesView) {
    window.renderAppliancesView();
  } else if (sec === "classroom-webcam" && window.renderWebcamView) {
    window.renderWebcamView();
  } else if (sec === "cctv-occupancy" && window.renderOccupancyView) {
    window.renderOccupancyView();
  } else if (sec === "digital-twin" && window.renderDigitalTwinView) {
    window.renderDigitalTwinView();
  } else if (sec === "timetable-efficiency" && window.renderTimetableEfficiencyView) {
    window.renderTimetableEfficiencyView();
  } else if (sec === "waste-detection" && window.renderAnomaliesView) {
    window.renderAnomaliesView();
  } else if (sec === "ai-advisor" && window.renderAdvisorView) {
    window.renderAdvisorView();
  } else if (sec === "predictive-analytics" && window.renderPredictiveAnalyticsView) {
    window.renderPredictiveAnalyticsView();
  } else if (sec === "carbon-footprint" && window.renderCarbonView) {
    window.renderCarbonView();
  } else if (sec === "energy-comparison" && window.renderComparisonView) {
    window.renderComparisonView();
  } else if (sec === "automation-center" && window.renderAutomationView) {
    window.renderAutomationView();
  } else if (sec === "event-history" && window.renderEventsView) {
    window.renderEventsView();
  }
}

function refreshActiveSectionData() {
  const sec = APP_STATE.activeSection;
  if (sec === "settings" && window.loadSettingsForm) {
    window.loadSettingsForm();
  } else if (sec === "energy-comparison" && window.runWhatIfSimulation) {
    window.runWhatIfSimulation();
  } else if (sec === "live-monitoring" && window.loadEnergyHistoryTable) {
    window.loadEnergyHistoryTable();
  }
  refreshCoreTelemetry(true);
}

document.addEventListener("DOMContentLoaded", () => {
  // Sidebar navigation
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => navigateTo(btn.dataset.section));
  });

  document.getElementById("mobile-menu-btn")?.addEventListener("click", () => {
    document.getElementById("sidebar")?.classList.toggle("open");
  });

  document.getElementById("btn-judge-demo")?.addEventListener("click", () => {
    const bar = document.getElementById("judge-demo-bar");
    if (bar) bar.style.display = bar.style.display === "none" ? "block" : "none";
  });

  document.getElementById("btn-close-judge-demo")?.addEventListener("click", () => {
    const bar = document.getElementById("judge-demo-bar");
    if (bar) bar.style.display = "none";
  });

  // Topbar Simulation Toggle
  document.getElementById("btn-toggle-sim")?.addEventListener("click", async () => {
    const running = APP_STATE.dashboard?.live?.simulation_running ?? true;
    const action = running ? "pause_simulation" : "start_simulation";
    try {
      await apiFetch("/api/automation/control", { method: "POST", body: { action } });
      showToast(running ? "Simulation paused." : "Simulation resumed.");
      refreshCoreTelemetry(true);
    } catch (e) {
      showToast(e.message, true);
    }
  });

  // Reset Demo
  document.getElementById("btn-reset-demo")?.addEventListener("click", async () => {
    try {
      await apiFetch("/api/automation/control", { method: "POST", body: { action: "reset_demo" } });
      showToast("Demo environment reset to initial state.");
      await refreshCoreTelemetry(true);
      if (window.loadSettingsForm) window.loadSettingsForm();
    } catch (e) {
      showToast(e.message, true);
    }
  });

  // Initial load + 1-second polling loop
  refreshCoreTelemetry(true);
  APP_STATE.pollHandle = setInterval(() => {
    APP_STATE.tickCounter += 1;
    const refreshHeavy = APP_STATE.tickCounter % 5 === 0;
    refreshCoreTelemetry(refreshHeavy);
  }, 1000);
});
