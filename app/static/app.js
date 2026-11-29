"use strict";

const $ = (s) => document.querySelector(s);
const state = { scan: null, charts: {}, tab: "checkup", month: null, monthData: null, editing: null };
const SEV = {
  critical: { icon: "◆", label: "Critical" },
  serious: { icon: "▲", label: "Serious" },
  warning: { icon: "●", label: "Warning" },
  info: { icon: "i", label: "Info" },
};
const money = (n) => "$" + Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 });
const money2 = (n) => "$" + Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (res.status === 401) { location.href = "/login"; throw new Error("Please log in."); }
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error(body.detail || body || res.statusText);
  return body;
}

// ---------------------------------------------------------------- account
const jsonOpts = (method, data) => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });

function showAccount(user) {
  state.user = user;
  $("#accountName").textContent = user.business + (user.is_admin ? " (admin)" : "");
  $("#accountEmail").textContent = user.email + (user.is_admin ? " · site admin" : "");
  $("#adminBtn").classList.toggle("hidden", !user.is_admin);
  $("#myPwRules").innerHTML = (user.password_rules || []).map((r) => `<li>${esc(r)}</li>`).join("");
  const nameInput = document.querySelector("#uploadForm [name=name]");
  if (nameInput && nameInput.value === "My business") nameInput.value = user.business;
}

function setupAccount() {
  const dlg = $("#accountDialog");
  const reset = () => { ["#businessMsg", "#passwordMsg", "#accountError"].forEach((s) => ($(s).textContent = "")); };
  const fail = (err) => ($("#accountError").textContent = err.message);
  $("#accountSettingsBtn").onclick = () => {
    $("#accountMenu").open = false; reset();
    $("#businessForm").business.value = state.user?.business || "";
    dlg.showModal();
  };
  $("#accountCloseBtn").onclick = () => dlg.close();
  $("#logoutBtn").onclick = async () => {
    await fetch("/auth/logout", { method: "POST" });
    location.href = "/login";
  };
  $("#businessForm").onsubmit = async (e) => {
    e.preventDefault(); reset();
    try {
      const r = await api("/auth/account", jsonOpts("PUT", { business: e.target.business.value }));
      showAccount(r.user); $("#businessMsg").textContent = "Saved.";
    } catch (err) { fail(err); }
  };
  $("#passwordForm").onsubmit = async (e) => {
    e.preventDefault(); reset();
    try {
      await api("/auth/password", jsonOpts("POST", { current: e.target.current.value, new: e.target.new.value }));
      e.target.reset(); $("#passwordMsg").textContent = "Password changed. Other devices were logged out.";
    } catch (err) { fail(err); }
  };
  $("#deleteForm").onsubmit = async (e) => {
    e.preventDefault(); reset();
    try {
      await api("/auth/delete-account", jsonOpts("POST", { password: e.target.password.value }));
      location.href = "/login";
    } catch (err) { fail(err); }
  };
  document.addEventListener("click", (e) => { if (!e.target.closest("#accountMenu")) $("#accountMenu").open = false; });
  setupAdmin();
}

function setupAdmin() {
  const dlg = $("#adminDialog");
  const list = (items) => `<ul class="rules">${items.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>`;
  async function load() {
    const r = await api("/api/admin/users");
    $("#adminUsers").innerHTML = r.users.map((u) => `<tr>
      <td>${esc(u.business)}${u.role === "admin" ? ' <span class="badge">admin</span>' : ""}</td>
      <td>${esc(u.email)}</td><td>${esc(u.created_at.slice(0, 10))}</td><td class="right">${u.scans}</td>
      <td class="right nowrap">${u.role === "admin" ? "" : `<button class="btn small" data-reset="${esc(u.id)}" data-email="${esc(u.email)}">Reset password</button>
        <button class="btn small danger" data-delete="${esc(u.id)}" data-email="${esc(u.email)}">Delete</button>`}</td></tr>`).join("");
    const k = r.rules;
    $("#adminRules").innerHTML = `<p><strong>Your password (admin):</strong></p>${list(k.admin)}
      <p><strong>Everyone else (regular users):</strong></p>${list(k.user)}
      <p><strong>Who can sign up:</strong> ${k.signups_open ? "anyone" : "nobody (sign-ups are closed)"}${
        k.email_domains.length ? ", only with emails ending in " + k.email_domains.map((d) => "@" + esc(d)).join(" or ") : ""}.</p>`;
  }
  $("#adminBtn").onclick = async () => {
    $("#accountMenu").open = false; $("#adminMsg").textContent = ""; $("#adminError").textContent = "";
    dlg.showModal();
    try { await load(); } catch (err) { $("#adminError").textContent = err.message; }
  };
  $("#adminCloseBtn").onclick = () => dlg.close();
  $("#adminUsers").onclick = async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    $("#adminMsg").textContent = ""; $("#adminError").textContent = "";
    try {
      if (b.dataset.reset) {
        if (!confirm(`Give ${b.dataset.email} a new temporary password? They will be logged out.`)) return;
        const r = await api(`/api/admin/users/${b.dataset.reset}/reset-password`, { method: "POST" });
        $("#adminMsg").innerHTML = `New temporary password for ${esc(r.email)}:<br><code class="temp-pw">${esc(r.temporary_password)}</code><br>Send it to them and ask them to change it under Account settings.`;
      } else if (b.dataset.delete) {
        if (!confirm(`Permanently delete ${b.dataset.email} and all of their books? This can't be undone.`)) return;
        await api(`/api/admin/users/${b.dataset.delete}`, { method: "DELETE" });
        $("#adminMsg").textContent = `Deleted ${b.dataset.email}.`;
        await load();
      }
    } catch (err) { $("#adminError").textContent = err.message; }
  };
}

