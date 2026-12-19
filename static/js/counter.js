/* The pharmacy counter.

   A price belongs to a batch, and the first to expire is sold first. So a line's
   amount is worked out by walking the batches the server sent, exactly as the server
   will. The total shown here is posted back, and the server refuses the sale if it
   comes to something else. All sums are in whole paisa. */
(function () {
  "use strict";
  var form = document.getElementById("counter-form");
  if (!form) return;
  var $ = window.jQuery;
  var text = form.dataset;
  var search = document.getElementById("till-search");
  var results = document.getElementById("till-results");
  var body = document.getElementById("till-cart");
  var cart = JSON.parse(document.getElementById("till-data").textContent);

  function paisa(value) {
    return Math.round(parseFloat(value || 0) * 100) || 0;
  }
  function shown(value) {
    return (value / 100).toFixed(2);
  }
  function cell(content, className) {
    var td = document.createElement("td");
    if (className) td.className = className;
    if (content instanceof Node) td.appendChild(content);
    else td.textContent = content;
    return td;
  }
  function hidden(name, value) {
    var input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    return input;
  }

  /* Two lines of one medicine share its batches, so what the first took is gone. */
  function price(line, used) {
    var skip = used[line.id] || 0;
    var wanted = line.quantity;
    var amount = 0;
    line.batches.forEach(function (batch) {
      var free = Math.max(batch[1] - skip, 0);
      skip = Math.max(skip - batch[1], 0);
      var part = Math.min(free, wanted);
      amount += part * paisa(batch[0]);
      wanted -= part;
    });
    used[line.id] = (used[line.id] || 0) + line.quantity;
    return { amount: amount, short: wanted > 0 };
  }

  function draw() {
    body.textContent = "";
    cart.forEach(function (line, index) {
      var row = document.createElement("tr");
      var name = document.createElement("div");
      name.textContent = line.name;
      var note = document.createElement("small");
      note.className = "text-muted";
      note.textContent = line.generic + (line.controlled ? " / " + text.controlled : "");
      var holder = document.createElement("div");
      holder.append(name, note, hidden("medicine", line.id), hidden("item", line.item || ""));
      row.appendChild(cell(holder));
      row.appendChild(cell(line.batches.length ? line.batches[0][0] : "--", "num"));
      var units = document.createElement("input");
      units.type = "number";
      units.min = 1;
      units.name = "quantity";
      units.value = line.quantity;
      units.className = "form-control cell-number";
      units.setAttribute("aria-label", line.name);
      units.addEventListener("input", function () {
        line.quantity = Math.max(parseInt(units.value, 10) || 0, 0);
        sums();
      });
      row.appendChild(cell(units, "num"));
      row.appendChild(cell("", "num"));
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "btn btn-ghost btn-xs";
      remove.textContent = "\u00d7";
      remove.setAttribute("aria-label", text.remove + " " + line.name);
      remove.addEventListener("click", function () {
        cart.splice(index, 1);
        draw();
      });
      row.appendChild(cell(remove));
      body.appendChild(row);
    });
    document.getElementById("till-empty").hidden = cart.length > 0;
    sums();
  }

  function sums() {
    var used = {};
    var total = 0;
    cart.forEach(function (line, index) {
      var sum = price(line, used);
      total += sum.amount;
      var target = body.rows[index].cells[3];
      target.textContent = sum.short ? text.short + " " + line.available : shown(sum.amount);
      target.classList.toggle("field-error", sum.short);
    });
    var onBill = form.elements.on_bill.checked;
    document.getElementById("till-paying").hidden = onBill;
    if (!onBill) total -= paisa(form.elements.discount.value);
    document.getElementById("till-total").textContent = shown(total);
    form.elements.expected_total.value = shown(total);
    var given = paisa(form.elements.tendered.value);
    document.getElementById("till-change").textContent =
      !onBill && given >= total && given ? text.change + " " + shown(given - total) : "";
  }

  /* A scanned box adds to the line it is already on, the prescribed one included: the
     pharmacist is picking that line, not selling a second lot. */
  function add(medicine, units, item) {
    var same = cart.find(function (line) {
      return line.id === medicine.id && (!item || String(line.item || "") === String(item));
    });
    if (same) {
      same.quantity += units;
      same.batches = medicine.batches;
      same.available = medicine.available;
    } else {
      cart.push(Object.assign({ quantity: units, item: item || "" }, medicine));
    }
    draw();
  }

  function ask(query) {
    var url = text.lookup + "?store=" + form.elements.store.value + "&" + query;
    return fetch(url, { headers: { "X-Requested-With": "XMLHttpRequest" } }).then(function (response) {
      if (!response.ok || response.redirected) throw new Error("lookup");
      return response.json();
    });
  }

  function say(message) {
    results.textContent = message;
    results.hidden = !message;
  }

  var asked = 0;
  function look(pressed) {
    var term = search.value.trim();
    var mine = ++asked;
    if (term.length < 2) return say("");
    ask("q=" + encodeURIComponent(term))
      .then(function (data) {
        if (mine !== asked) return;
        // A scanner types the code and presses Enter. Anything else waits to be chosen.
        if (data.results.length === 1 && (pressed || data.exact) && data.results[0].available) {
          add(data.results[0], 1);
          search.value = "";
          return say("");
        }
        if (!data.results.length) return say(text.nothing);
        say("");
        data.results.forEach(function (medicine) {
          var button = document.createElement("button");
          button.type = "button";
          button.className = "till-result";
          button.disabled = !medicine.available;
          var left = document.createElement("span");
          left.textContent = medicine.name + (medicine.generic ? " (" + medicine.generic + ")" : "");
          var right = document.createElement("span");
          right.className = "text-muted";
          right.textContent = medicine.available
            ? medicine.available + " @ " + medicine.batches[0][0]
            : text.none;
          button.append(left, right);
          button.addEventListener("click", function () {
            add(medicine, 1);
            search.value = "";
            say("");
            search.focus();
          });
          results.appendChild(button);
        });
        results.hidden = false;
      })
      .catch(function () {
        say(text.offline);
      });
  }

  var timer = null;
  search.addEventListener("input", function () {
    clearTimeout(timer);
    timer = setTimeout(look, 200, false);
  });
  search.addEventListener("keydown", function (event) {
    if (event.key === "Enter") {
      event.preventDefault();
      clearTimeout(timer);
      look(true);
    }
    if (event.key === "Escape") say("");
  });

  document.querySelectorAll("[data-add]").forEach(function (button) {
    button.addEventListener("click", function () {
      ask("pk=" + button.dataset.add)
        .then(function (data) {
          add(data.results[0], parseInt(button.dataset.units, 10) || 1, button.dataset.item);
        })
        .catch(function () {
          say(text.offline);
        });
    });
  });

  ["discount", "tendered", "on_bill"].forEach(function (name) {
    form.elements[name].addEventListener("input", sums);
    form.elements[name].addEventListener("change", sums);
  });
  // Two presses of the button must not be two sales.
  form.addEventListener("submit", function () {
    document.getElementById("till-save").disabled = true;
  });
  window.addEventListener("pageshow", function () {
    document.getElementById("till-save").disabled = false;
  });
  if ($) $(form.elements.patient).on("change", sums);
  draw();
})();
