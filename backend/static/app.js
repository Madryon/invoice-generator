"use strict";

const state = {
  editingInvoiceId: null,
  sourceScanHash: null,
  activePreviewMode: "png",
  previewObjectUrls: { png: null, pdf: null },
  clients: [],
};

const CURRENCY_SYMBOLS = { INR: "₹", USD: "$", EUR: "€", GBP: "£" };

function el(id) {
  return document.getElementById(id);
}

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

function setFeedback(msg, kind = "") {
  const box = el("composer-feedback");
  box.textContent = msg;
  box.className = `feedback ${kind}`.trim();
}

function setScanStatus(msg) {
  el("scan-status").textContent = msg;
}

function revokePreviewUrls() {
  for (const key of ["png", "pdf"]) {
    if (state.previewObjectUrls[key]) {
      URL.revokeObjectURL(state.previewObjectUrls[key]);
      state.previewObjectUrls[key] = null;
    }
  }
}

function switchView(viewName) {
  const views = {
    composer: ["btn-tab-composer", "view-composer"],
    invoices: ["btn-tab-invoices", "view-invoices"],
    profile: ["btn-tab-profile", "view-profile"],
  };
  for (const [name, [btnId, viewId]] of Object.entries(views)) {
    el(btnId).classList.toggle("active", name === viewName);
    el(viewId).classList.toggle("active", name === viewName);
  }
  if (viewName === "invoices") loadSavedInvoices();
  if (viewName === "profile") {
    loadProfile();
    loadClients();
  }
}

function setOutputMode(mode) {
  state.activePreviewMode = mode;
  el("btn-show-png").classList.toggle("active", mode === "png");
  el("btn-show-pdf").classList.toggle("active", mode === "pdf");

  const hasPng = Boolean(el("png-preview-img").getAttribute("src"));
  const hasPdf = Boolean(el("pdf-preview-frame").getAttribute("src"));
  const hasAny = hasPng || hasPdf;

  el("output-empty").classList.toggle("hidden", hasAny);
  el("png-preview-img").classList.toggle("hidden", !(mode === "png" && hasPng));
  el("pdf-preview-frame").classList.toggle("hidden", !(mode === "pdf" && hasPdf));
}

function setOutputSources({ pngUrl, pdfUrl, pngDownloadUrl, pdfDownloadUrl, filenameBase, subtitle }) {
  el("output-subtitle").textContent = subtitle;
  el("png-preview-img").setAttribute("src", pngUrl);
  el("pdf-preview-frame").setAttribute("src", pdfUrl);

  const dlPng = el("btn-download-png");
  const dlPdf = el("btn-download-pdf");
  dlPng.setAttribute("href", pngDownloadUrl || pngUrl);
  dlPng.setAttribute("download", `${filenameBase}.png`);
  dlPng.classList.remove("disabled");

  dlPdf.setAttribute("href", pdfDownloadUrl || pdfUrl);
  dlPdf.setAttribute("download", `${filenameBase}.pdf`);
  dlPdf.classList.remove("disabled");

  setOutputMode(state.activePreviewMode);
}

