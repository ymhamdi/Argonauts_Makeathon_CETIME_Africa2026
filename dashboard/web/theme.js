/* Theme before first paint (an external file: the page's CSP forbids inline scripts).
   Light by default (projector); ?theme=dark|light, or the header switch (remembered). */
(function () {
  "use strict";
  var t = new URLSearchParams(location.search).get("theme");
  if (t !== "light" && t !== "dark") {
    try {
      t = localStorage.getItem("argo-theme");
    } catch (e) {
      t = null;
    }
  }
  document.documentElement.dataset.theme = t === "dark" ? "dark" : "light";
})();
