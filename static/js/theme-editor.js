/* Live preview for the appearance editor.
   Typing a colour repaints the sample pane instantly, before anything is saved,
   by writing the same custom properties the real page uses. */
(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    const form = document.querySelector("[data-theme-editor]");
    const preview = document.querySelector("[data-theme-preview]");
    if (!form || !preview) return;

    const MAP = {
      primary: "--primary",
      primary_hover: "--primary-hover",
      primary_subtle: "--primary-subtle",
      secondary: "--secondary",
      accent: "--accent",
      success: "--success",
      info: "--info",
      warning: "--warning",
      danger: "--danger",
      body_bg: "--body-bg",
      surface_bg: "--surface-bg",
      surface_alt_bg: "--surface-alt-bg",
      border_color: "--border-color",
      text_primary: "--text-primary",
      text_muted: "--text-muted",
      text_inverse: "--text-inverse",
      sidebar_bg: "--sidebar-bg",
      sidebar_text: "--sidebar-text",
      sidebar_active_bg: "--sidebar-active-bg",
      sidebar_active_text: "--sidebar-active-text",
      topbar_bg: "--topbar-bg",
      topbar_text: "--topbar-text",
    };

    function hexToRgb(hex) {
      const clean = (hex || "").replace("#", "");
      if (clean.length !== 6) return "0, 0, 0";
      return [0, 2, 4].map(function (i) {
        return parseInt(clean.substr(i, 2), 16);
      }).join(", ");
    }

    function paint() {
      form.querySelectorAll("[data-token]").forEach(function (input) {
        const token = input.dataset.token;
        const value = input.value;
        if (MAP[token]) {
          preview.style.setProperty(MAP[token], value);
          if (token === "primary") preview.style.setProperty("--primary-rgb", hexToRgb(value));
          if (token === "danger") preview.style.setProperty("--danger-rgb", hexToRgb(value));
        } else if (token === "border_radius") {
          preview.style.setProperty("--radius", value + "rem");
        } else if (token === "font_size_base") {
          preview.style.setProperty("--fs-base", value + "rem");
        } else if (token === "font_family") {
          preview.style.setProperty("--font-sans", value + ",system-ui,sans-serif");
        } else if (token === "sidebar_width") {
          preview.style.setProperty("--sidebar-w", value + "px");
        }
      });
      syncHexLabels();
    }

    function syncHexLabels() {
      form.querySelectorAll('input[type="color"][data-token]').forEach(function (input) {
        const label = form.querySelector('[data-hex-for="' + input.dataset.token + '"]');
        if (label) label.value = input.value;
      });
    }

    form.addEventListener("input", paint);

    // Typing a hex code by hand drives the colour picker, and vice versa.
    form.querySelectorAll("[data-hex-for]").forEach(function (text) {
      text.addEventListener("change", function () {
        const target = form.querySelector('[data-token="' + text.dataset.hexFor + '"]');
        if (target && /^#[0-9a-fA-F]{6}$/.test(text.value)) {
          target.value = text.value.toLowerCase();
          paint();
        }
      });
    });

    paint();
  });
})();