function createItemRow(item = {}) {
  const tr = document.createElement("tr");

  const tdDesc = document.createElement("td");
  const inpDesc = document.createElement("input");
  inpDesc.type = "text";
  inpDesc.maxLength = 500;
  inpDesc.placeholder = "Item or service description";
  inpDesc.value = item.description || "";
  inpDesc.dataset.field = "description";
  tdDesc.appendChild(inpDesc);

  if (item.needs_review) {
    const tag = document.createElement("span");
    tag.className = "review-tag";
    tag.textContent = "Needs review";
    tdDesc.appendChild(tag);
  }
  tr.appendChild(tdDesc);

  const makeNumInput = (field, val, step = "0.01", min = "0") => {
    const td = document.createElement("td");
    const inp = document.createElement("input");
    inp.type = "number";
    inp.step = step;
    inp.min = min;
    inp.value = val;
    inp.dataset.field = field;
    inp.addEventListener("input", recalculatePreviewTotals);
    td.appendChild(inp);
    return td;
  };

  tr.appendChild(makeNumInput("qty", item.qty != null ? item.qty : "1", "0.01", "0.0001"));

  const tdUnit = document.createElement("td");
  const inpUnit = document.createElement("input");
  inpUnit.type = "text";
  inpUnit.maxLength = 32;
  inpUnit.placeholder = "pcs";
  inpUnit.value = item.unit || "";
  inpUnit.dataset.field = "unit";
  tdUnit.appendChild(inpUnit);
  tr.appendChild(tdUnit);

  tr.appendChild(makeNumInput("rate", item.rate != null ? item.rate : "0.00", "0.01", "0"));
  tr.appendChild(makeNumInput("tax_rate", item.tax_rate != null ? item.tax_rate : "0.00", "0.01", "0"));

  const tdTot = document.createElement("td");
  tdTot.className = "item-line-total";
  tdTot.textContent = "0.00";
  tr.appendChild(tdTot);

  const tdAct = document.createElement("td");
  tdAct.className = "col-act";
  const btnDel = document.createElement("button");
  btnDel.type = "button";
  btnDel.className = "btn btn-danger";
  btnDel.textContent = "x";
  btnDel.title = "Remove row";
  btnDel.addEventListener("click", () => {
    if (el("items-tbody").children.length > 1) {
      tr.remove();
      recalculatePreviewTotals();
    }
  });
  tdAct.appendChild(btnDel);
  tr.appendChild(tdAct);

  return tr;
}

function setItemsTable(items) {
  const tbody = el("items-tbody");
  tbody.textContent = "";
  const list = items && items.length ? items : [{ description: "", qty: "1", rate: "0.00" }];
  for (const it of list) {
    tbody.appendChild(createItemRow(it));
  }
  recalculatePreviewTotals();
}

function collectItems() {
  const rows = Array.from(el("items-tbody").querySelectorAll("tr"));
  const items = [];
  for (const tr of rows) {
    const getVal = (f) => tr.querySelector(`[data-field="${f}"]`).value.trim();
    const desc = getVal("description");
    if (!desc) continue;
    items.push({
      description: desc,
      qty: getVal("qty") || "1",
      unit: getVal("unit") || null,
      rate: getVal("rate") || "0.00",
      tax_rate: getVal("tax_rate") || "0.00",
    });
  }
  return items;
}

function recalculatePreviewTotals() {
  const sym = CURRENCY_SYMBOLS[el("currency").value] || "";
  const invTax = parseFloat(el("tax-rate").value || "0") || 0;
  const discount = parseFloat(el("discount-amount").value || "0") || 0;

  let subtotal = 0;
  const rows = Array.from(el("items-tbody").querySelectorAll("tr"));
  const lineVals = [];
  let hasItemTax = false;

  for (const tr of rows) {
    const qty = parseFloat(tr.querySelector('[data-field="qty"]').value || "0") || 0;
    const rate = parseFloat(tr.querySelector('[data-field="rate"]').value || "0") || 0;
    const itemTax = parseFloat(tr.querySelector('[data-field="tax_rate"]').value || "0") || 0;
    if (itemTax > 0) hasItemTax = true;
    const lineSub = qty * rate;
    subtotal += lineSub;
    lineVals.push({ tr, lineSub, itemTax });
  }

  const taxableFactor = subtotal > 0 && discount > 0 ? Math.max(0, (subtotal - discount) / subtotal) : 1;
  let totalTax = 0;
  for (const row of lineVals) {
    const effTax = row.itemTax > 0 ? row.itemTax : invTax;
    const lTax = row.lineSub * taxableFactor * (effTax / 100);
    row.tr.querySelector(".item-line-total").textContent = `${sym}${(row.lineSub + lTax).toFixed(2)}`;
  }

  if (!hasItemTax) {
    totalTax = Math.max(0, subtotal - discount) * (invTax / 100);
  } else {
    for (const row of lineVals) {
      const effTax = row.itemTax > 0 ? row.itemTax : invTax;
      totalTax += row.lineSub * taxableFactor * (effTax / 100);
    }
  }

  const grand = Math.max(0, subtotal - discount + totalTax);
  el("summary-subtotal").textContent = `${sym}${subtotal.toFixed(2)}`;
  el("summary-discount").textContent = `-${sym}${discount.toFixed(2)}`;
  el("summary-tax").textContent = `${sym}${totalTax.toFixed(2)}`;
  el("summary-total").textContent = `${sym}${grand.toFixed(2)}`;
}

