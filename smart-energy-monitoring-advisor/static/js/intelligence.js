/* Campus Command Centre, Timetable Intelligence, and Classroom Energy Efficiency Score */

window.drawMiniHeatmap = function drawMiniHeatmap(canvas, grid) {
  if (!canvas || !grid || !grid.length) return;
  const ctx = canvas.getContext("2d");
  const rows = grid.length;
  const cols = grid[0].length || 12;
  const cw = canvas.width / cols;
  const ch = canvas.height / rows;
  ctx.clearRect(0, 0, canvas.width, canvas.height);

  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const val = Number(grid[r][c] || 0);
      let color = "rgba(15, 23, 42, 0.9)";
      if (val > 0.75) color = "rgba(244, 63, 94, 0.88)";
      else if (val > 0.45) color = "rgba(245, 158, 11, 0.82)";
      else if (val > 0.15) color = "rgba(16, 185, 129, 0.72)";
      else if (val > 0.02) color = "rgba(6, 182, 212, 0.40)";
      ctx.fillStyle = color;
      ctx.fillRect(c * cw + 1, r * ch + 1, Math.max(1, cw - 2), Math.max(1, ch - 2));
    }
  }
};

window.renderCommandCentreView = async function renderCommandCentreView() {
  const gridEl = document.getElementById("cc-classrooms-grid");
  if (!gridEl) return;

  const params = new URLSearchParams();
  const z = document.getElementById("cc-zone-filter")?.value;
  const b = document.getElementById("cc-building-filter")?.value;
  const d = document.getElementById("cc-date-filter")?.value;
  const s = document.getElementById("cc-severity-filter")?.value;
  if (z) params.set("zone_id", z);
  if (b) params.set("building", b);
  if (d) params.set("date", d);
  if (s) params.set("severity", s);

  try {
    const res = await apiFetch(`/api/command-centre?${params.toString()}`);
    const eff = res.efficiency || {};
    const proj = res.projected_savings || {};
    const sum = res.summary || {};

    document.getElementById("cc-total-rooms").textContent = sum.total_classrooms ?? 0;
    document.getElementById("cc-total-occ").textContent = `Occupancy: ${sum.current_occupancy ?? 0} (OBSERVED)`;
    document.getElementById("cc-daily-kwh").textContent = `${Number(sum.estimated_daily_kwh ?? 0).toFixed(3)} kWh`;
    document.getElementById("cc-daily-cost").textContent = `Est. Cost: ₹${Number(sum.estimated_daily_cost_inr ?? 0).toFixed(2)} (SIMULATED)`;
    document.getElementById("cc-carbon-kg").textContent = `${Number(sum.today_co2_emitted_kg ?? 0).toFixed(2)} kg`;
    document.getElementById("cc-carbon-avoided").textContent = `Avoided: ${Number(sum.today_co2_avoided_kg ?? 0).toFixed(2)} kg (ESTIMATED)`;
    document.getElementById("cc-avg-score").textContent = `${eff.campus_average_score ?? 0} / 100`;
    document.getElementById("cc-best-room").textContent = eff.best_performing?.zone_name || "--";
    document.getElementById("cc-best-score").textContent = `Score: ${eff.best_performing?.score ?? "--"} (${eff.best_performing?.grade ?? "-"})`;
    document.getElementById("cc-highest-waste").textContent = sum.highest_wastage_zone || "None";
    document.getElementById("cc-worst-score").textContent = `Needs improvement: ${eff.requires_improvement?.zone_name ?? "--"} (${eff.requires_improvement?.score ?? "--"})`;
    document.getElementById("cc-alerts-count").textContent = (res.alerts || []).length;
    document.getElementById("cc-proj-inr").textContent = `₹${proj.projected_monthly_cost_inr ?? 0}/mo`;
    document.getElementById("cc-proj-kwh").textContent = `${proj.projected_monthly_kwh ?? 0} kWh projected (not actual)`;

    const rooms = res.classrooms || [];
    gridEl.innerHTML = rooms.map((c) => {
      const zc = c.zone_counts || {};
      const scoreColor = c.efficiency_score >= 85 ? "#6ee7b7" : c.efficiency_score >= 65 ? "#fcd34d" : "#fda4af";
      return `
        <div class="glass-card" style="padding:14px;">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
            <div>
              <strong style="font-size:14px;">${escapeHtml(c.zone_name)}</strong>
              <div style="font-size:10.5px;color:#94a3b8;">${escapeHtml(c.building)} · ${escapeHtml(c.schedule_status)}</div>
            </div>
            <span class="badge badge-slate" style="color:${scoreColor};font-size:12px;">${c.efficiency_score}/100 (${c.efficiency_grade})</span>
          </div>
          <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:6px;font-size:11px;margin-bottom:8px;">
            <div>Occ: <strong>${c.occupancy}</strong></div>
            <div>Power: <strong style="color:#67e8f9;">${c.power_watts.toFixed(0)}W</strong></div>
            <div>Light: <strong>${escapeHtml(c.light_status)}</strong></div>
            <div>Fan: <strong>${escapeHtml(c.fan_status)}</strong></div>
            <div>Daylight: <strong>${escapeHtml(c.daylight_status)}</strong></div>
            <div>F/M/B/T: <strong>${zc.front}/${zc.middle}/${zc.back}/${zc.teacher}</strong></div>
          </div>
          <canvas id="cc-hm-${c.zone_id}" width="240" height="72" style="width:100%;height:72px;border-radius:8px;background:#060b18;border:1px solid rgba(148,163,184,0.14);"></canvas>
        </div>
      `;
    }).join("") || `<div style="color:#94a3b8;">No classrooms match selected filters.</div>`;

    rooms.forEach((c) => {
      drawMiniHeatmap(document.getElementById(`cc-hm-${c.zone_id}`), c.heatmap_grid);
    });

    const alertsEl = document.getElementById("cc-alerts-list");
    if (alertsEl) {
      const als = res.alerts || [];
      alertsEl.innerHTML = als.length
        ? als.map((a) => {
          const ev = a.evidence || {};
          return `
          <div style="padding:9px 11px;border-radius:9px;background:rgba(244,63,94,0.10);border:1px solid rgba(244,63,94,0.3);font-size:12px;">
            <div style="display:flex;justify-content:space-between;margin-bottom:3px;">
              <strong>${escapeHtml(a.zone_name)} · ${escapeHtml(a.anomaly_type)}</strong>
              <span><span class="badge badge-cyan">${ev.confidence_pct ?? 80}% conf</span> ${severityBadge(a.severity)}</span>
            </div>
            <div>${escapeHtml(a.description)}</div>
            <div style="font-size:11px;color:#cbd5e1;margin-top:3px;">${escapeHtml(ev.observed || "")}</div>
            <div style="color:#fcd34d;font-size:11px;margin-top:3px;">
              Duration: ${Math.round((a.duration_seconds || 0) / 60)} min · Est. Loss (SIM): ₹${Number(a.estimated_wasted_cost || 0).toFixed(2)} · ${escapeHtml(a.recommended_action)}
            </div>
          </div>
        `;
        }).join("")
        : `<div style="color:#6ee7b7;font-size:12px;">No active alerts matching filters.</div>`;
    }

    const recsEl = document.getElementById("cc-recs-list");
    if (recsEl) {
      const recs = res.recommendations || [];
      recsEl.innerHTML = recs.length
        ? recs.map((r) => `
          <div style="padding:9px 11px;border-radius:9px;background:rgba(16,185,129,0.10);border:1px solid rgba(16,185,129,0.26);font-size:12px;">
            <div style="display:flex;justify-content:space-between;margin-bottom:3px;">
              <strong>${escapeHtml(r.title)}</strong>
              <span class="badge badge-emerald">Save ${Number(r.estimated_power_savings_w).toFixed(0)}W · ${Math.round((r.confidence || 0.85) * 100)}% conf</span>
            </div>
            <div style="color:#cbd5e1;"><strong>Why:</strong> ${escapeHtml(r.reason)}</div>
            <div style="color:#6ee7b7;margin-top:2px;"><strong>Action:</strong> ${escapeHtml(r.suggested_action)}</div>
          </div>
        `).join("")
        : `<div style="color:#94a3b8;font-size:12px;">No recommendations matching filters.</div>`;
    }
  } catch (e) {
    console.error(e);
  }
};