// ---------------------------------------------------------------- navigation
async function loadScanList(selectId) {
  const scans = await api("/api/scans");
  const picker = $("#scanPicker");
  picker.innerHTML = scans.length
    ? scans.map((s) => `<option value="${esc(s.id)}">${esc(s.name)} (${s.open_issues} open)</option>`).join("")
    : `<option value="">No scans yet</option>`;
  if (selectId) picker.value = selectId;
  return scans;
}

function showUpload() {
  $("#dashView").classList.add("hidden");
  $("#uploadView").classList.remove("hidden");
}

async function openScan(id) {
  const scan = await api(`/api/scans/${id}`);
  if (state.scan?.id !== id) { state.month = null; state.monthData = null; }
  render(scan);
  showTab(state.tab);
}

// Re-render after any change and keep the scan picker's open-issue counts current.
function update(scan) {
  render(scan);
  loadScanList(scan.id);
  if (state.tab === "cleanup" && state.month) selectMonth(state.month);
}

function showTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tab").forEach((t) => {
    const on = t.dataset.tab === tab;
    t.classList.toggle("active", on); t.setAttribute("aria-selected", on);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== `tab-${tab}`));
  if (state.scan) history.replaceState(null, "", `#${state.scan.id}${tab === "checkup" ? "" : "/" + tab}`);
  if (tab === "checkup") Object.values(state.charts).forEach((c) => c.resize());
  if (tab === "cleanup" && state.scan) {
    const months = state.scan.months;
    if (!state.month || !months.some((m) => m.month === state.month)) {
      const firstOpen = months.find((m) => !m.closed && m.open_issues) || months.find((m) => !m.closed) || months[months.length - 1];
      state.month = firstOpen?.month || null;
    }
    if (state.month) selectMonth(state.month); else $("#monthDetail").innerHTML = "";
  }
}

async function onIssueClick(e) {
  const btn = e.target.closest("button[data-act]");
  if (!btn || !state.scan) return;
  const id = btn.dataset.id;
  if (btn.dataset.act === "ask") { sendChat(`Explain issue ${id} and whether I should approve the fix.`); return; }
  if (btn.dataset.act === "attach") { attachTo(btn.dataset.txn); return; }
  btn.disabled = true;
  try {
    let scan;
    if (btn.dataset.act === "bulk") {
      scan = await api(`/api/scans/${state.scan.id}/bulk-decision`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision: btn.dataset.decision || "approve", issue_ids: btn.dataset.ids.split(",") }) });
    } else if (btn.dataset.act === "close" || btn.dataset.act === "reopen") {
      if (btn.dataset.act === "close" && btn.dataset.warn && !confirm(btn.dataset.warn)) { btn.disabled = false; return; }
      scan = await api(`/api/scans/${state.scan.id}/months/${state.month}/${btn.dataset.act}`, { method: "POST" });
    } else {
      scan = await api(`/api/scans/${state.scan.id}/issues/${id}/decision`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ decision: btn.dataset.act }) });
    }
    update(scan);
  } catch (err) { alert(err.message); btn.disabled = false; }
}

