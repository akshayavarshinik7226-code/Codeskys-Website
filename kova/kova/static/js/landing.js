(() => {
  "use strict";

  const menu = document.querySelector(".mobile-menu");
  if (!menu) return;

  menu.removeAttribute("onclick");
  menu.type = "button";
  menu.addEventListener("click", () => {
    const open = document.body.classList.toggle("menu-open");
    menu.setAttribute("aria-expanded", String(open));
  });
})();
