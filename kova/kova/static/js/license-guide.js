/* The guide works without this file; it adds the Copy button. Used by the public page and by AI Assistant inside the application. */
window.LicenseGuide = function (root) {
  "use strict";
  const b = root.querySelector("#copy-guide");
  if (!b) return;
  const label = b.textContent;
  b.hidden = false;
  b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(await (await fetch("/help/" + b.dataset.guide + ".md")).text()); b.textContent = "Copied"; }
    catch (_) { b.textContent = "Copy failed"; }
    setTimeout(() => { b.textContent = label; }, 2500);
  });
  // inside the application the address carries the page, so the contents list scrolls without changing it
  root.querySelectorAll(".guide-toc a").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); root.querySelector(a.getAttribute("href")).scrollIntoView({ block: "start" }); }));
};
if (!document.getElementById("shell")) {
  try { document.documentElement.setAttribute("data-theme", localStorage.getItem("kova-theme") || "dark"); } catch (_) {}
  window.LicenseGuide(document);
}