// ---------------------------------------------------------------- rendering
function render(scan) {
  state.scan = scan;
  $("#uploadView").classList.add("hidden");
  $("#dashView").classList.remove("hidden");
  const s = scan.summary;
  $("#scanName").textContent = scan.name;
  $("#scanMeta").textContent =
    `Data through ${s.as_of} · ${s.counts.bank} bank lines, ${s.counts.ledger} ledger entries, ${s.counts.invoices} invoices`;

  $("#kScore").textContent = `${s.health_score}/100`;
  $("#kScoreSub").textContent = s.health_score >= 85 ? "In good shape" : s.health_score >= 60 ? "Needs attention" : "Needs work soon";
  $("#kOpen").textContent = s.open_issues;
  $("#kSev").innerHTML = `<div class="sev-list">${Object.entries(s.by_severity).filter(([, n]) => n)
    .map(([k, n]) => badge(k, `${n} ${SEV[k].label.toLowerCase()}`)).join("")}</div>`;
  $("#kStake").textContent = money(s.amount_at_stake);
  $("#kDone").textContent = s.approved + s.rejected;
  $("#kDoneSub").textContent = `${s.approved} approved, ${s.rejected} rejected`;

  $("#exportMenu").innerHTML = ["ledger", "bank", "invoices", "audit"]
    .filter((k) => k === "audit" || s.counts[k])
    .map((k) => `<a href="/api/scans/${scan.id}/export/${k}">${k === "audit" ? "Audit log" : k[0].toUpperCase() + k.slice(1)} (CSV)</a>`).join("");

  const fCheck = $("#fCheck"), cur = fCheck.value;
  fCheck.innerHTML = `<option value="">All types</option>` +
    [...new Map(scan.issues.map((i) => [i.check, i])).keys()]
      .map((c) => `<option value="${c}">${esc(labelFor(c))}</option>`).join("");
  fCheck.value = cur;

  renderCharts(s);
  renderIssues();
  renderAudit(scan.audit);
  renderExpenses();
  renderMonths();
  renderChat(scan.chat);
  $("#llmStatus").textContent = scan.llm.configured
    ? `Powered by ${scan.llm.model}. It sees your scan results, not your login or bank.`
    : "No AI key configured, so answers come from a built-in summary. Add LLM_API_KEY for full conversations.";
}

function labelFor(check) {
  const found = state.scan.summary.by_check.find((b) => b.check === check);
  return found ? found.label : ({ duplicate: "Duplicate entries", uncategorized: "Uncategorized",
    miscategorized: "Inconsistent categories", unreconciled: "Bank vs. books mismatch",
    anomaly: "Unusual amounts", invoice: "Invoice problems", receipt: "Receipts" }[check] || check);
}

function badge(sev, text) {
  return `<span class="badge sev-${sev}"><span aria-hidden="true" style="color:var(--sev)">${SEV[sev].icon}</span>${esc(text ?? SEV[sev].label)}</span>`;
}

function renderIssues() {
  const sev = $("#fSeverity").value, chk = $("#fCheck").value, st = $("#fStatus").value;
  const list = state.scan.issues.filter((i) => (!sev || i.severity === sev) && (!chk || i.check === chk) && (!st || i.status === st));
  $("#issues").innerHTML = list.length ? list.map(issueHtml).join("")
    : `<p class="muted">No issues match these filters.${st === "open" && !sev && !chk ? " Nice work!" : ""}</p>`;
}

function issueHtml(i) {
  const decided = i.status !== "open";
  const actions = decided
    ? `<span class="status-${i.status}">${i.status === "approved" ? "✓ Approved" : "✕ Rejected"}</span>`
    : `<div class="row"><button class="btn approve" data-act="approve" data-id="${esc(i.id)}">${i.fix.action === "review" ? "Mark handled" : "Approve fix"}</button>
       <button class="btn" data-act="reject" data-id="${esc(i.id)}">${i.fix.action === "review" ? "Not an issue" : "Reject"}</button>
       ${i.fix.params.kind === "missing_receipt" ? `<button class="btn" data-act="attach" data-txn="${esc(i.fix.params.txn_id)}">Attach receipt</button>` : ""}
       <button class="chip" data-act="ask" data-id="${esc(i.id)}">Ask about this</button></div>`;
  return `<article class="issue sev-${i.severity} ${decided ? "done" : ""}">
    <div class="issue-top"><span class="issue-title">${esc(i.title)}</span>
      <span class="row">${badge(i.severity)}<span class="muted small">${esc(labelFor(i.check))}</span></span></div>
    <p>${esc(i.explanation)}</p>
    <div class="fix"><div><div class="fix-label">${i.fix.action === "review" ? "Suggested action" : "Proposed fix"}</div>${esc(i.fix.summary)}</div>${actions}</div>
  </article>`;
}

function renderAudit(audit) {
  $("#auditBody").innerHTML = audit.length
    ? audit.slice().reverse().map((a) => `<tr><td>${esc(a.time.replace("T", " ").replace("+00:00", ""))}</td><td>${esc(a.issue_id)}</td><td>${esc(a.decision)}</td><td>${esc(a.note)}</td></tr>`).join("")
    : `<tr><td colspan="4" class="muted">No decisions yet.</td></tr>`;
}

// ---------------------------------------------------------------- charts
function baseOptions(extra = {}) {
  const text = css("--text-secondary"), grid = css("--grid");
  return {
    responsive: true, maintainAspectRatio: false, animation: false,
    plugins: { legend: { display: false }, tooltip: { intersect: false } },
    scales: {
      x: { grid: { color: grid }, ticks: { color: text }, border: { display: false } },
      y: { grid: { display: false }, ticks: { color: text }, border: { display: false } },
    },
    ...extra,
  };
}

