/* ===========================================================================
   Hospital Management System -- shared front-end behaviour.

   The one rule that matters here: colours are never written in JavaScript
   either. Anything that needs one (charts, calendars) reads the CSS custom
   properties off :root, so it follows the hospital's palette automatically --
   including when the light/dark switch is flipped without a reload.
   =========================================================================== */
(function () {
  "use strict";

  const HMS = (window.HMS = window.HMS || {});

  /* A word the page wrote in its own language (templates/partials/_js_text.html). */
  HMS.t = function (english) {
    const words = window.HMS_TEXT || {};
    return words[english] || english;
  };

  /* Django writes "---------" for "nothing chosen yet". Done here, before any page
     script turns the select into a Select2, so the dropdowns show the words too. */
  document.querySelectorAll("select option").forEach(function (option) {
    if (/^-{3,}$/.test(option.textContent.trim())) option.textContent = HMS.t("Select...");
  });

  /* ------------------------------------------------------------ tokens */
  HMS.token = function (name, fallback) {
    const value = getComputedStyle(document.documentElement).getPropertyValue("--" + name);
    return (value || "").trim() || fallback || "";
  };

  /** The categorical series colours for charts, straight from the theme. */
  HMS.chartPalette = function () {
    return [
      HMS.token("primary", "#0f766e"),
      HMS.token("info", "#0284c7"),
      HMS.token("accent", "#f59e0b"),
      HMS.token("success", "#16a34a"),
      HMS.token("danger", "#dc2626"),
      HMS.token("secondary", "#64748b"),
      HMS.token("warning", "#d97706"),
    ];
  };

  /** Applies theme colours to Chart.js defaults. Called on load and on theme change. */
  HMS.applyChartTheme = function () {
    if (typeof window.Chart === "undefined") return;
    const Chart = window.Chart;
    Chart.defaults.font.family = HMS.token("font-sans", "system-ui");
    Chart.defaults.color = HMS.token("text-muted", "#64748b");
    Chart.defaults.borderColor = HMS.token("border-color", "#e2e8f0");
    Chart.defaults.plugins.legend.labels.color = HMS.token("text-primary", "#0f172a");
    Chart.defaults.plugins.tooltip.backgroundColor = HMS.token("surface-bg", "#fff");
    Chart.defaults.plugins.tooltip.titleColor = HMS.token("text-primary", "#0f172a");
    Chart.defaults.plugins.tooltip.bodyColor = HMS.token("text-muted", "#64748b");
    Chart.defaults.plugins.tooltip.borderColor = HMS.token("border-color", "#e2e8f0");
    Chart.defaults.plugins.tooltip.borderWidth = 1;
    (Chart.instances ? Object.values(Chart.instances) : []).forEach(function (chart) {
      chart.update("none");
    });
  };

  /* ------------------------------------------------------------ theme mode */
  // Keyed per user: hospital workstations are shared, so a browser-wide key would hand
  // one person's light/dark choice to whoever signs in after them.
  function modeKey() {
    return document.body.dataset.themeKey || "hms-theme-mode:anon";
  }

  function systemPrefersDark() {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  }

  HMS.resolveMode = function (mode) {
    return mode === "system" || !mode ? (systemPrefersDark() ? "dark" : "light") : mode;
  };

  HMS.applyMode = function (mode) {
    const resolved = HMS.resolveMode(mode);
    const root = document.documentElement;
    root.setAttribute("data-theme", resolved);
    root.setAttribute("data-bs-theme", resolved); // keeps Bootstrap components in step
    root.dataset.themeChoice = mode || "system";
    window.setTimeout(HMS.applyChartTheme, 0);
    document.dispatchEvent(new CustomEvent("hms:theme-changed", { detail: { mode: resolved } }));
  };

  HMS.setMode = function (mode) {
    localStorage.setItem(modeKey(), mode);
    HMS.applyMode(mode);
    const url = document.body.dataset.themeToggleUrl;
    if (!url) return;
    const data = new FormData();
    data.append("mode", mode);
    data.append("csrfmiddlewaretoken", HMS.csrfToken());
    fetch(url, { method: "POST", body: data, headers: { "X-Requested-With": "XMLHttpRequest" } }).catch(
      function () {
        /* the choice still applies locally */
      }
    );
  };

  HMS.csrfToken = function () {
    const input = document.querySelector("input[name=csrfmiddlewaretoken]");
    if (input) return input.value;
    const match = document.cookie.match(/csrftoken=([^;]+)/);
    return match ? match[1] : "";
  };

  /* ------------------------------------------------------------ datatables */
  /**
   * Server-side DataTable wired to a ServerSideDataTableView endpoint.
   *
   *   HMS.dataTable("#staff-table", { url: "/accounts/staff/data/", columns: [...] });
   */
  HMS.dataTable = function (selector, options) {
    const $ = window.jQuery;
    if (!$ || !$(selector).length) return null;
    options = options || {};
    // The URL may live on the element as data-url, which keeps it next to the markup
    // that uses it rather than repeated in a script block.
    const url = options.url || $(selector).data("url");
    // extraParams is a function so filters that change (a status dropdown, a date
    // range) are read at request time; extraData stays for fixed values.
    const extra = options.extraParams
      ? function (d) { $.extend(d, options.extraData || {}); options.extraParams(d); return d; }
      : options.extraData || {};
    const settings = $.extend(
      true,
      {
        processing: true,
        serverSide: true,
        stateSave: true,
        stateDuration: 60 * 60 * 24 * 30,
        pageLength: 25,
        lengthMenu: [10, 25, 50, 100],
        pagingType: "simple_numbers",
        order: [],
        // Search sits in the table's toolbar (moved there below), the page size beside
        // the count at the foot, so the rows start right under the toolbar.
        layout: {
          topStart: null,
          topEnd: "search",
          bottomStart: ["info", "pageLength"],
          bottomEnd: "paging",
        },
        language: {
          search: "",
          searchPlaceholder: HMS.t("Search..."),
          emptyTable: HMS.t("Nothing here yet."),
          zeroRecords: HMS.t("No match for that search."),
          processing: HMS.t("Loading..."),
          info: HMS.t("Showing _START_ to _END_ of _TOTAL_"),
          infoEmpty: HMS.t("Nothing to show"),
          infoFiltered: HMS.t("(out of _MAX_)"),
          lengthMenu: HMS.t("_MENU_ per page"),
          paginate: { first: HMS.t("First"), last: HMS.t("Last"), next: HMS.t("Next"), previous: HMS.t("Previous") },
        },
        ajax: { url: url, data: extra },
      },
      options.dt || {}
    );
    settings.columns = options.columns;
    const table = $(selector).DataTable(settings);
    tidyTable(table);
    if (options.exportButton) {
      $(options.exportButton).on("click", function (event) {
        event.preventDefault();
        const params = new URLSearchParams(table.ajax.params() || {});
        params.set("export", "csv");
        window.location = url + "?" + params.toString();
      });
    }
    return table;
  };

  /* One toolbar per list: filters on the left, then search and export on the right.
     A list without a toolbar of its own gets one, so every list reads the same. */
  function tidyTable(table) {
    const $ = window.jQuery;
    const container = $(table.table().container());
    const search = container.find(".dt-search").first();
    if (!search.length) return;
    let toolbar = container.prevAll(".table-toolbar").first();
    if (!toolbar.length) toolbar = $('<div class="table-toolbar"></div>').insertBefore(container);
    search.addClass("table-search").find("label").remove();
    search.prepend('<i class="bi bi-search" aria-hidden="true"></i>');
    search.find("input").attr("aria-label", HMS.t("Search..."));
    let spacer = toolbar.children(".spacer").first();
    if (!spacer.length) spacer = $('<div class="spacer"></div>').appendTo(toolbar);
    spacer.after(search);
    // The row the search box came from is empty now.
    container.children(".row, .dt-layout-row").each(function () {
      if (!$(this).find("table").length && !$(this).text().trim() && !$(this).find("input, select").length) {
        $(this).remove();
      }
    });
    container.children(".row, .dt-layout-row").last().addClass("table-foot");
    // A row with an Open link opens with a click anywhere on it.
    const body = $(table.table().body());
    table.on("draw", function () {
      body.children("tr").each(function () {
        if ($(this).find("a.row-open").length) $(this).addClass("is-link");
      });
    });
    body.on("click", "tr.is-link", function (event) {
      if ($(event.target).closest("a, button, input, select, label, .dropdown").length) return;
      const link = $(this).find("a.row-open").first().attr("href");
      if (!link) return;
      if (event.ctrlKey || event.metaKey) window.open(link, "_blank");
      else window.location = link;
    });
  }

  /* ------------------------------------------------------ branch switcher */
  function initBranchSwitch() {
    var select = document.getElementById("branch-select");
    var form = document.getElementById("branch-switch");
    if (!select || !form) return;
    select.addEventListener("change", function () {
      form.action = select.value;
      form.submit();
    });
  }

  /* ------------------------------------------------------------ calendar */
  /* Date, month, time and date-and-time fields get a calendar in the hospital's
     colours instead of the browser's own, as MediPOS does. The real <input> keeps
     sending what it always sent (2027-01-12, 2027-01, 10:30, 2027-01-12T10:30), so no
     form changes; people see "12 Jan 2027". Add data-native to keep the browser's. */
  const PICKERS = {
    date: { dateFormat: "Y-m-d", altFormat: "j M Y" },
    month: { dateFormat: "Y-m", altFormat: "M Y" },
    "datetime-local": { dateFormat: "Y-m-d\\TH:i", altFormat: "j M Y, H:i", enableTime: true, time_24hr: true },
    time: { dateFormat: "H:i", altFormat: "H:i", enableTime: true, noCalendar: true, time_24hr: true },
  };

  function pickerFooter(instance, withToday) {
    const bar = document.createElement("div");
    bar.className = "picker-footer";
    const buttons = withToday ? [[HMS.t("Today"), function () { instance.setDate(new Date(), true); instance.close(); }]] : [];
    buttons.push([HMS.t("Clear"), function () { instance.clear(); instance.close(); }]);
    buttons.forEach(function (pair) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = pair[0];
      button.addEventListener("click", pair[1]);
      bar.appendChild(button);
    });
    instance.calendarContainer.appendChild(bar);
  }

  HMS.initDatePickers = function (root) {
    if (!window.flatpickr) return;
    // In Bangla the months and weekdays are Bangla too (flatpickr's l10n/bn.js).
    if (document.documentElement.lang.indexOf("bn") === 0 && window.flatpickr.l10ns && window.flatpickr.l10ns.bn) {
      window.flatpickr.localize(window.flatpickr.l10ns.bn);
    }
    const scope = typeof root === "string" ? document.querySelector(root) : root || document;
    if (!scope) return;
    const query = Object.keys(PICKERS).map(function (type) { return 'input[type="' + type + '"]:not([data-native])'; });
    scope.querySelectorAll(query.join(",")).forEach(function (el) {
      if (el._flatpickr || el.readOnly) return;
      // Read now: the picker turns the field into a hidden one.
      const type = el.type;
      const kind = PICKERS[type];
      const month = type === "month";
      const label = el.id ? document.querySelector('label[for="' + el.id + '"]') : null;
      const options = Object.assign({}, kind, {
        altInput: true,
        altInputClass: el.className + " date-input",
        allowInput: true,
        disableMobile: true,
        static: !!el.closest(".modal"),
        minDate: el.min || null,
        maxDate: el.max || null,
        plugins: month && window.monthSelectPlugin ? [new window.monthSelectPlugin({ shorthand: true, dateFormat: "Y-m", altFormat: "M Y" })] : [],
        onReady: function (_dates, _text, instance) {
          const alt = instance.altInput;
          alt.placeholder = el.placeholder || "";
          if (el.getAttribute("aria-label")) alt.setAttribute("aria-label", el.getAttribute("aria-label"));
          else if (label) alt.setAttribute("aria-label", label.textContent.trim());
          if (label) label.setAttribute("for", alt.id = el.id + "-shown");
          // A calendar or clock beside the text, so it still looks like something to pick.
          const box = document.createElement("span");
          box.className = "date-field";
          // A width set on the field itself belongs to what is shown now.
          box.style.cssText = el.style.cssText;
          alt.parentNode.insertBefore(box, alt);
          box.appendChild(alt);
          const icon = document.createElement("i");
          icon.className = "bi " + (type === "time" ? "bi-clock" : "bi-calendar3") + " date-field-icon";
          icon.setAttribute("aria-hidden", "true");
          box.appendChild(icon);
          pickerFooter(instance, type !== "time");
        },
        // Scripts that listen to the field (slots for a day, totals) hear a picked date too.
        onChange: function () {
          el.dispatchEvent(new Event("input", { bubbles: true }));
        },
      });
      window.flatpickr(el, options);
    });
  };

  /* ------------------------------------------------------------ select2 */
  /* What the empty choice says ("All branches"), unless it is only dashes. */
  function emptyLabel($el) {
    const text = $el.find('option[value=""]').first().text().trim();
    return /^-*$/.test(text) ? "" : text;
  }

  HMS.initSelect2 = function (root) {
    const $ = window.jQuery;
    if (!$ || !$.fn.select2) return;
    $(root || document)
      .find("select.select2")
      .each(function () {
        const $el = $(this);
        if ($el.data("select2")) return;
        const config = {
          theme: "bootstrap-5",
          width: "100%",
          placeholder: $el.data("placeholder") || emptyLabel($el) || HMS.t("Select..."),
          allowClear: !$el.prop("required"),
          dropdownParent: $el.closest(".modal").length ? $el.closest(".modal") : $(document.body),
        };
        const source = $el.data("ajax-url");
        if (source) {
          config.minimumInputLength = $el.data("min-length") || 0;
          config.ajax = {
            url: source,
            dataType: "json",
            delay: 200,
            data: function (params) {
              return { q: params.term || "", page: params.page || 1 };
            },
            processResults: function (data) {
              return data;
            },
            cache: true,
          };
          config.templateResult = function (item) {
            if (!item.id) return item.text;
            if (!item.subtitle) return item.text;
            return $(
              "<span>" +
                $("<b>").text(item.text).html() +
                '<small class="select2-result-subtitle">' +
                $("<span>").text(item.subtitle).html() +
                "</small></span>"
            );
          };
        }
        $el.select2(config);
      });
  };

  /* ------------------------------------------------------------ command palette */
  function initPalette() {
    const backdrop = document.getElementById("command-palette");
    if (!backdrop) return;
    const input = backdrop.querySelector("input");
    const results = backdrop.querySelector(".palette-results");
    const url = backdrop.dataset.searchUrl;
    let timer = null;

    function open() {
      backdrop.classList.add("is-open");
      input.value = "";
      results.innerHTML = '<div class="palette-group-label">' + escapeHtml(HMS.t("Type at least two letters")) + "</div>";
      input.focus();
    }
    function close() {
      backdrop.classList.remove("is-open");
    }

    document.addEventListener("keydown", function (event) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        backdrop.classList.contains("is-open") ? close() : open();
      } else if (event.key === "Escape") {
        close();
      }
    });
    document.querySelectorAll("[data-palette-open]").forEach(function (trigger) {
      trigger.addEventListener("click", open);
    });
    backdrop.addEventListener("click", function (event) {
      if (event.target === backdrop) close();
    });

    // Pages of the menu whose name matches, so a page can be found by typing its name.
    function pagesMatching(term) {
      const seen = {};
      const found = [];
      document.querySelectorAll(".sidebar-nav a.nav-item[href]").forEach(function (link) {
        const title = (link.textContent || "").trim();
        const section = link.closest(".nav-section");
        const heading = section && section.querySelector(".nav-toggle .nav-label");
        const where = heading ? heading.textContent.trim() : "";
        const words = (title + " " + where).toLowerCase();
        if (words.indexOf(term.toLowerCase()) === -1 || seen[link.href]) return;
        seen[link.href] = true;
        found.push({ title: title, subtitle: where, url: link.getAttribute("href") });
      });
      return found.slice(0, 6);
    }

    input.addEventListener("input", function () {
      window.clearTimeout(timer);
      const term = input.value.trim();
      if (term.length < 2) {
        results.innerHTML = '<div class="palette-group-label">' + escapeHtml(HMS.t("Type at least two letters")) + "</div>";
        return;
      }
      timer = window.setTimeout(function () {
        fetch(url + "?q=" + encodeURIComponent(term))
          .then(function (response) {
            return response.json();
          })
          .then(function (data) {
            const pages = pagesMatching(term);
            const groups = (pages.length ? [{ label: HMS.t("Pages"), items: pages }] : []).concat(data.groups);
            if (!groups.length) {
              results.innerHTML = '<div class="palette-group-label">' + escapeHtml(HMS.t("No match")) + "</div>";
              return;
            }
            results.innerHTML = groups
              .map(function (group) {
                const items = group.items
                  .map(function (item) {
                    return (
                      '<a class="palette-result" href="' +
                      item.url +
                      '">' +
                      escapeHtml(item.title) +
                      (item.subtitle ? "<small>" + escapeHtml(item.subtitle) + "</small>" : "") +
                      "</a>"
                    );
                  })
                  .join("");
                return '<div class="palette-group-label">' + escapeHtml(group.label) + "</div>" + items;
              })
              .join("");
          });
      }, 180);
    });
  }

  function escapeHtml(value) {
    const div = document.createElement("div");
    div.textContent = value == null ? "" : value;
    return div.innerHTML;
  }

  /* ------------------------------------------------------------- toasts */
  /* Server-rendered messages come through templates/partials/_messages.html. This is
     for the things that happen without a page load -- dragging an appointment to a
     slot the server then refuses, above all, where a silent snap-back would leave
     the user with no idea why. */
  HMS.toast = function (text, kind) {
    let stack = document.querySelector(".toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.className = "toast-stack";
      document.body.appendChild(stack);
    }
    const toast = document.createElement("div");
    toast.className = "toast " + (kind || "info");
    toast.textContent = text;
    toast.dataset.autohide = kind === "error" ? "9000" : "5000";
    stack.appendChild(toast);
    window.setTimeout(function () {
      toast.style.transition = "opacity .3s ease";
      toast.style.opacity = "0";
      window.setTimeout(function () { toast.remove(); }, 300);
    }, parseInt(toast.dataset.autohide, 10));
    return toast;
  };

  /* -------------------------------------------------- webcam photo capture */
  /* Takes a still from the camera and drops it into a hidden field as a data URL.
     A canvas has nothing to put in a file input, so the form decodes the base64
     server-side -- see the note at the top of apps/patients/forms.py.
     The stream is stopped the moment a picture is taken or the page is left: a
     camera light that stays on after a receptionist has moved on is alarming, and
     reasonably so. */
  HMS.photoCapture = function (selector, targetSelector) {
    const root = typeof selector === "string" ? document.querySelector(selector) : selector;
    const target = document.querySelector(targetSelector);
    if (!root || !target) return;

    const video = root.querySelector("[data-photo-video]");
    const canvas = root.querySelector("[data-photo-canvas]");
    const preview = root.querySelector("[data-photo-preview]");
    const idle = root.querySelector("[data-photo-idle]");
    const errorBox = root.querySelector("[data-photo-error]");
    const startBtn = root.querySelector("[data-photo-start]");
    const takeBtn = root.querySelector("[data-photo-take]");
    const clearBtn = root.querySelector("[data-photo-clear]");
    let stream = null;

    function stop() {
      if (stream) {
        stream.getTracks().forEach(function (track) { track.stop(); });
        stream = null;
      }
      video.hidden = true;
      takeBtn.hidden = true;
    }

    function fail(message) {
      stop();
      errorBox.textContent = message;
      errorBox.hidden = false;
      startBtn.hidden = false;
    }

    startBtn.addEventListener("click", function () {
      errorBox.hidden = true;
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        fail(HMS.t("This browser cannot reach a camera. Upload a photo file instead."));
        return;
      }
      navigator.mediaDevices
        .getUserMedia({ video: { width: 640, height: 480 }, audio: false })
        .then(function (media) {
          stream = media;
          video.srcObject = media;
          video.hidden = false;
          takeBtn.hidden = false;
          startBtn.hidden = true;
          if (idle) idle.hidden = true;
        })
        .catch(function () {
          fail(HMS.t("The camera could not be opened. Check the browser's camera permission, or upload a file."));
        });
    });

    takeBtn.addEventListener("click", function () {
      canvas.width = video.videoWidth || 640;
      canvas.height = video.videoHeight || 480;
      canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
      const data = canvas.toDataURL("image/jpeg", 0.85);
      target.value = data;
      preview.src = data;
      preview.hidden = false;
      stop();
      startBtn.hidden = false;
      startBtn.textContent = HMS.t("Retake");
      clearBtn.hidden = false;
    });

    clearBtn.addEventListener("click", function () {
      target.value = "";
      preview.removeAttribute("src");
      preview.hidden = true;
      clearBtn.hidden = true;
      if (idle) idle.hidden = false;
    });

    window.addEventListener("pagehide", stop);
  };

  HMS.escapeHtml = escapeHtml;

  /* ------------------------------------------------------------ table cells */
  /* Text in a table's JSON arrives already escaped: see `shown` in datatables.py. */
  HMS.badge = function (state) {
    return state && state.label ? '<span class="badge ' + state.css + '">' + state.label + "</span>" : "";
  };
  HMS.openLink = function (url) {
    return (
      '<a class="row-open" href="' + url + '">' + escapeHtml(HMS.t("Open")) +
      ' <i class="bi bi-chevron-right" aria-hidden="true"></i></a>'
    );
  };

  /* ------------------------------------------------------------ shell */
  function initShell() {
    const shell = document.querySelector(".app-shell");
    if (!shell) return;

    const collapseKey = "hms-sidebar-collapsed";
    if (localStorage.getItem(collapseKey) === "1") shell.classList.add("is-collapsed");

    const toggle = document.querySelector("[data-sidebar-toggle]");
    if (toggle) {
      toggle.addEventListener("click", function () {
        if (window.innerWidth <= 992) {
          shell.classList.toggle("is-mobile-open");
          return;
        }
        shell.classList.toggle("is-collapsed");
        localStorage.setItem(collapseKey, shell.classList.contains("is-collapsed") ? "1" : "0");
      });
    }

    // Narrowed to icons, a section has nowhere to open: widen the sidebar instead.
    document.querySelectorAll(".sidebar-nav .nav-toggle").forEach(function (button) {
      button.addEventListener("click", function () {
        if (shell.classList.contains("is-collapsed")) {
          shell.classList.remove("is-collapsed");
          localStorage.setItem(collapseKey, "0");
        }
      });
    });

    // Typing in the filter shows the pages that match, with their sections opened,
    // and empties it back to how it was.
    const search = document.querySelector("[data-menu-search]");
    if (search) {
      search.addEventListener("input", function () {
        const term = search.value.trim().toLowerCase();
        document.querySelectorAll(".sidebar-nav .nav-group").forEach(function (group) {
          let groupShows = false;
          group.querySelectorAll(":scope > .nav-item, :scope > .nav-section").forEach(function (entry) {
            const children = entry.querySelector(".nav-children");
            const title = (entry.querySelector(".nav-label") || entry).textContent.toLowerCase();
            let shows = !term || title.indexOf(term) !== -1;
            if (children) {
              let anyChild = false;
              children.querySelectorAll(".nav-child").forEach(function (child) {
                const hit = !term || shows || child.textContent.toLowerCase().indexOf(term) !== -1;
                child.style.display = hit ? "" : "none";
                anyChild = anyChild || hit;
              });
              shows = shows || anyChild;
              if (term) {
                children.classList.toggle("is-filtered-open", shows);
              } else {
                children.classList.remove("is-filtered-open");
              }
            }
            entry.style.display = shows ? "" : "none";
            groupShows = groupShows || shows;
          });
          group.style.display = groupShows ? "" : "none";
        });
      });
    }

    document.querySelectorAll("[data-theme-set]").forEach(function (button) {
      button.addEventListener("click", function () {
        HMS.setMode(button.dataset.themeSet);
      });
    });

    const modeToggle = document.querySelector("[data-theme-toggle]");
    if (modeToggle) {
      modeToggle.addEventListener("click", function () {
        const current = HMS.resolveMode(document.documentElement.dataset.themeChoice);
        HMS.setMode(current === "dark" ? "light" : "dark");
      });
    }
  }

  function initToasts() {
    document.querySelectorAll(".toast[data-autohide]").forEach(function (toast) {
      window.setTimeout(function () {
        toast.style.transition = "opacity .3s ease";
        toast.style.opacity = "0";
        window.setTimeout(function () {
          toast.remove();
        }, 320);
      }, parseInt(toast.dataset.autohide, 10) || 5000);
    });
  }

  /* ------------------------------------------------------------ charts */
  /* Every <canvas data-chart="id"> draws the JSON in the script tag of that id: one
     measure, one axis, one colour from the theme. Two measures are two charts. */
  function shortNumber(value) {
    return new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(value);
  }

  HMS.chart = function (canvas, spec) {
    if (!canvas || !spec || typeof window.Chart === "undefined") return null;
    const bars = spec.kind === "bar";
    const colours = function () {
      const line = HMS.token("primary", "#0f766e");
      return bars
        ? { backgroundColor: line, hoverBackgroundColor: HMS.token("primary-dark", line) }
        : {
            borderColor: line,
            backgroundColor: "color-mix(in srgb, " + line + " 10%, transparent)",
            pointBackgroundColor: line,
            pointBorderColor: HMS.token("surface-bg", "#fff"),
          };
    };
    const shape = bars
      ? { borderRadius: 4, borderSkipped: "start", maxBarThickness: 22, categoryPercentage: 0.8 }
      : { borderWidth: 2, tension: 0.2, fill: true, pointRadius: 0, pointHoverRadius: 5, pointBorderWidth: 2, spanGaps: false };
    const figures = { beginAtZero: true, border: { display: false }, ticks: { maxTicksLimit: 6, callback: shortNumber } };
    const names = {
      grid: { display: false },
      ticks: bars
        ? { callback: function (value) { const s = String(this.getLabelForValue(value)); return s.length > 24 ? s.slice(0, 23) + "…" : s; } }
        : { maxRotation: 0, autoSkip: true, maxTicksLimit: 8 },
    };
    const chart = new window.Chart(canvas, {
      type: bars ? "bar" : "line",
      data: { labels: spec.labels, datasets: [Object.assign({ label: spec.label, data: spec.values }, shape, colours())] },
      options: {
        indexAxis: bars ? "y" : "x",
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: bars ? "nearest" : "index", axis: bars ? "y" : "x", intersect: false },
        plugins: { legend: { display: false }, tooltip: { displayColors: false } },
        scales: bars ? { x: figures, y: names } : { x: names, y: figures },
      },
    });
    document.addEventListener("hms:theme-changed", function () {
      Object.assign(chart.data.datasets[0], colours());
      chart.update("none");
    });
    return chart;
  };

  function initCharts() {
    document.querySelectorAll("canvas[data-chart]").forEach(function (canvas) {
      const source = document.getElementById(canvas.dataset.chart);
      if (source) HMS.chart(canvas, JSON.parse(source.textContent));
    });
  }

  /** The two date boxes of a report matter only when the dates are the person's own. */
  HMS.reportDates = function (selector, boxes) {
    const preset = document.querySelector(selector);
    if (!preset) return;
    const show = function () {
      document.querySelectorAll(boxes).forEach(function (box) { box.hidden = preset.value !== "custom"; });
    };
    preset.addEventListener("change", show);
    show();
  };

  /* In the Android app a page's Print goes to the phone's printing (HmsNative comes from the
     app's MainActivity, written by clients/tools/native_setup.py). */
  if (window.HmsNative && typeof window.HmsNative.print === "function") {
    window.print = function () { window.HmsNative.print(); };
  }

  /* ------------------------------------------------------------ installable */
  /* The service worker keeps the stylesheet, scripts and a "no connection" page, never a
     page of anybody's data (templates/core/sw.js). */
  // ---------------------------------------------------------------- age from date of birth
  // Any form with date_of_birth, age_years and age_months (the patient form): picking the date
  // fills in the age, so reception sees it at once. The server takes the date when both are sent.
  function ageFromBirth(event) {
    const input = event.target;
    if (!input || input.name !== "date_of_birth" || !input.form) return;
    const years = input.form.elements.age_years;
    const months = input.form.elements.age_months;
    if (!years || !months) return;
    const parts = (input.value || "").split("-").map(Number);
    if (parts.length !== 3 || parts.some(isNaN)) return;
    const born = new Date(parts[0], parts[1] - 1, parts[2]);
    const today = new Date();
    let total = (today.getFullYear() - born.getFullYear()) * 12 + today.getMonth() - born.getMonth();
    if (today.getDate() < born.getDate()) total -= 1;
    if (total < 0) {
      years.value = "";
      months.value = "";
      return;
    }
    years.value = Math.floor(total / 12);
    months.value = total % 12;
  }

  /* "Install the app" on the Get the app page: the browser offers it only when it can, and
     only once the page has asked for it, so the button stays hidden until then. */
  let installOffer = null;
  function showInstall() {
    const installed = window.matchMedia && window.matchMedia("(display-mode: standalone)").matches;
    document.querySelectorAll("[data-installed]").forEach(function (el) { el.hidden = !installed; });
    document.querySelectorAll("[data-install-app]").forEach(function (button) {
      button.hidden = installed || !installOffer;
    });
  }
  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();
    installOffer = event;
    showInstall();
  });
  window.addEventListener("appinstalled", function () {
    installOffer = null;
    showInstall();
  });
  function initInstall() {
    showInstall();
    document.addEventListener("click", function (event) {
      const button = event.target.closest("[data-install-app]");
      if (!button || !installOffer) return;
      installOffer.prompt();
      installOffer.userChoice.finally(function () {
        installOffer = null;
        showInstall();
      });
    });
  }

  function initServiceWorker() {
    const url = document.body.dataset.swUrl;
    if (!url || !("serviceWorker" in navigator)) return;
    navigator.serviceWorker.register(url, { scope: "/" }).catch(function () {
      /* a browser that refuses still has the whole site */
    });
  }

  /* ------------------------------------------------------------ boot */
  document.addEventListener("DOMContentLoaded", function () {
    const choice = document.body.dataset.themeMode || "light";
    HMS.applyMode(localStorage.getItem(modeKey()) || choice);
    if (window.matchMedia) {
      window
        .matchMedia("(prefers-color-scheme: dark)")
        .addEventListener("change", function () {
          if ((document.documentElement.dataset.themeChoice || "system") === "system") {
            HMS.applyMode("system");
          }
        });
    }
    initShell();
    initInstall();
    initBranchSwitch();
    initPalette();
    initToasts();
    HMS.initSelect2(document);
    HMS.initDatePickers(document);
    HMS.applyChartTheme();
    initCharts();
    initServiceWorker();
    document.addEventListener("change", ageFromBirth);
    document.addEventListener("input", ageFromBirth);
    // The menu is longer than the window. Show the part that says where you are,
    // moving the menu only: scrollIntoView would move the page as well.
    // The menu is longer than the window. Show the part that says where you are,
    // moving the menu only: scrollIntoView would move the page as well.
    const here = document.querySelector(".sidebar-nav .is-active");
    const nav = here && here.closest(".sidebar-nav");
    if (nav) {
      const below = here.getBoundingClientRect().bottom - nav.getBoundingClientRect().bottom;
      if (below > 0) nav.scrollTop += below + nav.clientHeight / 2;
    }
  });
})();
