const state = { cases: [], selected: null };

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function badge(status) {
  return `<span class="badge ${esc(status.toLowerCase())}">${esc(status)}</span>`;
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

async function loadCases() {
  state.cases = await api("/api/cases");
  document.getElementById("case-count").textContent = state.cases.length;
  const list = document.getElementById("case-list");
  list.innerHTML = state.cases
    .map(
      (item) => `
      <button class="case-item ${state.selected === item.case_id ? "active" : ""}" data-id="${esc(item.case_id)}">
        <div class="case-title">${esc(item.title)}</div>
        <div class="case-meta"><span class="wf">${esc(item.workflow_type)}</span>${badge(item.status)}</div>
        <div class="case-summary">${esc(item.decision)} · ${esc(item.summary)}</div>
      </button>`
    )
    .join("");
  list.querySelectorAll(".case-item").forEach((element) => {
    element.addEventListener("click", () => openCase(element.dataset.id));
  });
}

async function openCase(caseId) {
  state.selected = caseId;
  const detail = await api(`/api/cases/${encodeURIComponent(caseId)}`);
  renderDetail(detail);
  await loadCases();
}

async function performAction(caseId, action) {
  const body = { action: action.kind };
  if (action.kind === "RESOLVE") {
    const value = window.prompt(`${action.label}\n\n${action.description || ""}`);
    if (value === null || value.trim() === "") return;
    body.field = action.field;
    body.value = value.trim();
  } else if (action.kind === "APPROVE" || action.kind === "REJECT") {
    const note = window.prompt(`Optional note for the ${action.kind.toLowerCase()} action:`, "");
    if (note === null) return;
    if (note.trim()) body.note = note.trim();
  }
  try {
    const detail = await api(`/api/cases/${encodeURIComponent(caseId)}/actions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    renderDetail(detail);
    await loadCases();
  } catch (error) {
    window.alert(error.message);
  }
}

function renderDetail(detail) {
  const record = detail.case;
  const run = detail.run;
  const actions = detail.actions;

  const findings = run.findings
    .map(
      (finding) => `
      <tr>
        <td><code>${esc(finding.rule_id)}</code>${finding.subject ? `<div class="muted">${esc(finding.subject)}</div>` : ""}</td>
        <td><span class="status ${esc(finding.status.toLowerCase())}">${esc(finding.status)}</span></td>
        <td>${esc(finding.severity)}</td>
        <td>${esc(finding.message)}</td>
        <td class="num">${esc(finding.expected ?? "—")}</td>
        <td class="num">${esc(finding.observed ?? "—")}</td>
      </tr>`
    )
    .join("");

  const rfis = run.rfis.length
    ? run.rfis
        .map(
          (rfi) => `<li><code>${esc(rfi.rule_id)}</code> ${esc(rfi.question)} <span class="muted">[${rfi.missing_fields.map(esc).join(", ")}]</span></li>`
        )
        .join("")
    : '<li class="muted">None</li>';

  const metrics = Object.entries(run.metrics)
    .map(
      ([label, value]) => `
      <div class="metric">
        <div class="metric-label">${esc(label)}</div>
        <div class="metric-value">${esc(value)}</div>
      </div>`
    )
    .join("");

  const flags = run.flags.length
    ? run.flags.map((flag) => `<span class="flag">${esc(flag)}</span>`).join("")
    : '<span class="muted">No flags</span>';

  const events =
    record.events
      .map(
        (event) => `<li><span class="muted">${esc(event.at)}</span> <strong>${esc(event.action)}</strong> ${esc(event.detail)}</li>`
      )
      .join("") || '<li class="muted">No events yet</li>';

  const actionButtons = actions
    .map((action) => `<button class="action ${esc(action.kind.toLowerCase())}">${esc(action.label)}</button>`)
    .join("");

  document.getElementById("detail").innerHTML = `
    <div class="detail-head">
      <div>
        <h2 class="detail-title">${esc(record.title)}</h2>
        <div class="detail-sub">${esc(record.case_id)} · ${esc(record.workflow_type)} · updated ${esc(record.updated_at)}</div>
      </div>
      ${badge(record.status)}
    </div>
    <div class="decision-row">
      <span class="decision">${esc(run.decision)}</span>
      ${flags}
    </div>
    <div class="metrics">${metrics}</div>
    <h3>Findings</h3>
    <table>
      <thead><tr><th>Rule</th><th>Status</th><th>Severity</th><th>Message</th><th>Expected</th><th>Observed</th></tr></thead>
      <tbody>${findings || '<tr><td colspan="6" class="muted">No findings</td></tr>'}</tbody>
    </table>
    <h3>Requests for information</h3>
    <ul class="rfi-list">${rfis}</ul>
    <h3>Audit trail</h3>
    <ul class="event-list">${events}</ul>
    <div class="actions">${actionButtons}</div>`;

  document.querySelectorAll(".action").forEach((button, index) => {
    button.addEventListener("click", () => performAction(record.case_id, actions[index]));
  });
}

loadCases()
  .then(() => {
    if (state.cases.length) openCase(state.cases[0].case_id);
  })
  .catch((error) => {
    document.getElementById("detail").innerHTML = `<div class="empty">${esc(error.message)}</div>`;
  });