function chart(id, config) {
  if (!window.Chart) return;
  state.charts[id]?.destroy();
  state.charts[id] = new Chart(document.getElementById(id), config);
}

function renderCharts(s) {
  const s1 = css("--series-1"), s2 = css("--series-2"), text = css("--text-secondary"), grid = css("--grid");
  const bar = { borderRadius: 4, borderSkipped: "start", maxBarThickness: 22 };

  const byType = [...s.by_check].sort((a, b) => b.count - a.count);
  chart("byTypeChart", {
    type: "bar",
    data: { labels: byType.map((b) => b.label), datasets: [{ data: byType.map((b) => b.count), backgroundColor: s1, ...bar }] },
    options: baseOptions({
      indexAxis: "y",
      plugins: { legend: { display: false }, tooltip: { callbacks: {
        label: (c) => `${c.raw} open issue(s), ${money2(byType[c.dataIndex].amount)} involved` } } },
    }),
  });

  chart("cashChart", {
    type: "bar",
    data: {
      labels: s.monthly.map((m) => new Date(m.month + "-15").toLocaleString(undefined, { month: "short", year: "numeric" })),
      datasets: [
        { label: "Money in", data: s.monthly.map((m) => m.in), backgroundColor: s1, ...bar },
        { label: "Money out", data: s.monthly.map((m) => m.out), backgroundColor: s2, ...bar },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false },
      datasets: { bar: { categoryPercentage: 0.7, barPercentage: 0.9 } },
      plugins: {
        legend: { display: true, position: "top", align: "start", labels: { color: text, boxWidth: 10, boxHeight: 10, useBorderRadius: true, borderRadius: 2 } },
        tooltip: { callbacks: {
          label: (c) => `${c.dataset.label}: ${money2(c.raw)}`,
          footer: (items) => { const m = s.monthly[items[0].dataIndex]; const net = m.in - m.out; return `Net: ${net < 0 ? "-" : "+"}${money2(net)}`; },
        } },
      },
      scales: {
        x: { grid: { display: false }, ticks: { color: text }, border: { display: false } },
        y: { grid: { color: grid }, ticks: { color: text, callback: (v) => money(v) }, border: { display: false } },
      },
    },
  });

  chart("spendChart", {
    type: "bar",
    data: { labels: s.top_spend.map((t) => t.category), datasets: [{ data: s.top_spend.map((t) => t.amount), backgroundColor: s1, ...bar }] },
    options: baseOptions({
      indexAxis: "y",
      plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => money2(c.raw) } } },
      scales: {
        x: { grid: { color: grid }, ticks: { color: text, callback: (v) => money(v) }, border: { display: false } },
        y: { grid: { display: false }, ticks: { color: text }, border: { display: false } },
      },
    }),
  });
}