function buildInvoicePayload({ forPreview = false } = {}) {
  const items = collectItems();
  if (!items.length) {
    throw new Error("Add at least one line item with a description.");
  }
  const clientIdRaw = el("client-select").value;
  const clientName = el("client-name").value.trim();
  if (!clientName && !clientIdRaw && !forPreview) {
    throw new Error("Enter a Client / Bill To name or select a saved client.");
  }

  const payload = {
    client_id: clientIdRaw ? Number(clientIdRaw) : null,
    client_name: clientName || "Walk-in Customer",
    client_email: el("client-email").value.trim() || null,
    client_phone: el("client-phone").value.trim() || null,
    client_tax_id: el("client-tax-id").value.trim() || null,
    client_address: el("client-address").value.trim() || null,
    status: el("status").value,
    currency: el("currency").value,
    issue_date: el("issue-date").value || todayIso(),
    due_date: el("due-date").value || null,
    tax_rate: el("tax-rate").value || "0.00",
    discount_amount: el("discount-amount").value || "0.00",
    notes: el("notes").value.trim() || null,
    terms: el("terms").value.trim() || null,
    source_scan_hash: state.sourceScanHash,
    items,
  };
  if (forPreview) {
    payload.invoice_number = state.editingInvoiceId ? `EDIT-${state.editingInvoiceId}` : "PREVIEW-0001";
  }
  return payload;
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, options);
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : res.statusText;
    throw new Error(detail || `Request failed (${res.status})`);
  }
  return data;
}

function applyParsedResult(result, label) {
  if (result.image_sha256) {
    state.sourceScanHash = result.image_sha256;
  }
  const meta = result.metadata || {};
  if (meta.currency) {
    el("currency").value = meta.currency;
  }
  if (!el("client-name").value.trim() && meta.vendor_name) {
    el("client-name").value = meta.vendor_name;
  }
  if (meta.invoice_date && /^\d{4}-\d{2}-\d{2}$/.test(meta.invoice_date)) {
    el("issue-date").value = meta.invoice_date;
  }

  if (result.items && result.items.length) {
    setItemsTable(result.items);
    const cacheTag = result.cached ? " · cached" : "";
    const ms = result.timings ? `${Math.round(result.timings.total_ms || 0)}ms` : "";
    setScanStatus(`${label}: ${result.items.length} item(s) [${result.engine || "text"} ${ms}${cacheTag}]`);
    setFeedback(`Extracted ${result.items.length} line item(s). Review below and generate PDF/PNG.`, "ok");
  } else {
    setScanStatus(`${label}: 0 items matched`);
    setFeedback("Could not auto-detect line items from input. You can edit or add rows manually.", "err");
  }
}

async function handleFileUpload(file) {
  if (!file) return;
  setScanStatus(`Processing ${file.name}...`);
  setFeedback("");
  const form = new FormData();
  form.append("file", file);
  const currency = encodeURIComponent(el("currency").value);
  try {
    const data = await apiJson(`/api/scan-document?default_currency=${currency}`, {
      method: "POST",
      body: form,
    });
    if (data.raw_text && !el("raw-text-input").value.trim()) {
      el("raw-text-input").value = data.raw_text;
    }
    applyParsedResult(data, file.name);
  } catch (err) {
    setScanStatus("");
    setFeedback(`Import failed: ${err.message}`, "err");
  }
}

