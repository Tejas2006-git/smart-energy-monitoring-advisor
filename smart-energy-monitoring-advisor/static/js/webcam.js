/* Real-Time Laptop Webcam Person Detection (getUserMedia + Backend YOLO) */

const WEBCAM_STATE = {
  stream: null,
  running: false,
  inFlight: false,
  timerId: null,
  offscreenCanvas: document.createElement("canvas"),
  lastError: "",
  status: "Disconnected", // Connected | Disconnected | Error
};

function setWebcamStatus(status, errorMsg = "") {
  WEBCAM_STATE.status = status;
  WEBCAM_STATE.lastError = errorMsg;

  const badge = document.getElementById("webcam-status-badge");
  const errBanner = document.getElementById("webcam-error-banner");
  const startBtn = document.getElementById("btn-webcam-start");
  const stopBtn = document.getElementById("btn-webcam-stop");
  const placeholder = document.getElementById("webcam-placeholder");
  const fpsBadge = document.getElementById("webcam-fps-badge");

  if (badge) {
    badge.textContent = status;
    badge.className = "badge " + (
      status === "Connected" ? "badge-emerald" : status === "Error" ? "badge-rose" : "badge-slate"
    );
  }

  if (errBanner) {
    if (errorMsg) {
      errBanner.textContent = errorMsg;
      errBanner.style.display = "block";
    } else {
      errBanner.style.display = "none";
    }
  }

  if (startBtn) startBtn.disabled = status === "Connected";
  if (stopBtn) stopBtn.disabled = status !== "Connected";
  if (placeholder) placeholder.style.display = status === "Connected" ? "none" : "flex";
  if (fpsBadge && status !== "Connected") fpsBadge.textContent = status;
}

function clearWebcamOverlay() {
  const canvas = document.getElementById("webcam-overlay");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
}

function drawYoloDetections(res) {
  const detections = res.detections || [];
  const frameW = res.frame_width || 640;
  const frameH = res.frame_height || 480;
  const lightFixtures = res.light_estimate?.fixtures || [];
  const fanRois = res.fan_estimate?.fans || [];
  const otherApps = res.other_appliances || [];

  const video = document.getElementById("webcam-video");
  const canvas = document.getElementById("webcam-overlay");
  if (!video || !canvas) return;

  const rect = video.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return;

  canvas.width = Math.round(rect.width);
  canvas.height = Math.round(rect.height);

  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);

  const cfg = res.zone_config || {};
  const midY = Number(cfg.middle_y_min ?? 0.33);
  const frontY = Number(cfg.front_y_min ?? 0.66);

  // Draw configurable Front / Middle / Back zone dividers
  const y1Line = Math.round(canvas.height * midY);
  const y2Line = Math.round(canvas.height * frontY);
  ctx.save();
  ctx.strokeStyle = "rgba(148, 163, 184, 0.35)";
  ctx.setLineDash([6, 6]);
  ctx.lineWidth = 1;
  [y1Line, y2Line].forEach((yl) => {
    ctx.beginPath();
    ctx.moveTo(0, yl);
    ctx.lineTo(canvas.width, yl);
    ctx.stroke();
  });
  ctx.setLineDash([]);
  ctx.font = "bold 10px Inter, sans-serif";
  ctx.fillStyle = "rgba(226, 232, 240, 0.65)";
  ctx.fillText("BACK ZONE", 8, 16);
  ctx.fillText("MIDDLE ZONE", 8, y1Line + 14);
  ctx.fillText("FRONT ZONE", 8, y2Line + 14);

  // Draw Teacher Area box
  const tx1 = Math.round(canvas.width * Number(cfg.teacher_x_min ?? 0.0));
  const tx2 = Math.round(canvas.width * Number(cfg.teacher_x_max ?? 0.30));
  const ty1 = Math.round(canvas.height * Number(cfg.teacher_y_min ?? 0.55));
  const ty2 = Math.round(canvas.height * Number(cfg.teacher_y_max ?? 1.0));
  ctx.strokeStyle = "rgba(251, 191, 36, 0.45)";
  ctx.strokeRect(tx1, ty1, tx2 - tx1, ty2 - ty1);
  ctx.fillStyle = "rgba(251, 191, 36, 0.75)";
  ctx.fillText("TEACHER AREA", tx1 + 5, ty1 + 13);

  // Draw Window ROI for Daylight Intelligence
  const wRoi = cfg.window_roi || { x1: 0.02, y1: 0.10, x2: 0.28, y2: 0.65 };
  const wx1 = Math.round(canvas.width * wRoi.x1);
  const wy1 = Math.round(canvas.height * wRoi.y1);
  const wx2 = Math.round(canvas.width * wRoi.x2);
  const wy2 = Math.round(canvas.height * wRoi.y2);
  ctx.strokeStyle = "rgba(56, 189, 248, 0.45)";
  ctx.setLineDash([4, 4]);
  ctx.strokeRect(wx1, wy1, wx2 - wx1, wy2 - wy1);
  ctx.fillStyle = "rgba(56, 189, 248, 0.75)";
  ctx.fillText("WINDOW ROI", wx1 + 4, wy1 + 12);
  ctx.restore();

  // Map frame coordinates accounting for object-fit: cover
  const scale = Math.max(canvas.width / frameW, canvas.height / frameH);
  const offsetX = (canvas.width - frameW * scale) / 2;
  const offsetY = (canvas.height - frameH * scale) / 2;

  const drawBox = (box, color, textColor, labelText) => {
    const x = box.x1 * scale + offsetX;
    const y = box.y1 * scale + offsetY;
    const w = (box.x2 - box.x1) * scale;
    const h = (box.y2 - box.y1) * scale;
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.2;
    ctx.strokeRect(x, y, w, h);

    ctx.font = "bold 11px Inter, sans-serif";
    const tw = ctx.measureText(labelText).width;
    const ly = Math.max(17, y - 3);
    ctx.fillStyle = color;
    ctx.fillRect(x, ly - 14, tw + 8, 16);
    ctx.fillStyle = textColor;
    ctx.fillText(labelText, x + 4, ly - 2);
  };

  lightFixtures.forEach((f) => {
    drawBox(f, f.state === "ON" ? "#f59e0b" : "#64748b", "#0f172a", `Light ${f.state} (${f.confidence})`);
  });

  fanRois.forEach((f) => {
    const fc = f.state === "ROTATING" ? "#06b6d4" : "#94a3b8";
    drawBox(f, fc, "#04131c", `Fan ${f.state}`);
  });

  otherApps.forEach((a) => {
    drawBox(a, "#a855f7", "#ffffff", `${a.category} (${a.confidence})`);
  });

  detections.forEach((d) => {
    const lbl = `${d.label || "Person"} ${Number(d.confidence || 0).toFixed(2)} · ${d.zone || ""}`;
    drawBox(d, "#10b981", "#04131c", lbl);
  });
}

