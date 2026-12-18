const state = { cases: [], selected: null, detail: null, findingsFilter: "all" };

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function badge(status) {
  const cls = esc(status.toLowerCase().replaceAll(" ", "_"));
  return `<span class="badge ${cls}">${esc(status)}</span>`;
}

function formatTokens(count) {
  if (!Number.isFinite(count)) return String(count);
  if (count >= 1_000_000) return `${(count / 1_000_000).toFixed(1)}M`;
  if (count >= 1_000) return `${(count / 1_000).toFixed(1)}K`;
  return String(count);
}

const EXCEPTION_STATUSES = new Set(["VARIANCE", "UNSATISFIED", "MISSING_DATA", "ESCALATED", "REJECT"]);
const SEVERITY_RANK = { BLOCKER: 0, WARNING: 1, INFO: 2 };

function isException(finding) {
  return EXCEPTION_STATUSES.has(finding.status);
}

function sortedFindings(findings) {
  return [...findings].sort((a, b) => {
    const exception = Number(isException(b)) - Number(isException(a));
    if (exception) return exception;
    const severity = (SEVERITY_RANK[a.severity] ?? 9) - (SEVERITY_RANK[b.severity] ?? 9);
    if (severity) return severity;
    return String(a.rule_id).localeCompare(String(b.rule_id));
  });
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
        <div class="case-meta"><span class="wf">${esc(item.workflow_type.replaceAll("_", " "))}</span>${badge(item.status)}</div>
        <div class="case-summary">${esc(item.summary_line || item.summary)}</div>
      </button>`
    )
    .join("");
  list.querySelectorAll(".case-item").forEach((element) => {
    element.addEventListener("click", () => openCase(element.dataset.id));
  });
}

async function openCase(caseId) {
  state.selected = caseId;
  state.findingsFilter = "all";
  const detail = await api(`/api/cases/${encodeURIComponent(caseId)}`);
  renderDetail(detail);
  await loadCases();
}

async function submitAction(caseId, action, value = null, note = null) {
  const body = { action: action.kind };
  if (action.kind === "RESOLVE") {
    body.field = action.field;
    body.value = value;
  } else if (note) {
    body.note = note;
  }
  try {
    const detail = await api(`/api/cases/${encodeURIComponent(caseId)}/actions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    closeModal();
    renderDetail(detail);
    await loadCases();
  } catch (error) {
    window.alert(error.message);
  }
}

function performAction(record, action) {
  if (action.kind === "RESOLVE") {
    openResolveModal(record, state.detail.run, action);
    return;
  }
  const note = window.prompt(`Optional note for the ${action.kind.toLowerCase()} action:`, "");
  if (note === null) return;
  submitAction(record.case_id, action, null, note.trim() || null);
}

function evidenceBlock(evidence) {
  if (!evidence) return "";
  return `<figure class="evidence">
    <figcaption><span class="pill small">${esc(evidence.source_doc_id)} · p.${esc(evidence.page_number)}</span> ${esc(evidence.label)}</figcaption>
    <blockquote>${esc(evidence.evidence_span)}</blockquote>
  </figure>`;
}

function openModal(html) {
  const root = document.getElementById("modal-root");
  root.innerHTML = `<div class="modal-overlay"><div class="modal" role="dialog" aria-modal="true">${html}</div></div>`;
  const overlay = root.querySelector(".modal-overlay");
  overlay.addEventListener("click", (event) => {
    if (event.target === overlay) closeModal();
  });
  root.querySelectorAll("[data-close]").forEach((button) => {
    button.addEventListener("click", closeModal);
  });
}

function closeModal() {
  document.getElementById("modal-root").innerHTML = "";
}

function openResolveModal(record, run, action) {
  const evidence = run.evidence.length
    ? run.evidence.map(evidenceBlock).join("")
    : '<p class="muted">No source evidence attached to this case.</p>';
  const extracted = Object.entries(run.metrics)
    .map(([label, value]) => `<div class="kv"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`)
    .join("");
  openModal(`
    <div class="modal-head">
      <h3>${esc(action.label)}</h3>
      <button class="icon-button" data-close aria-label="Close">×</button>
    </div>
    <p class="muted">${esc(action.description || "")}</p>
    <div class="modal-grid">
      <section>
        <h4>Source evidence</h4>
        ${evidence}
      </section>
      <section>
        <h4>Extracted values</h4>
        <div class="kv-list">${extracted || '<p class="muted">No extracted values.</p>'}</div>
        ${
          action.requires_value === false
            ? '<p class="muted">No value needed: this action generates the missing record from the prior draw.</p>'
            : `<label class="field-label" for="resolve-value">Corrected value for <code>${esc(action.field)}</code></label>
               <input id="resolve-value" class="text-input" autocomplete="off" />`
        }
      </section>
    </div>
    <div class="modal-actions">
      <button class="action" data-close>Cancel</button>
      <button class="action resolve" data-submit>Apply &amp; re-run</button>
    </div>
  `);
  const input = document.getElementById("resolve-value");
  if (input) input.focus();
  document.querySelector("[data-submit]").addEventListener("click", () => {
    const value = input ? input.value.trim() : null;
    if (input && !value) {
      input.focus();
      return;
    }
    submitAction(record.case_id, action, value);
  });
  if (input) {
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") document.querySelector("[data-submit]").click();
    });
  }
}

function openEvidenceModal(finding) {
  openModal(`
    <div class="modal-head">
      <h3>${esc(finding.rule_id)}${finding.subject ? ` · ${esc(finding.subject)}` : ""}</h3>
      <button class="icon-button" data-close aria-label="Close">×</button>
    </div>
    <p>${esc(finding.message)}</p>
    ${evidenceBlock(finding.evidence)}
    <div class="modal-actions"><button class="action" data-close>Close</button></div>
  `);
}