window.saveManualTtOcc = async function saveManualTtOcc(entryId) {
  const inp = document.getElementById(`tt-manual-${entryId}`);
  if (!inp) return;
  try {
    await apiFetch(`/api/timetables/${entryId}`, {
      method: "PATCH",
      body: { manual_occupancy_override: inp.value === "" ? null : Number(inp.value) },
    });
    showToast("Saved manual occupancy correction.");
    window.renderTimetableEfficiencyView();
  } catch (e) {
    showToast(e.message, true);
  }
};

window.deleteTimetableEntry = async function deleteTimetableEntry(entryId) {
  try {
    await apiFetch(`/api/timetables/${entryId}`, { method: "DELETE" });
    showToast("Removed timetable entry.");
    window.renderTimetableEfficiencyView();
  } catch (e) {
    showToast(e.message, true);
  }
};

window.renderTimetableEfficiencyView = async function renderTimetableEfficiencyView() {
  const effBody = document.getElementById("eff-scores-tbody");
  const ttBody = document.getElementById("timetable-tbody");
  if (!effBody || !ttBody) return;

  // Avoid breaking focus when editing manual occupancy correction input
  const activeEl = document.activeElement;
  const editingTt = activeEl && ttBody.contains(activeEl) && activeEl.tagName === "INPUT";

  try {
    const [eff, tt] = await Promise.all([apiFetch("/api/efficiency"), apiFetch("/api/timetables")]);

    document.getElementById("eff-formula-doc").textContent = eff.formula_documentation;
    document.getElementById("eff-campus-avg").textContent = `${eff.campus_average_score} / 100`;
    document.getElementById("eff-best-name").textContent = eff.best_performing?.zone_name || "--";
    document.getElementById("eff-best-val").textContent = `Score: ${eff.best_performing?.score ?? "--"} (Grade ${eff.best_performing?.grade ?? "-"})`;
    document.getElementById("eff-worst-name").textContent = eff.requires_improvement?.zone_name || "--";
    document.getElementById("eff-worst-val").textContent = `Score: ${eff.requires_improvement?.score ?? "--"} (Grade ${eff.requires_improvement?.grade ?? "-"})`;

    effBody.innerHTML = (eff.classrooms || []).map((c) => `
      <tr>
        <td><strong>${escapeHtml(c.zone_name)}</strong></td>
        <td><strong>${c.score}</strong></td>
        <td><span class="badge ${c.grade === "A" ? "badge-emerald" : c.grade === "B" ? "badge-cyan" : c.grade === "C" ? "badge-amber" : "badge-rose"}">${c.grade}</span></td>
        <td>-${c.penalties.empty_operation}</td>
        <td>-${c.penalties.wastage_standby}</td>
        <td>-${c.penalties.unnecessary_lighting}</td>
        <td>-${c.penalties.schedule_compliance}</td>
        <td>-${c.penalties.historical_excess}</td>
      </tr>
    `).join("");

    // Historical Efficiency Chart
    const hist = (eff.history || []).slice().reverse();
    const byZone = {};
    hist.forEach((h) => {
      if (!byZone[h.zone_name]) byZone[h.zone_name] = [];
      byZone[h.zone_name].push(h);
    });
    const palette = ["#10b981", "#06b6d4", "#3b82f6", "#f59e0b", "#f43f5e"];
    const labels = [...new Set(hist.map((h) => (h.recorded_at || "").slice(11, 19)))].slice(-12);
    const datasets = Object.keys(byZone).map((zname, idx) => ({
      label: zname,
      data: byZone[zname].slice(-12).map((p) => p.score),
      borderColor: palette[idx % palette.length],
      tension: 0.3,
    }));
    upsertChart("chart-efficiency-history", {
      type: "line",
      data: { labels, datasets },
      options: { responsive: true, maintainAspectRatio: false, animation: false, scales: { y: { min: 0, max: 100 } } },
    });

    if (!editingTt) {
      ttBody.innerHTML = (tt.timetables || []).map((e) => `
        <tr>
          <td><strong>${escapeHtml(e.zone_name)}</strong></td>
          <td>${escapeHtml(e.day_of_week)} · ${escapeHtml(e.start_time)}–${escapeHtml(e.end_time)}</td>
          <td>${escapeHtml(e.subject)}</td>
          <td>
            ${e.is_holiday ? `<span class="badge badge-rose">Holiday</span>` : e.is_free_period ? `<span class="badge badge-amber">Free Period</span>` : `<span class="badge badge-emerald">Class</span>`}
          </td>
          <td>
            <div style="display:flex;gap:4px;align-items:center;">
              <input id="tt-manual-${e.id}" type="number" min="0" class="form-control" style="width:66px;padding:3px 6px;" placeholder="Auto" value="${e.manual_occupancy_override ?? ""}" />
              <button class="btn btn-sm" onclick="saveManualTtOcc(${e.id})">Save</button>
            </div>
          </td>
          <td><button class="btn btn-danger btn-sm" onclick="deleteTimetableEntry(${e.id})">Delete</button></td>
        </tr>
      `).join("") || `<tr><td colspan="6" style="text-align:center;color:#94a3b8;">No schedules configured.</td></tr>`;
    }
  } catch (e) {
    console.error(e);
  }
};