function updateWebcamTelemetryPanel(res) {
  const countEl = document.getElementById("webcam-count");
  const occEl = document.getElementById("webcam-occ-status");
  const tsEl = document.getElementById("webcam-last-ts");
  const autoEl = document.getElementById("webcam-auto-status");
  const titleEl = document.getElementById("webcam-room-title");

  if (titleEl && res.zone_name) {
    titleEl.textContent = `${res.zone_name} — Live Laptop Webcam`;
  }
  if (countEl) {
    countEl.textContent = res.count;
    countEl.style.color = res.count > 0 ? "#6ee7b7" : "#94a3b8";
  }
  if (occEl) {
    occEl.textContent = res.occupancy_status;
    occEl.style.color = res.occupancy_status === "OCCUPIED" ? "#6ee7b7" : "#93c5fd";
  }
  if (tsEl) {
    tsEl.textContent = `Last detection: ${res.timestamp}`;
  }

  // Front / Middle / Back / Teacher zone counts + Occupied/Empty labels
  const zc = res.zone_counts || { front: 0, middle: 0, back: 0, teacher: 0 };
  ["front", "middle", "back", "teacher"].forEach((zKey) => {
    const val = zc[zKey] ?? 0;
    const numEl = document.getElementById(`webcam-zone-${zKey}`);
    const occLbl = document.getElementById(`webcam-occ-${zKey}`);
    if (numEl) numEl.textContent = val;
    if (occLbl) {
      occLbl.textContent = val > 0 ? "Occupied" : "Empty";
      occLbl.style.color = val > 0 ? "#6ee7b7" : "#64748b";
    }
  });

  // Heatmap canvas
  if (res.heatmap_grid && window.drawMiniHeatmap) {
    window.drawMiniHeatmap(document.getElementById("webcam-heatmap-canvas"), res.heatmap_grid);
  }

  // Light estimate
  const le = res.light_estimate;
  const lightEl = document.getElementById("webcam-light-status");
  const lightMeta = document.getElementById("webcam-light-meta");
  if (lightEl && le) {
    lightEl.textContent = le.status;
    lightEl.style.color = le.status === "ON" ? "#fcd34d" : le.status === "OFF" ? "#93c5fd" : "#94a3b8";
    if (lightMeta) lightMeta.textContent = `${Math.round((le.confidence || 0) * 100)}% conf · Visual only`;
  }

  // Fan movement estimate
  const fe = res.fan_estimate;
  const fanEl = document.getElementById("webcam-fan-status");
  const fanMeta = document.getElementById("webcam-fan-meta");
  if (fanEl && fe) {
    fanEl.textContent = fe.status;
    fanEl.style.color = fe.status === "ROTATING" ? "#67e8f9" : fe.status === "NOT ROTATING" ? "#cbd5e1" : "#94a3b8";
    if (fanMeta) fanMeta.textContent = `${Math.round((fe.confidence || 0) * 100)}% conf · Visual motion`;
  }

  // Smart Daylight Intelligence
  const de = res.daylight_estimate;
  const dayEl = document.getElementById("webcam-daylight-status");
  const dayMeta = document.getElementById("webcam-daylight-meta");
  if (dayEl && de) {
    dayEl.textContent = de.status;
    dayEl.style.color = de.status === "SUFFICIENT" ? "#6ee7b7" : de.status === "MODERATE" ? "#fcd34d" : "#94a3b8";
    if (dayMeta) {
      dayMeta.textContent = `Win: ${de.window_brightness}/255 (${Math.round((de.confidence || 0) * 100)}% conf · Not lux)`;
    }
  }

  // Other detected appliances
  const otherEl = document.getElementById("webcam-other-appliances");
  if (otherEl && res.other_appliances !== undefined) {
    const oa = res.other_appliances || [];
    otherEl.innerHTML = oa.length
      ? oa.map((a) => `<span class="badge badge-cyan" style="margin:2px 4px 2px 0;">${escapeHtml(a.category)}: ${escapeHtml(a.visual_status)} (${a.confidence})</span>`).join("")
      : "No computers, monitors, AC, or projectors detected in view.";
  }

  if (autoEl && res.automation) {
    const a = res.automation;
    if (a.vacancy_timer_active) {
      autoEl.textContent = `Vacancy timer: ${a.vacancy_remaining_seconds}s before Power Saver`;
      autoEl.style.color = "#fcd34d";
    } else if (a.grid_mode === "POWER_SAVER") {
      autoEl.textContent = "POWER_SAVER active (Room Empty)";
      autoEl.style.color = "#93c5fd";
    } else {
      autoEl.textContent = `Grid ACTIVE (${res.count} detected)`;
      autoEl.style.color = "#6ee7b7";
    }
  }

  // Simulated appliances in this classroom
  const appEl = document.getElementById("webcam-appliances-list");
  if (appEl && res.zone_appliances) {
    appEl.innerHTML = res.zone_appliances.map((a) => `
      <div style="display:flex;justify-content:space-between;align-items:center;padding:6px 8px;border-radius:8px;background:rgba(8,13,28,0.6);border:1px solid rgba(148,163,184,0.12);font-size:11.5px;">
        <div>
          <strong>${escapeHtml(a.name)}</strong>
          <span style="color:#94a3b8;">(${a.current_watts.toFixed(0)} W sim)</span>
        </div>
        <div class="switch-group">
          <button class="switch-btn ${a.status === "ON" ? "active-on" : ""}" onclick="switchAppliance(${a.id}, 'ON')">ON</button>
          <button class="switch-btn ${a.status === "OFF" ? "active-off" : ""}" onclick="switchAppliance(${a.id}, 'OFF')">OFF</button>
        </div>
      </div>
    `).join("");
  }

  // Alerts (CV Visual Wastage + Simulated Appliance Anomalies)
  const alertsEl = document.getElementById("webcam-alerts-list");
  if (alertsEl) {
    const cvAlerts = (res.cv_wastage_alerts || []).map((msg) => `
      <div style="padding:8px 10px;border-radius:8px;background:rgba(245,158,11,0.14);border:1px solid rgba(245,158,11,0.45);margin-bottom:6px;font-size:12px;color:#fde68a;">
        <strong>CV VISUAL WASTAGE:</strong> ${escapeHtml(msg)}
      </div>
    `).join("");

    const ans = res.zone_anomalies || [];
    const simAlerts = ans.map((a) => `
      <div style="padding:8px 10px;border-radius:8px;background:rgba(244,63,94,0.12);border:1px solid rgba(244,63,94,0.35);margin-bottom:6px;font-size:12px;">
        <div style="display:flex;justify-content:space-between;margin-bottom:3px;">
          <strong>${escapeHtml(a.anomaly_type)}</strong>
          ${severityBadge(a.severity)}
        </div>
        <div>${escapeHtml(a.description)}</div>
        <div style="color:#fcd34d;margin-top:3px;">Est. Waste (Sim): ${Number(a.estimated_wasted_kwh).toFixed(3)} kWh (₹${Number(a.estimated_wasted_cost).toFixed(2)}) · ${escapeHtml(a.recommended_action)}</div>
      </div>
    `).join("");

    alertsEl.innerHTML = (cvAlerts + simAlerts) || `<div style="font-size:12px;color:#6ee7b7;">No energy wastage alerts for ${escapeHtml(res.zone_name)}.</div>`;
  }

  const recsEl = document.getElementById("webcam-recs-list");
  if (recsEl) {
    const recs = res.zone_recommendations || [];
    recsEl.innerHTML = recs.length
      ? recs.map((r) => `
        <div style="padding:7px 10px;border-radius:8px;background:rgba(16,185,129,0.10);border:1px solid rgba(16,185,129,0.28);margin-bottom:6px;font-size:12px;">
          <strong>${escapeHtml(r.title)}:</strong> ${escapeHtml(r.suggested_action)}
        </div>
      `).join("")
      : "";
  }
}