function findingRow(finding, index) {
  const clickable = finding.evidence ? " clickable" : "";
  return `
    <tr class="${clickable}" data-finding="${index}">
      <td><code>${esc(finding.rule_id)}</code>${finding.subject ? `<div class="muted">${esc(finding.subject)}</div>` : ""}</td>
      <td><span class="status ${esc(finding.status.toLowerCase())}">${esc(finding.status)}</span></td>
      <td>${esc(finding.severity)}</td>
      <td>${esc(finding.message)}</td>
      <td class="num">${esc(finding.expected ?? "—")}</td>
      <td class="num">${esc(finding.observed ?? "—")}</td>
    </tr>`;
}

function rfiItem(rfi) {
  return `<li>
    <code>${esc(rfi.rule_id)}</code> ${esc(rfi.question)}
    <span class="muted">[${rfi.missing_fields.map(esc).join(", ")}]</span>
    ${rfi.evidence ? `<div class="rfi-evidence">${esc(rfi.evidence.source_doc_id)} · p.${esc(rfi.evidence.page_number)}: “${esc(rfi.evidence.evidence_span)}”</div>` : ""}
  </li>`;
}

function renderDetail(detail) {
  state.detail = detail;
  const record = detail.case;
  const run = detail.run;
  const actions = detail.actions;

  const findings = sortedFindings(run.findings);
  const exceptions = findings.filter(isException);
  const visible =
    state.findingsFilter === "exceptions" ? exceptions : findings;
  const findingRows = visible
    .map((finding) => findingRow(finding, findings.indexOf(finding)))
    .join("");

  const rfis = run.rfis.length
    ? run.rfis.map(rfiItem).join("")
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

  const blockers = run.findings.filter((finding) => finding.severity === "BLOCKER").length;
  const headline =
    blockers && record.status === "NEEDS_HITL" ? "HOLD_EXCEPTION" : run.decision;
  const decisionPills = blockers
    ? `<span class="flag blocker">${blockers} BLOCKER${blockers === 1 ? "" : "S"}</span>`
    : run.flags.length
      ? run.flags.map((flag) => `<span class="flag">${esc(flag)}</span>`).join("")
      : '<span class="muted">No flags</span>';

  const routing = run.routing
    ? `<span class="pill routing" title="Estimated prompt size selects the tier; ≥100K tokens routes to the long-context model.">Routed: ${esc(run.routing.tier)} · ${esc(run.routing.model)} · ~${formatTokens(run.routing.estimated_tokens)} tokens</span>`
    : "";

  const events =
    record.events
      .map(
        (event) => `<li><span class="muted">${esc(event.at)}</span> <strong>${esc(event.action)}</strong> ${esc(event.detail)}</li>`
      )
      .join("") || '<li class="muted">No events yet</li>';

  const actionButtons = actions
    .map(
      (action) =>
        `<button class="action ${esc(action.kind.toLowerCase())}" data-action="${esc(action.action_id)}">${esc(action.label)}</button>`
    )
    .join("");

  document.getElementById("detail").innerHTML = `
    <div class="detail-head">
      <div>
        <h2 class="detail-title">${esc(record.title)}</h2>
        <div class="detail-sub">${esc(record.case_id)} · ${esc(record.workflow_type.replaceAll("_", " "))} · updated ${esc(record.updated_at)} ${routing}</div>
      </div>
      ${badge(record.status)}
    </div>
    <div class="decision-row">
      <span class="decision">${esc(headline)}</span>
      ${decisionPills}
    </div>
    <div class="metrics">${metrics}</div>
    <div class="section-head">
      <h3>Findings</h3>
      <div class="toggle">
        <button class="${state.findingsFilter === "exceptions" ? "active" : ""}" data-filter="exceptions">Exceptions only (${exceptions.length})</button>
        <button class="${state.findingsFilter === "all" ? "active" : ""}" data-filter="all">All checks (${findings.length})</button>
      </div>
    </div>
    <table>
      <thead><tr><th>Rule</th><th>Status</th><th>Severity</th><th>Message</th><th>Expected</th><th>Observed</th></tr></thead>
      <tbody>${findingRows || '<tr><td colspan="6" class="muted">No findings</td></tr>'}</tbody>
    </table>
    <h3>Requests for information</h3>
    <ul class="rfi-list">${rfis}</ul>
    <h3>Audit trail</h3>
    <ul class="event-list">${events}</ul>
    <div class="actions">${actionButtons || '<span class="muted">No actions: this case is a deterministic auto-rejection and is read-only.</span>'}</div>`;

  document.querySelectorAll("[data-filter]").forEach((button) => {
    button.addEventListener("click", () => {
      state.findingsFilter = button.dataset.filter;
      renderDetail(state.detail);
    });
  });
  document.querySelectorAll("tr.clickable").forEach((row) => {
    row.addEventListener("click", () => openEvidenceModal(findings[Number(row.dataset.finding)]));
  });
  document.querySelectorAll(".action[data-action]").forEach((button) => {
    const action = actions.find((item) => item.action_id === button.dataset.action);
    button.addEventListener("click", () => performAction(record, action));
  });
}

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeModal();
});

loadCases()
  .then(() => {
    if (state.cases.length) openCase(state.cases[0].case_id);
  })
  .catch((error) => {
    document.getElementById("detail").innerHTML = `<div class="empty">${esc(error.message)}</div>`;
  });