async function handleParseText() {
  const text = el("raw-text-input").value.trim();
  if (!text) {
    setFeedback("Paste some invoice or receipt text first.", "err");
    return;
  }
  setFeedback("");
  try {
    const data = await apiJson("/api/parse-text", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, default_currency: el("currency").value }),
    });
    applyParsedResult(data, "Text");
  } catch (err) {
    setFeedback(`Parse failed: ${err.message}`, "err");
  }
}

async function handlePreviewBoth() {
  setFeedback("");
  try {
    const payload = buildInvoicePayload({ forPreview: true });
    const body = JSON.stringify(payload);
    const headers = { "Content-Type": "application/json" };

    const [pngRes, pdfRes] = await Promise.all([
      fetch("/api/invoices/generate-png", { method: "POST", headers, body }),
      fetch("/api/invoices/generate-pdf", { method: "POST", headers, body }),
    ]);
    if (!pngRes.ok || !pdfRes.ok) {
      throw new Error("Failed to render preview PDF/PNG");
    }
    const [pngBlob, pdfBlob] = await Promise.all([pngRes.blob(), pdfRes.blob()]);
    revokePreviewUrls();
    const pngUrl = URL.createObjectURL(pngBlob);
    const pdfUrl = URL.createObjectURL(pdfBlob);
    state.previewObjectUrls = { png: pngUrl, pdf: pdfUrl };

    setOutputSources({
      pngUrl,
      pdfUrl,
      filenameBase: payload.invoice_number,
      subtitle: "Live unsaved preview (PDF + PNG photo)",
    });
    setFeedback("Preview generated in both PNG photo and PDF formats.", "ok");
  } catch (err) {
    setFeedback(err.message, "err");
  }
}