document.addEventListener("DOMContentLoaded", () => {
  ["cc-zone-filter", "cc-building-filter", "cc-date-filter", "cc-severity-filter"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", () => window.renderCommandCentreView());
  });
  document.getElementById("btn-cc-refresh")?.addEventListener("click", () => window.renderCommandCentreView());
  document.getElementById("btn-refresh-eff")?.addEventListener("click", () => window.renderTimetableEfficiencyView());

  document.getElementById("form-add-timetable")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const manRaw = document.getElementById("tt-manual-occ").value.trim();
    try {
      await apiFetch("/api/timetables", {
        method: "POST",
        body: {
          zone_id: Number(document.getElementById("tt-zone-id").value),
          day_of_week: document.getElementById("tt-day").value,
          subject: document.getElementById("tt-subject").value,
          start_time: document.getElementById("tt-start").value,
          end_time: document.getElementById("tt-end").value,
          is_free_period: document.getElementById("tt-free").checked,
          is_holiday: document.getElementById("tt-holiday").checked,
          manual_occupancy_override: manRaw === "" ? null : Number(manRaw),
        },
      });
      document.getElementById("tt-subject").value = "";
      document.getElementById("tt-manual-occ").value = "";
      showToast("Timetable entry added.");
      window.renderTimetableEfficiencyView();
      refreshCoreTelemetry(false);
    } catch (err) {
      showToast(err.message, true);
    }
  });
});