async function processWebcamFrame() {
  if (!WEBCAM_STATE.running || WEBCAM_STATE.inFlight) return;
  const video = document.getElementById("webcam-video");
  if (!video || video.readyState < 2 || video.videoWidth === 0) return;

  const zoneId = Number(document.getElementById("webcam-zone-select")?.value || 1);
  const targetW = Math.min(640, video.videoWidth);
  const targetH = Math.max(180, Math.round((video.videoHeight / video.videoWidth) * targetW));

  WEBCAM_STATE.offscreenCanvas.width = targetW;
  WEBCAM_STATE.offscreenCanvas.height = targetH;
  const ctx = WEBCAM_STATE.offscreenCanvas.getContext("2d");
  ctx.drawImage(video, 0, 0, targetW, targetH);

  const imageB64 = WEBCAM_STATE.offscreenCanvas.toDataURL("image/jpeg", 0.72);
  WEBCAM_STATE.inFlight = true;
  const t0 = performance.now();

  try {
    const res = await apiFetch("/api/webcam/detect", {
      method: "POST",
      body: { zone_id: zoneId, image: imageB64 },
    });
    const dtMs = Math.round(performance.now() - t0);
    const fpsBadge = document.getElementById("webcam-fps-badge");
    if (fpsBadge) fpsBadge.textContent = `YOLO ${dtMs} ms · ${res.count} person(s)`;

    setWebcamStatus("Connected", "");
    drawYoloDetections(res);
    updateWebcamTelemetryPanel(res);
  } catch (err) {
    // Do NOT show fake detections on model failure — display exact error
    clearWebcamOverlay();
    setWebcamStatus("Error", `Detection Error: ${err.message}`);
  } finally {
    WEBCAM_STATE.inFlight = false;
  }
}