// ---------------------------------------------------------------- expenses & receipts
const READ_BY = { ai: "Read by AI", ocr: "Read by text scanner", manual: "Typed in" };
const fmtDate = (iso) => new Date(iso + "T12:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });

function renderExpenses() {
  const scan = state.scan, r = scan.summary.receipts, rows = scan.receipts;
  $("#tabReceiptCount").textContent = r.count ? r.count : "";
  const rd = scan.receipt_reader;
  $("#readerStatus").textContent = rd.mode === "ai"
    ? `Photos are read by a free AI model (${rd.model}), then matched to your bank and books. Check what it read before relying on it.`
    : rd.mode === "ocr" ? "Photos are read by a text scanner on your server (no AI key set, so nothing leaves the server). Check what it read; it misses more than AI does."
    : "No receipt reader is set up, so you'll type the details in after uploading. Add an AI key to read photos automatically.";
  $("#rCount").textContent = r.count;
  $("#rTotal").textContent = r.count ? `${money2(r.total)} in expenses` : "snap your first receipt above";
  $("#rMatched").textContent = r.count ? `${r.matched}/${r.count}` : "–";
  $("#rMatchedSub").textContent = r.unmatched ? `${r.unmatched} not found in your books yet` : r.count ? "every receipt is in your books" : "";
  $("#rCoverage").textContent = r.coverage_pct == null ? "–" : `${r.coverage_pct}%`;
  $("#rCoverageSub").textContent = r.expenses_needing_receipt
    ? `${r.expenses_with_receipt} of ${r.expenses_needing_receipt} expenses of $75+ since ${fmtDate(r.tracking_since)}` : "of expenses of $75 or more";
  $("#rReview").textContent = r.needs_review;
  $("#receiptCsv").href = `/api/scans/${scan.id}/export/receipts`;
  $("#categoryList").innerHTML = scan.categories.map((c) => `<option value="${esc(c)}">`).join("");

  $("#receiptList").innerHTML = rows.length ? `<div class="receipts">${rows.map(receiptHtml).join("")}</div>`
    : `<p class="muted">No expenses yet. Add a receipt photo and it shows up here, matched to your books.</p>`;

  const missing = scan.issues.filter((i) => i.status === "open" && i.fix.params.kind === "missing_receipt");
  const missingRow = (i) => `<tr><td>${esc(i.title.replace(/^Missing receipt: /, ""))}</td><td class="right"><button class="btn" data-act="attach" data-txn="${esc(i.fix.params.txn_id)}">Attach receipt</button></td></tr>`;
  $("#missingList").innerHTML = missing.length
    ? `<table class="list"><tbody>${missing.slice(0, 8).map(missingRow).join("")}</tbody></table>` +
      (missing.length > 8 ? `<details class="more"><summary>Show ${missing.length - 8} more</summary><table class="list"><tbody>${missing.slice(8).map(missingRow).join("")}</tbody></table></details>` : "")
    : `<p class="muted">${r.count ? "Nothing missing. Every expense of $75 or more has a receipt." : "Add your first receipt to start tracking which expenses still need one."}</p>`;
}

function receiptHtml(r) {
  let status;
  if (r.problem?.kind === "duplicate_receipt") status = `<span class="pill warn">Added twice</span>`;
  else if (r.matched) status = `<span class="pill ok">✓ In your books</span><span class="muted small">${esc(r.matched.description)}, ${fmtDate(r.matched.date)}</span>`;
  else if (r.problem?.kind === "amount_mismatch") status = `<span class="pill warn">Amount differs from books</span>`;
  else if (!r.total) status = `<span class="pill warn">Needs details</span>`;
  else status = `<span class="pill warn">Not in your books</span>`;
  const thumb = r.has_image
    ? `<img src="/api/scans/${state.scan.id}/receipts/${esc(r.id)}/image" alt="Receipt from ${esc(r.vendor)}" loading="lazy">`
    : `<div class="no-photo" aria-hidden="true">no photo</div>`;
  return `<article class="receipt ${r.needs_review ? "review" : ""}">
    ${thumb}
    <div class="receipt-main">
      <div class="issue-top"><span class="issue-title">${esc(r.vendor || "Unknown vendor")}</span><b class="num">${money2(r.total)}</b></div>
      <div class="muted small">${fmtDate(r.date)} · ${esc(r.category || "No category")}${r.payment ? " · " + esc(r.payment) : ""} · ${READ_BY[r.read_by] || ""}</div>
      <div class="row receipt-status">${status}</div>
      ${r.needs_review ? `<div class="small review-note">Please check the details that were read from the photo.</div>` : ""}
    </div>
    <div class="receipt-actions">
      <button class="btn ${r.needs_review ? "primary" : ""}" data-ract="edit" data-id="${esc(r.id)}">${r.needs_review ? "Check details" : "Edit"}</button>
      ${r.problem ? `<button class="chip" data-ract="issue" data-id="${esc(r.problem.issue_id)}">See the fix</button>` : ""}
      <button class="chip" data-ract="delete" data-id="${esc(r.id)}">Delete</button>
    </div>
  </article>`;
}

// Phone photos are big; shrink them in the browser before uploading (also turns iPhone HEIC into JPEG).
async function shrinkImage(file, maxSide = 1600) {
  try {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale); canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((res) => canvas.toBlob(res, "image/jpeg", 0.85));
    return blob || file;
  } catch { return file; }
}

async function uploadReceipts(files, linkTxn = "") {
  if (!files.length || !state.scan) return;
  const progress = $("#receiptProgress");
  if (state.tab !== "expenses") showTab("expenses");
  let last = null, newest = null;
  for (const [n, file] of files.entries()) {
    progress.textContent = `Reading receipt ${n + 1} of ${files.length}...`;
    const fd = new FormData();
    fd.append("file", await shrinkImage(file), (file.name || "receipt").replace(/\.\w+$/, "") + ".jpg");
    if (linkTxn) fd.append("link_txn", linkTxn);
    try {
      last = await api(`/api/scans/${state.scan.id}/receipts`, { method: "POST", body: fd });
      newest = last.receipt_id;
    } catch (err) { progress.textContent = `Couldn't add ${file.name}: ${err.message}`; return; }
  }
  progress.textContent = files.length === 1 ? "Receipt added. Check the details below." : `${files.length} receipts added. Check the details below.`;
  update(last);
  if (files.length === 1 && newest) openReceiptDialog(newest);
}

function attachTo(txnId) {
  const input = document.createElement("input");
  input.type = "file"; input.accept = "image/*";
  input.onchange = () => uploadReceipts([...input.files], txnId);
  input.click();
}

