/* The license guide works without this file; it only adds the button that copies the guide for an AI assistant. */
(function () {
  "use strict";
  try { document.documentElement.setAttribute("data-theme", localStorage.getItem("kova-theme") || "dark"); } catch (_) {}
  const b = document.getElementById("copy-guide"), label = b.textContent;
  b.hidden = false;
  b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(await (await fetch("/help/license.md")).text()); b.textContent = "Copied"; }
    catch (_) { b.textContent = "Could not copy. Please try again"; }
    setTimeout(() => { b.textContent = label; }, 2500);
  });
})();