async function startLaptopWebcam() {
  const zoneId = Number(document.getElementById("webcam-zone-select")?.value || 1);

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    const msg = "Browser webcam API (navigator.mediaDevices.getUserMedia) is unavailable in this browser or context.";
    setWebcamStatus("Error", msg);
    await apiFetch("/api/webcam/disconnect", {
      method: "POST",
      body: { zone_id: zoneId, camera_status: "Error", error_message: msg },
    }).catch(() => {});
    return;
  }

  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } },
      audio: false,
    });
    WEBCAM_STATE.stream = stream;
    WEBCAM_STATE.running = true;

    const video = document.getElementById("webcam-video");
    video.srcObject = stream;
    await video.play();

    // Handle unexpected physical camera disconnection
    stream.getVideoTracks().forEach((track) => {
      track.onended = () => {
        stopLaptopWebcam("Error", "Webcam stream disconnected unexpectedly.");
      };
    });

    setWebcamStatus("Connected", "");
    showToast("Laptop webcam connected. Real-time YOLO person detection started.");

    if (WEBCAM_STATE.timerId) clearInterval(WEBCAM_STATE.timerId);
    WEBCAM_STATE.timerId = setInterval(processWebcamFrame, 320);
    processWebcamFrame();
  } catch (err) {
    let readable = `Could not access laptop webcam: ${err.message}`;
    if (err.name === "NotAllowedError" || err.name === "PermissionDeniedError") {
      readable = "Camera permission denied. Please allow webcam access in your browser site settings and click Start Camera again.";
    } else if (err.name === "NotFoundError" || err.name === "DevicesNotFoundError") {
      readable = "No built-in or external webcam was found on this device.";
    } else if (err.name === "NotReadableError" || err.name === "TrackStartError") {
      readable = "Webcam is currently in use by another application.";
    }
    setWebcamStatus("Error", readable);
    showToast(readable, true);
    await apiFetch("/api/webcam/disconnect", {
      method: "POST",
      body: { zone_id: zoneId, camera_status: "Error", error_message: readable },
    }).catch(() => {});
  }
}