function openReceiptDialog(id) {
  const r = id ? state.scan.receipts.find((x) => x.id === id) : null;
  state.editing = id;
  const f = $("#receiptForm");
  f.reset();
  $("#receiptError").textContent = "";
  $("#receiptDialogTitle").textContent = r ? "Expense details" : "Add an expense without a photo";
  const today = new Date().toISOString().slice(0, 10);
  const vals = r || { vendor: "", date: today, total: "", tax: "", category: "", payment: "", notes: "", txn_id: "" };
  for (const k of ["vendor", "date", "total", "tax", "category", "payment", "notes", "txn_id"]) f.elements[k].value = vals[k] || "";
  if (r && !r.total) f.elements.total.value = "";
  $("#receiptPhoto").innerHTML = r?.has_image
    ? `<a href="/api/scans/${state.scan.id}/receipts/${esc(r.id)}/image" target="_blank" rel="noopener"><img src="/api/scans/${state.scan.id}/receipts/${esc(r.id)}/image" alt="Receipt photo"></a>` : "";
  $("#receiptPhoto").classList.toggle("hidden", !r?.has_image);
  $("#receiptReadNote").textContent = !r ? "For cash purchases or lost receipts. Add a note about what it was for."
    : r.needs_review ? (r.read_by === "manual" ? "The photo couldn't be read. Please type the details." : `${READ_BY[r.read_by]}. Compare with the photo and correct anything that's off.`)
    : "";
  $("#receiptDialog").showModal();
}