async function handleSaveInvoice() {
  setFeedback("");
  try {
    const payload = buildInvoicePayload({ forPreview: false });
    const isEdit = Boolean(state.editingInvoiceId);
    const url = isEdit ? `/api/invoices/${state.editingInvoiceId}` : "/api/invoices";
    const method = isEdit ? "PUT" : "POST";

    const saved = await apiJson(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    state.editingInvoiceId = saved.id;
    el("editing-badge").textContent = saved.invoice_number;
    el("editing-badge").classList.remove("hidden");

    const stamp = Date.now();
    revokePreviewUrls();
    setOutputSources({
      pngUrl: `/api/invoices/${saved.id}/png?t=${stamp}`,
      pdfUrl: `/api/invoices/${saved.id}/pdf?t=${stamp}`,
      pngDownloadUrl: `/api/invoices/${saved.id}/png?download=true&t=${stamp}`,
      pdfDownloadUrl: `/api/invoices/${saved.id}/pdf?download=true&t=${stamp}`,
      filenameBase: saved.invoice_number,
      subtitle: `${saved.invoice_number} · Total ${saved.currency} ${saved.total}`,
    });
    setFeedback(`Saved ${saved.invoice_number} (server total: ${saved.currency} ${saved.total}).`, "ok");
  } catch (err) {
    setFeedback(`Save failed: ${err.message}`, "err");
  }
}

function resetComposer() {
  state.editingInvoiceId = null;
  state.sourceScanHash = null;
  el("editing-badge").classList.add("hidden");
  el("client-select").value = "";
  el("client-name").value = "";
  el("client-email").value = "";
  el("client-phone").value = "";
  el("client-tax-id").value = "";
  el("client-address").value = "";
  el("status").value = "issued";
  el("issue-date").value = todayIso();
  el("due-date").value = "";
  el("tax-rate").value = "0.00";
  el("discount-amount").value = "0.00";
  el("notes").value = "";
  el("terms").value = "";
  el("raw-text-input").value = "";
  setScanStatus("");
  setFeedback("");
  setItemsTable([{ description: "", qty: "1", rate: "0.00" }]);
}

function loadInvoiceIntoComposer(inv) {
  state.editingInvoiceId = inv.id;
  state.sourceScanHash = inv.source_scan_hash || null;
  el("editing-badge").textContent = inv.invoice_number;
  el("editing-badge").classList.remove("hidden");

  el("client-select").value = inv.client_id ? String(inv.client_id) : "";
  el("client-name").value = inv.client_name || "";
  el("client-email").value = inv.client_email || "";
  el("client-phone").value = inv.client_phone || "";
  el("client-tax-id").value = inv.client_tax_id || "";
  el("client-address").value = inv.client_address || "";
  el("currency").value = inv.currency;
  el("status").value = inv.status;
  el("issue-date").value = inv.issue_date;
  el("due-date").value = inv.due_date || "";
  el("tax-rate").value = inv.tax_rate;
  el("discount-amount").value = inv.discount_amount;
  el("notes").value = inv.notes || "";
  el("terms").value = inv.terms || "";

  setItemsTable(inv.items);
  const stamp = Date.now();
  setOutputSources({
    pngUrl: `/api/invoices/${inv.id}/png?t=${stamp}`,
    pdfUrl: `/api/invoices/${inv.id}/pdf?t=${stamp}`,
    pngDownloadUrl: `/api/invoices/${inv.id}/png?download=true&t=${stamp}`,
    pdfDownloadUrl: `/api/invoices/${inv.id}/pdf?download=true&t=${stamp}`,
    filenameBase: inv.invoice_number,
    subtitle: `${inv.invoice_number} · Total ${inv.currency} ${inv.total}`,
  });
  switchView("composer");
}

async function loadInvoiceStats() {
  try {
    const s = await apiJson("/api/invoices/stats");
    el("kpi-total").textContent = String(s.total_count);
    el("kpi-paid").textContent = String(s.paid_count);
    el("kpi-open").textContent = String(s.draft_count + s.issued_count);
  } catch {
    // non-fatal stats fetch
  }
}

async function loadSavedInvoices() {
  const listBox = el("saved-invoices-list");
  listBox.textContent = "Loading...";
  loadInvoiceStats();
  const params = new URLSearchParams({ limit: "50", offset: "0" });
  const q = el("inv-search").value.trim();
  const statusVal = el("inv-status-filter").value;
  if (q) params.set("q", q);
  if (statusVal) params.set("status", statusVal);

  try {
    const data = await apiJson(`/api/invoices?${params.toString()}`);
    listBox.textContent = "";
    if (!data.items.length) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = "No invoices found.";
      listBox.appendChild(empty);
      return;
    }

    for (const inv of data.items) {
      const row = document.createElement("div");
      row.className = "ledger-item";

      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const title = document.createElement("strong");
      title.textContent = `${inv.invoice_number} — ${inv.client_name}`;
      const sub = document.createElement("span");
      sub.className = "hint mono";
      sub.textContent = `${inv.issue_date} · ${inv.status.toUpperCase()} · ${inv.currency} ${inv.total}`;
      meta.append(title, sub);

      const acts = document.createElement("div");
      acts.className = "ledger-actions";

      const btnOpen = document.createElement("button");
      btnOpen.type = "button";
      btnOpen.className = "btn btn-secondary btn-sm";
      btnOpen.textContent = "Open";
      btnOpen.addEventListener("click", () => loadInvoiceIntoComposer(inv));

      if (inv.status !== "paid") {
        const btnPay = document.createElement("button");
        btnPay.type = "button";
        btnPay.className = "btn btn-ghost btn-sm";
        btnPay.textContent = "Mark Paid";
        btnPay.addEventListener("click", async () => {
          await apiJson(`/api/invoices/${inv.id}/status`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ status: "paid" }),
          });
          loadSavedInvoices();
        });
        acts.append(btnPay);
      }

      const linkPng = document.createElement("a");
      linkPng.className = "btn btn-ghost btn-sm";
      linkPng.href = `/api/invoices/${inv.id}/png`;
      linkPng.download = `${inv.invoice_number}.png`;
      linkPng.textContent = "PNG";

      const linkPdf = document.createElement("a");
      linkPdf.className = "btn btn-ghost btn-sm";
      linkPdf.href = `/api/invoices/${inv.id}/pdf`;
      linkPdf.download = `${inv.invoice_number}.pdf`;
      linkPdf.textContent = "PDF";

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn btn-danger";
      btnDel.textContent = "Delete";
      btnDel.addEventListener("click", async () => {
        await apiJson(`/api/invoices/${inv.id}`, { method: "DELETE" });
        loadSavedInvoices();
      });

      acts.append(btnOpen, linkPng, linkPdf, btnDel);
      row.append(meta, acts);
      listBox.appendChild(row);
    }
  } catch (err) {
    listBox.textContent = `Error: ${err.message}`;
  }
}

