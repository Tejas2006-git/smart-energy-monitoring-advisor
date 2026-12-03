/* AI Saving Advisor recommendations and interactive chat assistant */

const ADVISOR_CATEGORIES = [
  "ALL",
  "Immediate Savings",
  "Standby Waste",
  "Occupancy Optimization",
  "High Consumption",
  "Scheduling Improvements",
  "Sustainability Suggestions",
];

window.setRecCategory = function setRecCategory(cat) {
  APP_STATE.recCategoryFilter = cat;
  window.renderAdvisorView();
};

window.renderAdvisorView = function renderAdvisorView() {
  const recs = APP_STATE.dashboard?.recommendations || [];
  const pillsEl = document.getElementById("rec-category-pills");
  const listEl = document.getElementById("recommendations-list");
  if (!pillsEl || !listEl) return;

  pillsEl.innerHTML = ADVISOR_CATEGORIES.map((cat) => {
    const active = APP_STATE.recCategoryFilter === cat;
    return `<button class="btn btn-sm ${active ? "btn-primary" : ""}" onclick="setRecCategory('${escapeHtml(cat)}')">${escapeHtml(cat)}</button>`;
  }).join("");

  const filtered = APP_STATE.recCategoryFilter === "ALL"
    ? recs
    : recs.filter((r) => r.category === APP_STATE.recCategoryFilter);

  listEl.innerHTML = filtered.length
    ? filtered.map((r) => `
      <div class="kpi-card" style="padding:14px 16px;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
          <div style="display:flex;align-items:center;gap:7px;">
            ${severityBadge(r.priority)}
            <span class="badge badge-cyan">${escapeHtml(r.category)}</span>
            <strong style="font-size:13.5px;">${escapeHtml(r.title)}</strong>
          </div>
          <span class="badge badge-emerald">Save ${Number(r.estimated_power_savings_w).toFixed(0)} W · ₹${Number(r.estimated_cost_savings).toFixed(2)}/day</span>
        </div>
        <div style="font-size:12px;color:#cbd5e1;margin-bottom:5px;"><strong>Reason:</strong> ${escapeHtml(r.reason)}</div>
        <div style="font-size:12px;color:#6ee7b7;margin-bottom:6px;"><strong>Action:</strong> ${escapeHtml(r.suggested_action)}</div>
        <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;color:#94a3b8;">
          <span>Target: <strong>${escapeHtml(r.zone_name || "Campus-Wide")}</strong>${r.appliance_name ? " · " + escapeHtml(r.appliance_name) : ""} · Confidence: <strong>${Math.round((r.confidence || 0.88) * 100)}%</strong></span>
          <span>Est. Energy Savings: <strong>${Number(r.estimated_kwh_savings).toFixed(3)} kWh/day</strong></span>
        </div>
      </div>
    `).join("")
    : `<div style="padding:20px;text-align:center;color:#94a3b8;">No recommendations in this category right now.</div>`;
};

function appendChatMessage(role, text) {
  const box = document.getElementById("advisor-chat-box");
  if (!box) return;
  const msg = document.createElement("div");
  msg.className = `chat-msg ${role}`;
  // Safely escape HTML while preserving bold **...** formatting cleanly
  const safe = escapeHtml(text).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  msg.innerHTML = safe;
  box.appendChild(msg);
  box.scrollTop = box.scrollHeight;
}

window.askPresetQuestion = function askPresetQuestion(q) {
  const inp = document.getElementById("advisor-chat-input");
  if (inp) inp.value = q;
  submitAdvisorQuestion(q);
};

async function submitAdvisorQuestion(q) {
  const clean = (q || "").trim();
  if (!clean) return;
  appendChatMessage("user", clean);
  try {
    const res = await apiFetch("/api/advisor/chat", {
      method: "POST",
      body: { question: clean },
    });
    appendChatMessage("bot", `${res.answer}\n\n[${res.engine}]`);
  } catch (err) {
    appendChatMessage("bot", `Could not process query: ${err.message}`);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("btn-regen-recs")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/recommendations/generate", { method: "POST" });
      showToast(`Generated ${res.count} actionable recommendations.`);
      refreshCoreTelemetry(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("form-advisor-chat")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = document.getElementById("advisor-chat-input");
    const q = inp.value;
    inp.value = "";
    await submitAdvisorQuestion(q);
  });
});
