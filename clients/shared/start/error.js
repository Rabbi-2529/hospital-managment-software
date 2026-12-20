/* Shown by the phone apps when the hospital's server does not answer (Capacitor's errorPath). */
(function () {
  "use strict";
  var app = window.HMS_APP || {};
  var lang = localStorage.getItem("hms-language") || ((navigator.language || "").indexOf("bn") === 0 ? "bn" : "en");
  document.documentElement.lang = lang;
  document.documentElement.style.setProperty("--app", app.colour || "#0f766e");
  document.querySelectorAll("[data-en]").forEach(function (el) {
    el.textContent = el.getAttribute("data-" + lang) || el.getAttribute("data-en");
  });
  document.getElementById("again").addEventListener("click", function () {
    window.location.replace("index.html");
  });
  document.getElementById("other").addEventListener("click", function () {
    window.location.replace("index.html?change=1");
  });
})();
