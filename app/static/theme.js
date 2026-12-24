// Applies the saved theme and menu state before the page is drawn.
(() => {
  let saved = null;
  try { saved = localStorage.getItem("theme"); } catch { /* storage is blocked */ }
  const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = saved || (dark ? "dark" : "light");
  try {
    document.documentElement.classList.toggle("nav-closed", localStorage.getItem("nav") === "closed");
  } catch { /* storage is blocked */ }
})();