async function saveReceipt(e) {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();
  const f = e.target, v = (k) => f.elements[k].value;
  const body = { vendor: v("vendor"), date: v("date"), total: parseFloat(v("total")), tax: parseFloat(v("tax") || "0"),
    category: v("category"), payment: v("payment"), notes: v("notes"), txn_id: v("txn_id") };
  try {
    const scan = state.editing
      ? await api(`/api/scans/${state.scan.id}/receipts/${state.editing}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      : await api(`/api/scans/${state.scan.id}/receipts/manual`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    $("#receiptDialog").close();
    update(scan);
  } catch (err) { $("#receiptError").textContent = err.message; }
}

async function onReceiptClick(e) {
  const btn = e.target.closest("button[data-ract], button[data-act='attach']");
  if (!btn) return;
  if (btn.dataset.act === "attach") return attachTo(btn.dataset.txn);
  const id = btn.dataset.id;
  if (btn.dataset.ract === "edit") return openReceiptDialog(id);
  if (btn.dataset.ract === "issue") {
    showTab("checkup"); $("#fStatus").value = "open"; $("#fCheck").value = "receipt"; $("#fSeverity").value = ""; renderIssues();
    $("#issues").scrollIntoView({ behavior: "smooth" });
    return;
  }
  if (btn.dataset.ract === "delete" && confirm("Delete this expense and its photo?")) {
    update(await api(`/api/scans/${state.scan.id}/receipts/${id}`, { method: "DELETE" }));
  }
}

// ---------------------------------------------------------------- monthly cleanup
function renderMonths() {
  const months = state.scan.months;
  const todo = months.filter((m) => !m.closed).length;
  $("#tabCleanupCount").textContent = months.length ? `${months.length - todo}/${months.length} closed` : "";
  $("#monthChips").innerHTML = months.length ? months.map((m) => `<button class="month ${m.month === state.month ? "active" : ""} ${m.closed ? "closed" : ""}" data-month="${m.month}">
      <b>${esc(m.label)}</b><span class="small">${m.closed ? "✓ Closed" : m.open_issues ? `${m.open_issues} to do` : "Ready to close"}</span></button>`).join("")
    : `<p class="muted">No transactions yet.</p>`;
}

async function selectMonth(month) {
  state.month = month;
  renderMonths();
  const data = await api(`/api/scans/${state.scan.id}/months/${month}`);
  if (state.month !== month) return;
  state.monthData = data;
  renderMonthDetail();
}

function renderMonthDetail() {
  const d = state.monthData, r = d.report;
  const issues = state.scan.issues.filter((i) => i.month === r.month);
  const stepOf = { uncategorized: "categorize", miscategorized: "categorize", duplicate: "reconcile", unreconciled: "reconcile",
    receipt: "receipts", anomaly: "review", invoice: "review" };
  const current = r.steps.find((s) => s.open) || null;
  const stepper = [...r.steps.map((s, n) => ({ ...s, n: n + 1 })), { key: "close", label: "Close the month", n: r.steps.length + 1, open: d.closed ? 0 : 1 }]
    .map((s) => {
      const done = s.key === "close" ? d.closed : !s.open;
      const now = !d.closed && (current ? current.key === s.key : s.key === "close");
      const note = s.key === "close" ? (d.closed ? "Closed" : "Last step")
        : s.open ? (d.closed ? `${s.open} carried forward` : `${s.open} to do`) : "Done";
      return `<li class="${done ? "done" : ""} ${now ? "now" : ""}"><span class="step-n">${done ? "✓" : s.n}</span>
        <span><b>${esc(s.label)}</b><span class="muted small">${note}</span></span></li>`;
    }).join("");

  const sections = r.steps.map((s, n) => {
    const open = issues.filter((i) => stepOf[i.check] === s.key && i.status === "open");
    const decided = s.fixed + s.dismissed;
    const bulk = open.filter((i) => i.fix.action === "set_category");
    const missing = open.filter((i) => i.fix.params.kind === "missing_receipt");
    const others = open.filter((i) => i.fix.params.kind !== "missing_receipt");
    const bulkBtn = (ids, decision, text, cls) => `<button class="btn ${cls}" data-act="bulk" data-decision="${decision}" data-ids="${ids.map((i) => esc(i.id)).join(",")}">${text}</button>`;
    const missingTable = missing.length ? `<h3 class="small">Expenses still missing a receipt (${missing.length})</h3>
      <table class="list"><tbody>${missing.map((i) => `<tr><td>${esc(i.title.replace(/^Missing receipt: /, ""))}</td>
        <td class="right"><span class="row" style="justify-content:flex-end"><button class="btn" data-act="attach" data-txn="${esc(i.fix.params.txn_id)}">Attach receipt</button>
        <button class="chip" data-act="reject" data-id="${esc(i.id)}">Not needed</button></span></td></tr>`).join("")}</tbody></table>` : "";
    return `<section class="card step-card ${open.length ? "" : "is-done"}">
      <div class="issues-head"><h2>${n + 1}. ${esc(s.label)} ${open.length ? `<span class="muted small">${open.length} to do</span>` : `<span class="status-approved small">✓ Done</span>`}</h2>
        <div class="row">${bulk.length > 1 ? bulkBtn(bulk, "approve", `Approve all ${bulk.length} suggested categories`, "approve") : ""}
        ${missing.length > 1 ? bulkBtn(missing, "reject", `Mark all ${missing.length} as not needed`, "") : ""}</div></div>
      <p class="muted small">${esc(s.help)}${decided ? ` ${s.fixed} fixed, ${s.dismissed} dismissed so far.` : ""}</p>
      ${others.map(issueHtml).join("")}${missingTable}
      ${open.length ? "" : `<p class="muted small">Nothing left in this step for ${esc(r.label)}.</p>`}
    </section>`;
  }).join("");

  const shown = d.closed ? d.closed_report : r;
  const sum = (items) => items.map((x) => `<tr><td>${esc(x.category)}</td><td class="right num">${money2(x.amount)}</td></tr>`).join("")
    || `<tr><td colspan="2" class="muted">None</td></tr>`;
  const rec = shown.receipts;
  const warn = r.open_issues
    ? `${r.open_issues} item(s) are still open and will be listed as carried forward in the report. Close ${r.label} anyway?` : "";
  const closeCard = `<section class="card close-card">
    <div class="issues-head"><h2>${r.steps.length + 1}. Close ${esc(r.label)}</h2>
      ${d.closed ? `<span class="status-approved">✓ Closed ${esc(d.closed_at.slice(0, 10))}</span>` : ""}</div>
    <div class="tiles">
      <div class="tile"><div class="tile-label">Income</div><div class="tile-value">${money(shown.total_income)}</div></div>
      <div class="tile"><div class="tile-label">Expenses</div><div class="tile-value">${money(shown.total_expenses)}</div></div>
      <div class="tile"><div class="tile-label">Net profit</div><div class="tile-value">${shown.net_profit < 0 ? "-" : ""}${money(shown.net_profit)}</div></div>
      <div class="tile"><div class="tile-label">Receipts on file</div><div class="tile-value">${rec.coverage_pct == null ? "–" : rec.coverage_pct + "%"}</div>
        <div class="tile-sub">${rec.expenses_with_receipt} of ${rec.expenses_needing_receipt} expenses of $75+</div></div>
    </div>
    <div class="pl">
      <table class="list"><thead><tr><th>Income</th><th class="right">Amount</th></tr></thead><tbody>${sum(shown.income)}</tbody></table>
      <table class="list"><thead><tr><th>Expenses</th><th class="right">Amount</th></tr></thead><tbody>${sum(shown.expenses)}</tbody></table>
    </div>
    ${d.closed ? `<p class="muted small">This month is locked: fixes that would change its books are blocked until you reopen it.</p>`
      : r.ready_to_close ? `<p class="small">${r.open_issues ? `${r.open_issues} minor item(s) left; they'll be listed as carried forward.` : "Everything is handled. You're ready to close."}</p>`
      : `<p class="small error">There are still critical or serious items above. You can close anyway, but it's better to handle them first.</p>`}
    <div class="row">
      ${d.closed ? `<button class="btn" data-act="reopen">Reopen ${esc(r.label)}</button>`
        : `<button class="btn primary" data-act="close" data-warn="${esc(warn)}">Close ${esc(r.label)}</button>`}
      <a class="btn" href="/api/scans/${state.scan.id}/months/${r.month}/report" target="_blank" rel="noopener">${d.closed ? "Open the month-end report" : "Preview the report"}</a>
      <button class="chip" data-month-ask="1">Ask the assistant about ${esc(r.label)}</button>
    </div>
  </section>`;

  $("#monthDetail").innerHTML = `<div class="card"><ol class="stepper">${stepper}</ol></div>${d.closed ? "" : sections}${closeCard}`;
  $("#monthDetail").querySelector("[data-month-ask]").onclick = () => sendChat(`Walk me through closing ${r.label}. What's left to do?`);
}

// ---------------------------------------------------------------- chat
function mdLite(text) {
  return esc(text).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
}

function renderChat(chat) {
  const log = $("#chatLog");
  log.innerHTML = chat.length ? chat.map((m) => `<div class="msg ${m.role}">${mdLite(m.content)}</div>`).join("")
    : `<p class="muted small">Ask what to fix first, what an issue means, or how a fix affects your books.</p>`;
  log.scrollTop = log.scrollHeight;
}

async function sendChat(message) {
  if (!message.trim() || !state.scan) return;
  const log = $("#chatLog");
  if (!state.scan.chat.length) log.innerHTML = "";
  log.insertAdjacentHTML("beforeend", `<div class="msg user">${esc(message)}</div><div class="msg assistant muted" id="pending">Thinking...</div>`);
  log.scrollTop = log.scrollHeight;
  $("#chatInput").value = "";
  try {
    const res = await api(`/api/scans/${state.scan.id}/chat`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message, month: state.tab === "cleanup" ? state.month || "" : "" }) });
    state.scan.chat = res.chat;
    renderChat(res.chat);
  } catch (e) {
    $("#pending").textContent = "Error: " + e.message;
    $("#pending").removeAttribute("id");
  }
}