async function loadProfile() {
  try {
    const p = await apiJson("/api/business-profile");
    el("prof-name").value = p.business_name || "";
    el("prof-tax-id").value = p.tax_id || "";
    el("prof-email").value = p.email || "";
    el("prof-phone").value = p.phone || "";
    el("prof-prefix").value = p.invoice_prefix || "INV";
    el("prof-currency").value = p.default_currency || "INR";
    el("prof-upi").value = p.upi_id || "";
    el("prof-addr1").value = p.address_line1 || "";
    el("prof-city").value = p.city || "";
    el("prof-country").value = p.country || "";
    el("prof-bank").value = p.bank_details || "";
    el("prof-terms").value = p.terms_and_conditions || "";
  } catch (err) {
    el("profile-feedback").textContent = err.message;
  }
}

async function saveProfile() {
  el("profile-feedback").textContent = "Saving...";
  try {
    await apiJson("/api/business-profile", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        business_name: el("prof-name").value.trim() || "My Business",
        tax_id: el("prof-tax-id").value.trim() || null,
        email: el("prof-email").value.trim() || null,
        phone: el("prof-phone").value.trim() || null,
        invoice_prefix: el("prof-prefix").value.trim() || "INV",
        default_currency: el("prof-currency").value,
        upi_id: el("prof-upi").value.trim() || null,
        address_line1: el("prof-addr1").value.trim() || null,
        city: el("prof-city").value.trim() || null,
        country: el("prof-country").value.trim() || null,
        bank_details: el("prof-bank").value.trim() || null,
        terms_and_conditions: el("prof-terms").value.trim() || null,
      }),
    });
    el("profile-feedback").textContent = "Profile saved.";
  } catch (err) {
    el("profile-feedback").textContent = `Error: ${err.message}`;
  }
}

async function loadClients() {
  try {
    const data = await apiJson("/api/clients?limit=100&offset=0");
    state.clients = data.items || [];

    const sel = el("client-select");
    const prev = sel.value;
    sel.textContent = "";
    const defOpt = document.createElement("option");
    defOpt.value = "";
    defOpt.textContent = "-- Custom / One-off Client --";
    sel.appendChild(defOpt);
    for (const c of state.clients) {
      const opt = document.createElement("option");
      opt.value = String(c.id);
      opt.textContent = c.name;
      sel.appendChild(opt);
    }
    sel.value = prev;

    const listBox = el("clients-list");
    listBox.textContent = "";
    for (const c of state.clients) {
      const row = document.createElement("div");
      row.className = "ledger-item";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const title = document.createElement("strong");
      title.textContent = c.name;
      const sub = document.createElement("span");
      sub.className = "hint";
      sub.textContent = [c.email, c.phone, c.tax_id].filter(Boolean).join(" · ") || "No contact info";
      meta.append(title, sub);

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn btn-danger";
      btnDel.textContent = "Delete";
      btnDel.addEventListener("click", async () => {
        await apiJson(`/api/clients/${c.id}`, { method: "DELETE" });
        loadClients();
      });

      row.append(meta, btnDel);
      listBox.appendChild(row);
    }
  } catch {
    // ignore background error
  }
}

async function addClient() {
  const name = el("new-client-name").value.trim();
  if (!name) return;
  await apiJson("/api/clients", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name,
      email: el("new-client-email").value.trim() || null,
      phone: el("new-client-phone").value.trim() || null,
      tax_id: el("new-client-tax").value.trim() || null,
    }),
  });
  el("new-client-name").value = "";
  el("new-client-email").value = "";
  el("new-client-phone").value = "";
  el("new-client-tax").value = "";
  loadClients();
}

