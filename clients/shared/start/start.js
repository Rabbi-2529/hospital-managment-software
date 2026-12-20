/* The app's first page: which server, checked, remembered, then off to it.

   config.js (written at build time by clients/tools/prepare.mjs) says which app this is:
     window.HMS_APP = { variant: "staff" | "patient", name, server, colour }
   The hospital's server answers /.well-known/hms-app.json with where its staff and patients
   start (apps/core/webapp.py). Nothing else is stored here: the address and the language. */
(function () {
  "use strict";

  var app = window.HMS_APP || { variant: "staff", name: "Hospital", server: "", colour: "#0f766e" };
  var KEY = "hms-server";
  var LANG = "hms-language";

  var WORDS = {
    en: {
      title: app.name,
      label: app.variant === "patient" ? "Your hospital's website" : "Your hospital's server",
      hint: app.variant === "patient"
        ? "The address the hospital gave you, such as hospital.example.com."
        : "The address you use to sign in on a computer.",
      connect: "Connect",
      retry: "Try again",
      change: "Use another address",
      connecting: "Connecting to %s...",
      empty: "Type the address first.",
      bad: "That is not a web address.",
      plain: "Only a hospital's own network may use http://. Use https:// for anything else.",
      unreachable: "%s cannot be reached. Check the internet connection and the address.",
      notours: "%s answered, but it is not a hospital server of ours.",
    },
    bn: {
      title: app.name,
      label: app.variant === "patient" ? "আপনার হাসপাতালের ওয়েবসাইট" : "আপনার হাসপাতালের সার্ভার",
      hint: app.variant === "patient"
        ? "হাসপাতাল যে ঠিকানা দিয়েছে, যেমন hospital.example.com।"
        : "কম্পিউটারে সাইন ইন করতে যে ঠিকানা ব্যবহার করেন।",
      connect: "সংযোগ করুন",
      retry: "আবার চেষ্টা করুন",
      change: "অন্য ঠিকানা দিন",
      connecting: "%s এর সাথে সংযোগ হচ্ছে...",
      empty: "আগে ঠিকানাটি লিখুন।",
      bad: "এটি কোনো ওয়েব ঠিকানা নয়।",
      plain: "শুধু হাসপাতালের নিজস্ব নেটওয়ার্কে http:// চলে। অন্য সব ক্ষেত্রে https:// দিন।",
      unreachable: "%s এ পৌঁছানো যাচ্ছে না। ইন্টারনেট সংযোগ ও ঠিকানাটি দেখুন।",
      notours: "%s সাড়া দিয়েছে, কিন্তু এটি আমাদের হাসপাতালের সার্ভার নয়।",
    },
  };

  var $ = function (id) { return document.getElementById(id); };
  var lang = localStorage.getItem(LANG) || ((navigator.language || "").indexOf("bn") === 0 ? "bn" : "en");
  var lastError = null;

  function t(key, value) {
    var text = (WORDS[lang] || WORDS.en)[key] || WORDS.en[key];
    return value === undefined ? text : text.replace("%s", value);
  }

  function paint() {
    document.documentElement.lang = lang;
    document.documentElement.style.setProperty("--app", app.colour || "#0f766e");
    document.title = app.name;
    $("title").textContent = t("title");
    $("server-label").textContent = t("label");
    $("server-hint").textContent = t("hint");
    $("connect").textContent = t("connect");
    $("retry").textContent = t("retry");
    document.querySelectorAll("[data-lang]").forEach(function (button) {
      button.setAttribute("aria-pressed", String(button.dataset.lang === lang));
    });
    if (lastError) showError(lastError[0], lastError[1]);
  }

  function showError(key, value) {
    lastError = [key, value];
    $("error").textContent = t(key, value);
    $("error").hidden = false;
  }

  function showForm(value) {
    $("busy").hidden = true;
    $("form").hidden = false;
    if (value !== undefined) $("server").value = value;
    $("connect").disabled = false;
    $("server").focus();
  }

  function showBusy(origin) {
    $("form").hidden = true;
    $("busy").hidden = false;
    $("busy-text").textContent = t("connecting", origin.replace(/^https?:\/\//, ""));
  }

  /* A hospital's own network may run without a certificate; nothing on the open internet may. */
  function isPrivate(host) {
    return /^(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host) || /\.(local|lan|internal)$/.test(host);
  }

  function normalise(text) {
    var value = (text || "").trim();
    if (!value) return { error: "empty" };
    if (!/^https?:\/\//i.test(value)) value = "https://" + value;
    var url;
    try { url = new URL(value); } catch (e) { return { error: "bad" }; }
    if (!url.hostname || url.hostname.indexOf(".") === -1 && url.hostname !== "localhost") return { error: "bad" };
    if (url.protocol === "http:" && !isPrivate(url.hostname)) return { error: "plain" };
    return { origin: url.origin };
  }

  /* On a phone the request goes from the app itself: the start page is https://localhost and
     a hospital network's http:// server would otherwise be refused as mixed content. */
  function getJson(url) {
    var native = window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.CapacitorHttp;
    if (native) {
      return native.get({ url: url, connectTimeout: 8000, readTimeout: 8000, responseType: "json" }).then(function (r) {
        if (r.status !== 200) throw new Error("status " + r.status);
        return typeof r.data === "string" ? JSON.parse(r.data) : r.data;
      });
    }
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, 8000);
    return fetch(url, { cache: "no-store", signal: controller.signal }).then(function (r) {
      clearTimeout(timer);
      if (!r.ok) throw new Error("status " + r.status);
      return r.json();
    });
  }

  function connect(origin, remember) {
    showBusy(origin);
    var host = origin.replace(/^https?:\/\//, "");
    getJson(origin + "/.well-known/hms-app.json")
      .then(function (info) {
        if (!info || info.app !== "hms") {
          showForm(host);
          showError("notours", host);
          return;
        }
        if (remember) localStorage.setItem(KEY, origin);
        var path = app.variant === "patient" ? info.portal : info.staff;
        window.location.replace(origin + (path || "/"));
      })
      .catch(function () {
        showForm(host);
        showError("unreachable", host);
        $("retry").hidden = false;
      });
  }

  $("form").addEventListener("submit", function (event) {
    event.preventDefault();
    $("error").hidden = true;
    lastError = null;
    var result = normalise($("server").value);
    if (result.error) { showError(result.error); return; }
    $("connect").disabled = true;
    connect(result.origin, true);
  });

  $("retry").addEventListener("click", function () {
    var result = normalise($("server").value);
    if (!result.error) connect(result.origin, true);
  });

  document.querySelectorAll("[data-lang]").forEach(function (button) {
    button.addEventListener("click", function () {
      lang = button.dataset.lang;
      localStorage.setItem(LANG, lang);
      paint();
    });
  });

  paint();
  var changing = /[?&]change=1/.test(window.location.search);
  var saved = localStorage.getItem(KEY) || "";
  var start = saved || app.server || "";
  if (start && !changing) {
    connect(start, !saved);
  } else {
    showForm(start.replace(/^https:\/\//, ""));
  }
})();
