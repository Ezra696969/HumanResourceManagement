/* Helper frontend Sistem HRM Kelompok 12 */

function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatRupiah(amount) {
  const num = Number(amount || 0);
  return "Rp " + num.toLocaleString("id-ID");
}

function showToast(message, type = "success") {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const colors = {
    success: "bg-emerald-700 text-white",
    error: "bg-rose-700 text-white",
    info: "bg-slate-800 text-white",
  };
  const el = document.createElement("div");
  el.className = `px-4 py-3 rounded-lg shadow-lg text-sm font-medium flex items-center gap-2 transition-all ${colors[type] || colors.info}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.classList.add("opacity-0");
    setTimeout(() => el.remove(), 300);
  }, 3800);
}

async function apiFetch(url, options = {}) {
  const opts = {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  };
  const res = await fetch(url, opts);
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const detail = data?.detail;
    const msg =
      data?.error?.message ||
      (typeof detail === "string"
        ? detail
        : detail?.error?.message || detail?.error?.error || detail?.message || detail?.error || JSON.stringify(detail || `HTTP ${res.status}`));
    throw new Error(msg);
  }
  return data;
}

function statusBadge(status) {
  const s = String(status || "").toUpperCase();
  const map = {
    AKTIF: "badge-green",
    ONLINE: "badge-green",
    APPROVED: "badge-green",
    PAID: "badge-green",
    VALID: "badge-green",
    HIRED: "badge-green",
    FILLED: "badge-green",
    HADIR: "badge-green",
    VERIFIED_FINANCE: "badge-green",
    APPLIED_TO_PAYROLL: "badge-green",
    CUKUP: "badge-green",
    SENT_TO_FINANCE: "badge-blue",
    POSTED: "badge-blue",
    FINAL: "badge-blue",
    INTERVIEW: "badge-blue",
    OPEN: "badge-blue",
    SCREENING: "badge-purple",
    OFFERED: "badge-purple",
    PENDING: "badge-amber",
    PENDING_APPROVAL: "badge-amber",
    PENDING_FINANCE_APPROVAL: "badge-amber",
    PARTIAL_PAID: "badge-amber",
    UNPAID: "badge-amber",
    BELUM_CEK: "badge-amber",
    CUTI: "badge-amber",
    TERLAMBAT: "badge-amber",
    DRAFT: "badge-slate",
    INTERNAL: "badge-slate",
    CRM_SALES: "badge-purple",
    SCM_OPS: "badge-blue",
    FINANCE: "badge-amber",
    NONAKTIF: "badge-red",
    OFFLINE: "badge-red",
    REJECTED: "badge-red",
    BUDGET_INSUFFICIENT: "badge-red",
    KURANG: "badge-red",
    TIDAK_DITEMUKAN: "badge-red",
    FAILED: "badge-red",
    ALPHA: "badge-red",
  };
  return `<span class="badge ${map[s] || "badge-slate"}">${esc(s)}</span>`;
}

function laborCategoryBadge(cat) {
  const c = String(cat || "INDIRECT_LABOR").toUpperCase();
  if (c === "DIRECT_LABOR") return `<span class="badge badge-blue">Direct Labor (HPP)</span>`;
  if (c === "COMMERCIAL_SALES") return `<span class="badge badge-purple">Sales (Commercial)</span>`;
  return `<span class="badge badge-slate">Indirect (Overhead)</span>`;
}

function shiftBadge(code) {
  const s = String(code || "SHIFT_1").toUpperCase();
  if (s === "SHIFT_2") return `<span class="badge badge-amber">Shift 2 · Sore</span>`;
  if (s === "SHIFT_3") return `<span class="badge badge-purple">Shift 3 · Malam</span>`;
  return `<span class="badge badge-slate">Shift 1 · Pagi</span>`;
}

function openModal(id) {
  const m = document.getElementById(id);
  if (m) m.classList.remove("hidden");
}

function closeModal(id) {
  const m = document.getElementById(id);
  if (m) m.classList.add("hidden");
}