async function loadHealth() {
  try {
    const h = await apiJson("/api/health");
    const pill = el("health-pill");
    pill.textContent = `OCR:${h.ocr_engine} · PDF:${h.pdf_engine} · DB:${h.db_status}`;
    pill.classList.add("pill-ok");
  } catch {
    el("health-pill").textContent = "Engine offline";
  }
}

document.addEventListener("DOMContentLoaded", () => {
  el("issue-date").value = todayIso();
  setItemsTable([{ description: "Consulting Services", qty: "1", rate: "1500.00" }]);

  el("btn-tab-composer").addEventListener("click", () => switchView("composer"));
  el("btn-tab-invoices").addEventListener("click", () => switchView("invoices"));
  el("btn-tab-profile").addEventListener("click", () => switchView("profile"));

  el("btn-show-png").addEventListener("click", () => setOutputMode("png"));
  el("btn-show-pdf").addEventListener("click", () => setOutputMode("pdf"));
  el("btn-zoom-png").addEventListener("click", () => {
    const img = el("png-preview-img");
    const zoomed = img.classList.toggle("actual-size");
    el("btn-zoom-png").textContent = zoomed ? "Zoom: 100%" : "Zoom: Fit";
  });

  const dz = el("dropzone");
  const fi = el("file-input");
  dz.addEventListener("click", () => fi.click());
  dz.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fi.click();
    }
  });
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      handleFileUpload(e.dataTransfer.files[0]);
    }
  });
  fi.addEventListener("change", () => {
    if (fi.files && fi.files[0]) {
      handleFileUpload(fi.files[0]);
      fi.value = "";
    }
  });

  el("btn-sample-text").addEventListener("click", () => {
    el("raw-text-input").value = [
      "NORTHWIND TECH SUPPLIES",
      "Date: " + todayIso(),
      "Mechanical Keyboard  2x  @ ₹2,500.00  ₹5,000.00",
      "USB-C Dock           1   ₹3,200.00    ₹3,200.00",
      "Braided HDMI Cable   3 pcs @ ₹450.00  ₹1,350.00",
    ].join("\n");
  });
  el("btn-parse-text").addEventListener("click", handleParseText);
  el("btn-add-item").addEventListener("click", () => {
    el("items-tbody").appendChild(createItemRow());
    recalculatePreviewTotals();
  });
  el("btn-new-invoice").addEventListener("click", resetComposer);
  el("btn-preview-both").addEventListener("click", handlePreviewBoth);
  el("btn-save-invoice").addEventListener("click", handleSaveInvoice);

  el("currency").addEventListener("change", recalculatePreviewTotals);
  el("tax-rate").addEventListener("input", recalculatePreviewTotals);
  el("discount-amount").addEventListener("input", recalculatePreviewTotals);

  el("client-select").addEventListener("change", () => {
    const chosen = state.clients.find((c) => String(c.id) === el("client-select").value);
    if (!chosen) return;
    el("client-name").value = chosen.name || "";
    el("client-email").value = chosen.email || "";
    el("client-phone").value = chosen.phone || "";
    el("client-tax-id").value = chosen.tax_id || "";
    const addr = [chosen.address_line1, chosen.city, chosen.country].filter(Boolean).join(", ");
    el("client-address").value = addr;
  });

  el("btn-refresh-invoices").addEventListener("click", loadSavedInvoices);
  el("inv-search").addEventListener("input", loadSavedInvoices);
  el("inv-status-filter").addEventListener("change", loadSavedInvoices);
  el("btn-save-profile").addEventListener("click", saveProfile);
  el("btn-add-client").addEventListener("click", addClient);

  loadHealth();
  loadClients();

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      handleSaveInvoice();
    } else if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      if (el("view-composer").classList.contains("active")) {
        e.preventDefault();
        handlePreviewBoth();
      }
    }
  });
});
