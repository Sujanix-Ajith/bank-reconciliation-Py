// Small helpers for the server-rendered screens. Nothing here is needed for the rules to hold.
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

$("#theme")?.addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("theme", next); } catch { /* storage is blocked */ }
});

const menu = $("#menu");
const setMenu = (open) => {
  document.body.classList.toggle("nav-open", open);
  menu?.setAttribute("aria-expanded", String(open));
};
menu?.addEventListener("click", (event) => {
  event.stopPropagation();
  if (matchMedia("(max-width: 760px)").matches) { setMenu(true); return; }
  const closed = document.documentElement.classList.toggle("nav-closed");
  menu.setAttribute("aria-expanded", String(!closed));
  try { localStorage.setItem("nav", closed ? "closed" : "open"); } catch { /* storage is blocked */ }
});
$("#panel-toggle")?.addEventListener("click", (event) => {
  const closed = $(".body").classList.toggle("panel-closed");
  event.currentTarget.setAttribute("aria-expanded", String(!closed));
});
document.addEventListener("click", (event) => { if (!event.target.closest(".nav")) setMenu(false); });
document.addEventListener("keydown", (event) => { if (event.key === "Escape") setMenu(false); });

document.addEventListener("submit", (event) => {
  const question = event.submitter?.dataset.confirm || event.target.dataset.confirm;
  if (question && !window.confirm(question)) { event.preventDefault(); return; }
  if (event.target.method === "post") {
    // Wait a tick so that the pressed button is still part of the form data.
    setTimeout(() => $$("button", event.target).forEach((b) => { b.disabled = true; }));
  }
});
window.addEventListener("pageshow", (event) => { if (event.persisted) location.reload(); });
$$("[data-autosubmit]").forEach((el) => el.addEventListener("change", () => el.form.submit()));

// Category level first, then only the categories of that level.
$$("select[data-level-source]").forEach((target) => {
  const source = document.getElementById(target.dataset.levelSource);
  const offset = Number(target.dataset.levelOffset || 0);
  const options = $$("option[data-level]", target);
  const apply = () => {
    const level = Number(source.value) + offset;
    options.forEach((o) => o.remove());
    options.filter((o) => Number(o.dataset.level) === level).forEach((o) => target.append(o));
    if (!target.selectedOptions.length) target.selectedIndex = 0;
    const wrap = target.closest(".field");
    if (offset) {
      wrap.classList.toggle("hidden", level < 1);
      $("#type-field")?.classList.toggle("hidden", level >= 1);
    }
  };
  source.addEventListener("change", () => { apply(); target.value = ""; });
  apply();
});

// Upload: show the closing balance of the previous month.
const upload = $("#upload");
if (upload) {
  const refresh = async () => {
    const values = new URLSearchParams(new FormData(upload));
    const bank = values.get("bank_id");
    $("#template").href = `/statements/template?bank_id=${bank}`;
    const query = new URLSearchParams({ bank_id: bank, year: values.get("year"), month: values.get("month") });
    let result = { balance: "", message: "" };
    if (bank) {
      const response = await fetch(`/statements/previous-closing?${query}`);
      if (response.redirected) { location.href = "/login?expired"; return; }
      if (response.ok) result = await response.json();
    }
    $("#previous").value = result.balance;
    $("#previous-note").textContent = result.message;
  };
  $$("select", upload).forEach((el) => el.addEventListener("change", refresh));
  refresh();
}

// Reconciliation: select lines and tag them in the panel.
const tagging = $("#tagging");
if (tagging) {
  const boxes = $$("input[name=line_id]");
  const all = $("#select-all");
  const fill = (name, value) => { const el = tagging.elements[name]; if (el) el.value = value ?? ""; };
  const update = (changed) => {
    const picked = boxes.filter((b) => b.checked);
    boxes.forEach((b) => b.closest("tr").classList.toggle("selected", b.checked));
    if (all) {
      all.checked = picked.length > 0 && picked.length === boxes.length;
      all.indeterminate = picked.length > 0 && picked.length < boxes.length;
    }
    const reversal = picked.some((b) => b.dataset.reversal);
    $("#picked").textContent = picked.length === 1 ? "1 line selected" : `${picked.length} lines selected`;
    $$("[data-needs=lines]", tagging).forEach((el) => { el.disabled = !picked.length || reversal; });
    $$("[data-needs=pair]", tagging).forEach((el) => { el.disabled = picked.length !== 2 || reversal; });
    $$("[data-needs=reversal]", tagging).forEach((el) => { el.classList.toggle("hidden", !reversal); });
    if (changed && picked.length === 1) {
      const d = picked[0].dataset;
      fill("category_id", d.category); fill("vendor_id", d.vendor); fill("project_id", d.project);
      fill("trans_month", d.trans); fill("bill_month", d.bill);
    }
    const patterns = new Set(picked.map((b) => b.dataset.pattern));
    fill("pattern", patterns.size === 1 ? [...patterns][0] : "");
    tagging.elements.pattern.disabled = patterns.size > 1;
    $("#pattern-note").textContent = patterns.size > 1
      ? `One rule is saved for each of the ${patterns.size} narrations.`
      : "Words that must appear in the narration, in this order.";
  };
  boxes.forEach((b) => b.addEventListener("change", () => update(true)));
  all?.addEventListener("change", () => { boxes.forEach((b) => { b.checked = all.checked; }); update(true); });
  const save = tagging.elements.save_as_rule;
  const showRule = () => $("#rule-fields").classList.toggle("hidden", !save.checked);
  save.addEventListener("change", showRule);
  showRule(); update(false);
}