async function stopLaptopWebcam(targetStatus = "Disconnected", errMsg = "") {
  WEBCAM_STATE.running = false;
  if (WEBCAM_STATE.timerId) {
    clearInterval(WEBCAM_STATE.timerId);
    WEBCAM_STATE.timerId = null;
  }
  if (WEBCAM_STATE.stream) {
    WEBCAM_STATE.stream.getTracks().forEach((t) => t.stop());
    WEBCAM_STATE.stream = null;
  }
  const video = document.getElementById("webcam-video");
  if (video) video.srcObject = null;
  clearWebcamOverlay();
  setWebcamStatus(targetStatus, errMsg);

  const zoneId = Number(document.getElementById("webcam-zone-select")?.value || 1);
  await apiFetch("/api/webcam/disconnect", {
    method: "POST",
    body: { zone_id: zoneId, camera_status: targetStatus, error_message: errMsg },
  }).catch(() => {});

  if (targetStatus === "Disconnected") {
    showToast("Laptop webcam stopped and camera resources released.");
  }
  window.renderWebcamView();
}

window.renderWebcamView = async function renderWebcamView() {
  const zoneId = Number(document.getElementById("webcam-zone-select")?.value || 1);
  const dash = APP_STATE.dashboard;

  // When camera is disconnected, still show current DB state for the selected classroom
  if (!WEBCAM_STATE.running && dash?.live) {
    const z = (dash.live.zones || []).find((item) => item.id === zoneId);
    if (z) {
      updateWebcamTelemetryPanel({
        zone_id: z.id,
        zone_name: z.name,
        count: z.occupancy,
        occupancy_status: z.occupancy > 0 ? "OCCUPIED" : "EMPTY",
        timestamp: (z.updated_at || "").replace("T", " ").slice(0, 19),
        automation: (dash.automation?.zones || []).find((az) => az.zone_id === z.id),
        zone_appliances: (dash.live.appliances || []).filter((a) => a.zone_id === z.id),
        zone_anomalies: (dash.anomalies || []).filter((an) => an.zone_id === z.id),
        zone_recommendations: (dash.recommendations || []).filter((r) => r.zone_id === z.id),
      });
    }
  }

  try {
    const rep = await apiFetch(`/api/webcam/report?zone_id=${zoneId}&limit=30`);
    const hist = (rep.history || []).slice().reverse();

    upsertChart("chart-webcam-history", {
      type: "line",
      data: {
        labels: hist.map((h) => (h.recorded_at || "").slice(11, 19)),
        datasets: [
          {
            label: "Detected Occupancy",
            data: hist.map((h) => h.occupancy),
            borderColor: "#10b981",
            backgroundColor: "rgba(16, 185, 129, 0.18)",
            fill: true,
            stepped: true,
          },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true, ticks: { stepSize: 1 } } } },
    });

    const tbody = document.getElementById("webcam-report-tbody");
    if (tbody) {
      const rows = rep.history || [];
      tbody.innerHTML = rows.map((r) => `
        <tr>
          <td>${escapeHtml((r.recorded_at || "").replace("T", " ").slice(0, 19))}</td>
          <td><strong>${escapeHtml(r.zone_name)}</strong></td>
          <td><strong>${r.occupancy}</strong></td>
          <td><span class="badge ${r.occupancy > 0 ? "badge-emerald" : "badge-blue"}">${r.occupancy > 0 ? "OCCUPIED" : "EMPTY"}</span></td>
          <td>${escapeHtml(r.camera_status || "N/A")}</td>
          <td><span class="badge ${r.source === "LAPTOP_WEBCAM" ? "badge-emerald" : "badge-slate"}">${escapeHtml(r.source)}</span></td>
          <td>${Math.round((r.confidence || 0) * 100)}%</td>
        </tr>
      `).join("") || `<tr><td colspan="7" style="text-align:center;color:#94a3b8;">No occupancy records yet.</td></tr>`;
    }

    const cvRep = await apiFetch(`/api/webcam/cv-report?zone_id=${zoneId}&limit=30`);
    const cvTbody = document.getElementById("webcam-cv-report-tbody");
    if (cvTbody) {
      const obs = cvRep.observations || [];
      cvTbody.innerHTML = obs.map((o) => {
        const appsTxt = (o.detected_appliances || []).map((a) => `${a.category}`).join(", ") || "None";
        return `
          <tr>
            <td>${escapeHtml((o.recorded_at || "").replace("T", " ").slice(0, 19))}</td>
            <td><strong>${escapeHtml(o.zone_name)}</strong></td>
            <td><strong>${o.total_people}</strong> (${o.front_count}/${o.middle_count}/${o.back_count}/${o.teacher_count ?? 0})</td>
            <td><span class="badge ${o.light_status === "ON" ? "badge-amber" : o.light_status === "OFF" ? "badge-blue" : "badge-slate"}">${escapeHtml(o.light_status)}</span> (${Math.round((o.light_confidence || 0) * 100)}%)</td>
            <td><span class="badge ${o.fan_status === "ROTATING" ? "badge-cyan" : "badge-slate"}">${escapeHtml(o.fan_status)}</span></td>
            <td>${escapeHtml(appsTxt)}</td>
            <td style="color:${o.cv_wastage_alert ? "#fcd34d" : "#6ee7b7"};">${escapeHtml(o.cv_wastage_alert || "None")}</td>
          </tr>
        `;
      }).join("") || `<tr><td colspan="7" style="text-align:center;color:#94a3b8;">No CV observations logged yet. Start camera to capture.</td></tr>`;
    }

    // Load Zone CV config & heatmap if not editing config inputs
    const cfgForm = document.getElementById("form-zone-cv-config");
    if (cfgForm && !cfgForm.contains(document.activeElement)) {
      const cfgRes = await apiFetch(`/api/webcam/zone-config?zone_id=${zoneId}`);
      const c = cfgRes.config || {};
      document.getElementById("cfg-middle-y").value = c.middle_y_min ?? 0.33;
      document.getElementById("cfg-front-y").value = c.front_y_min ?? 0.66;
      document.getElementById("cfg-teacher-xmax").value = c.teacher_x_max ?? 0.30;
      document.getElementById("cfg-teacher-ymin").value = c.teacher_y_min ?? 0.55;
      document.getElementById("cfg-win-x2").value = c.window_roi?.x2 ?? 0.28;
      document.getElementById("cfg-daylight-thresh").value = c.daylight_threshold ?? 155;
      if (!WEBCAM_STATE.running && cfgRes.heatmap_grid && window.drawMiniHeatmap) {
        window.drawMiniHeatmap(document.getElementById("webcam-heatmap-canvas"), cfgRes.heatmap_grid);
      }
    }
  } catch (e) {
    console.error(e);
  }
};

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("btn-webcam-start")?.addEventListener("click", startLaptopWebcam);
  document.getElementById("btn-webcam-stop")?.addEventListener("click", () => stopLaptopWebcam("Disconnected"));
  document.getElementById("webcam-zone-select")?.addEventListener("change", () => window.renderWebcamView());
  document.getElementById("btn-refresh-webcam-report")?.addEventListener("click", () => window.renderWebcamView());

  document.getElementById("form-zone-cv-config")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const zoneId = Number(document.getElementById("webcam-zone-select")?.value || 1);
    try {
      await apiFetch("/api/webcam/zone-config", {
        method: "POST",
        body: {
          zone_id: zoneId,
          middle_y_min: Number(document.getElementById("cfg-middle-y").value),
          front_y_min: Number(document.getElementById("cfg-front-y").value),
          teacher_x_max: Number(document.getElementById("cfg-teacher-xmax").value),
          teacher_y_min: Number(document.getElementById("cfg-teacher-ymin").value),
          window_roi: { x1: 0.02, y1: 0.10, x2: Number(document.getElementById("cfg-win-x2").value), y2: 0.65 },
          daylight_threshold: Number(document.getElementById("cfg-daylight-thresh").value),
        },
      });
      showToast("Saved classroom zone boundaries & daylight ROI.");
      window.renderWebcamView();
    } catch (err) {
      showToast(err.message, true);
    }
  });
});