// ---------------------------------------------------------------- events
document.addEventListener("DOMContentLoaded", async () => {
  $("#newScanBtn").onclick = showUpload;
  $("#scanPicker").onchange = (e) => e.target.value && openScan(e.target.value);
  ["#fSeverity", "#fCheck", "#fStatus"].forEach((s) => ($(s).onchange = renderIssues));

  $("#uploadForm").onsubmit = async (e) => {
    e.preventDefault();
    $("#uploadError").textContent = "";
    const btn = e.submitter; btn.disabled = true;
    try {
      const scan = await api("/api/scans", { method: "POST", body: new FormData(e.target) });
      await loadScanList(scan.id); state.month = null; render(scan); showTab("checkup");
    } catch (err) { $("#uploadError").textContent = err.message; }
    btn.disabled = false;
  };
  $("#sampleBtn").onclick = async (e) => {
    e.target.disabled = true;
    try {
      const scan = await api("/api/scans/sample", { method: "POST" });
      await loadScanList(scan.id); state.month = null; render(scan); showTab("checkup");
    } catch (err) { $("#uploadError").textContent = err.message; }
    e.target.disabled = false;
  };

  $("#issues").onclick = onIssueClick;
  $("#monthDetail").onclick = onIssueClick;
  $("#rescanBtn").onclick = async () => {
    const scan = await api(`/api/scans/${state.scan.id}/rescan`, { method: "POST" });
    update(scan);
  };
  document.querySelectorAll(".tab").forEach((t) => (t.onclick = () => showTab(t.dataset.tab)));
  $("#receiptFiles").onchange = (e) => uploadReceipts([...e.target.files]).finally(() => (e.target.value = ""));
  $("#manualBtn").onclick = () => openReceiptDialog(null);
  $("#receiptList").onclick = onReceiptClick;
  $("#missingList").onclick = onReceiptClick;
  $("#receiptForm").onsubmit = saveReceipt;
  $("#monthChips").onclick = (e) => { const b = e.target.closest("[data-month]"); if (b) selectMonth(b.dataset.month); };

  $("#chatForm").onsubmit = (e) => { e.preventDefault(); sendChat($("#chatInput").value); };
  document.querySelectorAll(".suggestions .chip").forEach((c) => (c.onclick = () => sendChat(c.textContent)));

  setupAccount();
  const status = await (await fetch("/auth/status")).json();
  if (!status.user) { location.href = "/login"; return; }
  showAccount(status.user);

  const scans = await loadScanList();
  const [hashId, hashTab] = location.hash.slice(1).split("/");
  if (["checkup", "expenses", "cleanup"].includes(hashTab)) state.tab = hashTab;
  const wanted = hashId || scans[0]?.id;
  if (wanted) { try { await openScan(wanted); $("#scanPicker").value = wanted; } catch { showUpload(); } }
  else showUpload();
});
