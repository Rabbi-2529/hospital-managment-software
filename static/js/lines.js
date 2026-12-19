/* Adding and taking off lines on an order, a delivery, a transfer or an item list. */
(function () {
  "use strict";
  var rows = document.getElementById("line-rows");
  var template = document.getElementById("line-template");
  if (!rows || !template) return;
  var total = document.querySelector('[name="line-TOTAL_FORMS"]');
  var $ = window.jQuery;

  function box(row, name) {
    return row.querySelector('[name$="-' + name + '"]');
  }

  /* What it was bought and sold at last time, into boxes nobody has typed in. */
  function wire(row) {
    if (!$) return;
    $(row).find("select.select2").on("select2:select", function (event) {
      var extra = event.params.data.extra || {};
      Object.keys(extra).forEach(function (name) {
        var input = box(row, name);
        if (input && !input.value) input.value = extra[name];
      });
    });
  }

  rows.querySelectorAll("[data-line]").forEach(function (row) {
    var gone = box(row, "DELETE");
    if (gone && gone.checked) row.hidden = true;
    wire(row);
  });

  document.getElementById("line-add").addEventListener("click", function () {
    var holder = document.createElement("tbody");
    holder.innerHTML = template.innerHTML.replace(/__prefix__/g, total.value);
    var row = holder.querySelector("tr");
    rows.appendChild(row);
    total.value = parseInt(total.value, 10) + 1;
    HMS.initSelect2(row);
    if (HMS.initDatePickers) HMS.initDatePickers(row);
    wire(row);
  });

  rows.addEventListener("click", function (event) {
    var button = event.target.closest("[data-line-remove]");
    if (!button) return;
    var row = button.closest("[data-line]");
    box(row, "DELETE").checked = true;
    row.hidden = true;
  });
})();
