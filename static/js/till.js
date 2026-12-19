/* The full-screen till.
 *
 * Prices the basket the way apps/pharmacy/selling.py will: batch by batch, first to
 * expire first unless one is chosen, a line's discount per batch, then the discount on the
 * whole sale, the store's VAT, and rounding. All in whole paisa, rounding half to even
 * where the server's money() does and half up where its round_to() does. It sends the
 * total it showed; the server refuses the sale if its own total differs.
 *
 * A running promotion and a chosen customer's usual discount need no reason; only what is
 * given beyond them does. What is left on the customer's account and what their points pay
 * come off what is taken now, not off the bill.
 *
 * Without internet it searches the copy till_offline.js keeps, and keeps the sale to send
 * later. Every basket has its own id (`ref`) from the start, so a sale sent twice is one sale.
 */
(function () {
  "use strict";

  const settings = JSON.parse(document.getElementById("pos-settings").textContent);
  const O = window.TillOffline;
  const words = window.TILL_WORDS || {};
  const say = (text) => words[text] || text;
  const csrf = document.querySelector("input[name=csrfmiddlewaretoken]").value;
  const $ = (id) => document.getElementById(id);

  // ------------------------------------------------------------------ money
  // Paisa from "12.50". Prices come with two places; what a person types is rounded.
  function paisa(text) {
    const n = Number(String(text || "0").trim());
    return Number.isFinite(n) ? Math.round(n * 100) : 0;
  }
  function shown(p) {
    const sign = p < 0 ? "-" : "";
    p = Math.abs(p);
    return sign + Math.floor(p / 100) + "." + String(p % 100).padStart(2, "0");
  }
  // Decimal's default: halves go to the even neighbour.
  function halfEven(x) {
    const floor = Math.floor(x);
    const diff = x - floor;
    if (Math.abs(diff - 0.5) < 1e-9) return floor % 2 === 0 ? floor : floor + 1;
    return Math.round(x);
  }
  function halfUp(x) {
    return Math.floor(x + 0.5 + 1e-9);
  }
  const vatRate = Number(settings.vat || 0);
  const roundStep = paisa(settings.roundTo);

  // ------------------------------------------------------------------ state
  let lines = []; // {item, sold_as, count, batch, percent}
  let payments = [];
  let customer = null; // a row from settings.urls.customers
  let quotation = null; // the id of a scanned quotation being rung up
  let lastSale = null;
  let saleRef = null; // this basket's own id: pressing Pay twice is still one sale
  let offline = !navigator.onLine;
  let lastKept = null; // the sale kept on this computer, for its slip
  const pointValue = paisa(settings.pointValue);
  const cashMode = settings.modes.find((m) => m.kind === "cash");

  function pieces(line) {
    const pack = line.item.packs.find((p) => p.unit === line.sold_as);
    return (pack ? pack.pieces : 1) * line.count;
  }

  // [{price paisa, units}] in the order the server will take them.
  function picked(line) {
    let wanted = pieces(line);
    const batches = line.batch ? line.item.batches.filter((b) => String(b.id) === String(line.batch)) : line.item.batches;
    const out = [];
    for (const b of batches) {
      if (!wanted) break;
      const units = Math.min(b.units, wanted);
      out.push({ price: paisa(b.price), units: units });
      wanted -= units;
    }
    return { parts: out, short: wanted };
  }

  function lineSums(line) {
    const { parts, short } = picked(line);
    const promo = line.percent && line.item.promo ? Number(line.item.promo.percent) : 0;
    let full = 0;
    let net = 0;
    let free = 0;
    for (const part of parts) {
      const whole = part.price * part.units;
      const off = halfEven((whole * line.percent) / 100);
      full += whole;
      net += whole - off;
      if (promo) free += halfEven((whole * Math.min(line.percent, promo)) / 100);
    }
    return { full, net, short, free };
  }

  function sums() {
    let gross = 0;
    let subtotal = 0;
    let short = false;
    let controlled = false;
    let free = 0;
    for (const line of lines) {
      const s = lineSums(line);
      gross += s.full;
      subtotal += s.net;
      free += s.free;
      short = short || s.short > 0;
      controlled = controlled || line.item.controlled;
    }
    const entered = $("pos-discount").value.trim();
    let discount = 0;
    if (entered) {
      discount = $("pos-discount-as").value === "percent" ? halfEven((subtotal * Number(entered || 0)) / 100) : paisa(entered);
    }
    discount = Math.max(0, Math.min(discount, subtotal));
    const vat = halfEven(((subtotal - discount) * vatRate) / 100);
    const before = subtotal - discount + vat;
    const total = roundStep ? halfUp(before / roundStep) * roundStep : before;
    if (customer) free += halfEven((subtotal * Number(customer.discount || 0)) / 100);
    const lineDiscount = gross - subtotal;
    const beyond = Math.max(lineDiscount + discount - free, 0);
    // Points first, then what is left on account: the same order the server checks them in.
    let points = 0;
    let pointsPaid = 0;
    let due = 0;
    if (customer) {
      points = Math.max(0, Math.min(parseInt($("pos-points").value || "0", 10) || 0, customer.points));
      pointsPaid = points * pointValue;
      due = Math.max(0, paisa($("pos-due").value));
    }
    const payable = Math.max(total - pointsPaid - due, 0);
    return { gross, subtotal, discount, vat, rounding: total - before, total, short, controlled, lineDiscount, beyond, points, pointsPaid, due, payable };
  }

  // ------------------------------------------------------------------ drawing
  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (key === "text") node.textContent = value;
      else if (key === "class") node.className = value;
      else node.setAttribute(key, value);
    }
    (children || []).forEach((child) => node.appendChild(child));
    return node;
  }

  function drawResults(rows, best) {
    const box = $("pos-results");
    box.replaceChildren();
    $("pos-results-title").textContent = best ? say("Sold most lately") : say("Found");
    if (!rows.length && !best) box.appendChild(el("p", { class: "pos-none", text: say("Nothing found.") }));
    rows.forEach((row) => {
      const card = el("button", { type: "button", class: "pos-item" + (row.available ? "" : " is-out") }, [
        el("strong", { text: row.name }),
        el("span", { class: "pos-item-sub", text: [row.form, row.generic].filter(Boolean).join(" · ") }),
        el("span", {
          class: "pos-item-stock",
          text: row.available ? say("In stock") + ": " + row.available + (row.batches[0] ? " · " + row.batches[0].price : "") : say("None left"),
        }),
      ]);
      if (row.promo) card.appendChild(el("span", { class: "pos-promo", title: row.promo.name, text: "-" + Number(row.promo.percent) + "%" }));
      card.disabled = !row.available;
      card.addEventListener("click", () => add(row));
      box.appendChild(card);
    });
  }

  function drawLines() {
    const body = $("pos-lines");
    body.replaceChildren();
    lines.forEach((line, index) => {
      const s = lineSums(line);
      const batch = el("select", { class: "form-select form-select-sm", "aria-label": say("Batch") }, [
        el("option", { value: "", text: say("First to expire") }),
        ...line.item.batches.map((b) => el("option", { value: b.id, text: b.no + " · " + b.expires + " · " + b.price })),
      ]);
      batch.value = line.batch || "";
      batch.addEventListener("change", () => { line.batch = batch.value; redraw(); });

      const unit = el("select", { class: "form-select form-select-sm", "aria-label": say("Sold as") },
        line.item.packs.map((p) => el("option", { value: p.unit, text: p.pieces > 1 ? p.label + " (" + p.pieces + ")" : p.label })));
      unit.value = line.sold_as;
      unit.addEventListener("change", () => { line.sold_as = unit.value; redraw(); });

      const count = el("input", { class: "form-control form-control-sm pos-count", type: "number", min: "1", value: line.count, "aria-label": say("How many") });
      count.addEventListener("input", () => { line.count = Math.max(1, parseInt(count.value || "1", 10)); redraw(false); });

      const percent = el("input", { class: "form-control form-control-sm pos-count", type: "number", min: "0", max: "100", step: "0.5", value: line.percent || "", "aria-label": say("Less %") });
      percent.addEventListener("input", () => { line.percent = Math.min(100, Math.max(0, Number(percent.value || 0))); redraw(false); });

      const remove = el("button", { type: "button", class: "btn btn-ghost btn-xs", title: say("Remove"), "aria-label": say("Remove") }, [el("i", { class: "bi bi-x-lg" })]);
      remove.addEventListener("click", () => { lines.splice(index, 1); redraw(); });

      const name = el("td", {}, [el("strong", { text: line.item.name }), el("small", { class: "pos-item-sub", text: line.item.generic || "" })]);
      if (line.item.promo) name.appendChild(el("small", { class: "pos-promo", title: say("Promotion"), text: line.item.promo.name + " -" + Number(line.item.promo.percent) + "%" }));
      if (s.short) name.appendChild(el("small", { class: "pos-short", text: say("Only %s left.").replace("%s", line.item.available) }));
      const priceCell = el("td", { class: "num", text: s.full ? shown(Math.round(s.full / pieces(line))) : "" });
      body.appendChild(el("tr", { class: s.short ? "is-short" : "" }, [
        name, el("td", {}, [batch]), el("td", {}, [unit]), el("td", { class: "num" }, [count]), priceCell,
        el("td", { class: "num" }, [percent]), el("td", { class: "num pos-amount", text: shown(s.net) }), el("td", {}, [remove]),
      ]));
    });
    $("pos-empty").hidden = lines.length > 0;
  }

  function drawPayments(total) {
    const box = $("pos-payments");
    box.replaceChildren();
    payments.forEach((part, index) => {
      const mode = el("select", { class: "form-select form-select-sm", "aria-label": say("Paid by") },
        settings.modes.map((m) => el("option", { value: m.id, text: m.name })));
      mode.value = part.mode;
      mode.addEventListener("change", () => { part.mode = mode.value; drawPayments(sums().total); update(); });
      const amount = el("input", { class: "form-control form-control-sm", inputmode: "decimal", value: part.amount, "aria-label": say("Amount") });
      amount.addEventListener("input", () => { part.amount = amount.value; part.touched = true; update(); });
      const row = el("div", { class: "pos-payment" }, [mode, amount]);
      const kind = settings.modes.find((m) => String(m.id) === String(part.mode));
      if (kind && kind.reference) {
        const ref = el("input", { class: "form-control form-control-sm", value: part.reference || "", placeholder: say("Transaction no."), "aria-label": say("Transaction no.") });
        ref.addEventListener("input", () => { part.reference = ref.value; });
        row.appendChild(ref);
      }
      if (index > 0) {
        const drop = el("button", { type: "button", class: "btn btn-ghost btn-xs", "aria-label": say("Remove") }, [el("i", { class: "bi bi-x-lg" })]);
        drop.addEventListener("click", () => { payments.splice(index, 1); drawPayments(sums().total); update(); });
        row.appendChild(drop);
      }
      box.appendChild(row);
    });
  }

  function update() {
    const s = sums();
    $("pos-subtotal").textContent = shown(s.subtotal);
    $("pos-vat").textContent = shown(s.vat);
    $("pos-rounding").textContent = shown(s.rounding);
    $("pos-bill").textContent = shown(s.total);
    $("pos-total").textContent = shown(s.payable);
    const show = (cls, yes) => document.querySelectorAll(cls).forEach((n) => (n.hidden = !yes));
    show(".pos-vat-row", vatRate);
    show(".pos-round-row", roundStep);
    show(".pos-reason-row", s.beyond > 0);
    show(".pos-bill-row", s.due || s.pointsPaid);
    show(".pos-due-row", customer && paisa(customer.limit) > 0);
    show(".pos-points-row", customer && customer.points > 0 && pointValue > 0);
    $("pos-rx").hidden = !s.controlled;
    // The first way of paying follows what is to pay until somebody types in it.
    if (payments.length === 1 && !payments[0].touched) {
      payments[0].amount = s.payable ? shown(s.payable) : "";
      const input = $("pos-payments").querySelector("input");
      if (input) input.value = payments[0].amount;
    }
    const other = payments.filter((p) => !isCash(p)).reduce((n, p) => n + paisa(p.amount), 0);
    const cash = payments.filter(isCash).reduce((n, p) => n + paisa(p.amount), 0);
    const left = s.payable - other - cash;
    $("pos-change-label").textContent = left > 0 ? say("Still to pay") : say("Change");
    $("pos-change").textContent = shown(Math.abs(left));
    $("pos-pay").disabled = !settings.open || !lines.length || s.short;
    return s;
  }

  function redraw(full = true) {
    if (full) drawLines();
    else {
      // Typing in a line: redraw its sums but keep the cursor where it is.
      const rows = $("pos-lines").children;
      lines.forEach((line, index) => {
        const s = lineSums(line);
        const cells = rows[index] && rows[index].children;
        if (!cells) return;
        cells[4].textContent = s.full ? shown(Math.round(s.full / pieces(line))) : "";
        cells[6].textContent = shown(s.net);
        rows[index].classList.toggle("is-short", s.short > 0);
      });
    }
    update();
  }

  const isCash = (part) => cashMode && String(part.mode) === String(cashMode.id);

  // ------------------------------------------------------------------ actions
  function add(row, sold_as, count, batch, percent) {
    const same = lines.find((line) => line.item.id === row.id && line.sold_as === (sold_as || "piece") && !line.batch && !batch);
    // A running promotion is the line's discount unless one was kept with it.
    if (percent === undefined || percent === null) percent = row.promo ? Number(row.promo.percent) : 0;
    if (same) same.count += count || 1;
    else lines.push({ item: row, sold_as: sold_as || "piece", count: count || 1, batch: batch || "", percent: Number(percent || 0) });
    redraw();
    $("pos-q").select();
  }

  let searching = null;
  function found(data, thenAdd) {
    if (data.quotation) {
      loadQuotation(data.quotation);
      return;
    }
    drawResults(data.results, data.best);
    if (thenAdd && data.results.length === 1 && data.results[0].available) {
      add(data.results[0]);
      $("pos-q").value = "";
    }
  }
  function searchCopy(term, thenAdd) {
    return O.copy(settings).then((kept) => found(O.search(kept, term), thenAdd));
  }
  function search(term, thenAdd) {
    if (searching) searching.abort();
    if (offline) return searchCopy(term, thenAdd);
    searching = new AbortController();
    return fetch(settings.urls.search + "?store=" + settings.store + "&q=" + encodeURIComponent(term), {
      signal: searching.signal,
      headers: { "X-Requested-With": "XMLHttpRequest" },
    })
      .then((r) => r.json())
      .then((data) => {
        online(true);
        found(data, thenAdd);
      })
      .catch((error) => {
        if (error.name === "AbortError") return;
        if (error instanceof SyntaxError) {
          message(say("You are signed out. Sign in again."));
          return;
        }
        online(false);
        searchCopy(term, thenAdd);
      });
  }

  // ------------------------------------------------------------------ without internet
  function online(yes) {
    const was = offline;
    offline = !yes;
    $("pos-offline").hidden = !offline;
    if (was && yes) {
      O.refresh(settings).catch(() => {});
      sendWaiting();
    }
  }

  function countWaiting() {
    return O.waiting(settings.tenant, settings.user).then((rows) => {
      $("pos-waiting").hidden = !rows.length;
      $("pos-waiting-count").textContent = rows.length;
      $("pos-waiting").classList.toggle("is-stuck", rows.some((row) => row.error));
      return rows;
    });
  }

  function sendWaiting() {
    if (offline) return Promise.resolve();
    return O.send(settings).then((said) => {
      if (said.offline) online(false);
      if (said.signedOut) message(say("Sign in again to send the sales made without internet."));
      else if (said.refused === 1) message(say("A sale made without internet could not be sent. See why."));
      else if (said.refused) message(say("%s sales made without internet could not be sent. See why.").replace("%s", said.refused));
      else if (said.sent === 1) message(say("The sale made without internet was sent."), true);
      else if (said.sent) message(say("%s sales made without internet were sent.").replace("%s", said.sent), true);
      return countWaiting().then(() => { if ($("pos-queue-dialog").open) drawQueue(); });
    });
  }

  function keepHere(sale, s) {
    if (customer || quotation || s.due || s.points) {
      message(say("No internet. A customer's account, points and quotations need it: sell without them, or wait."));
      update();
      return;
    }
    const when = new Date();
    const paid = payments.reduce((n, p) => n + Math.max(paisa(p.amount), 0), 0);
    const row = {
      ref: sale.ref,
      tenant: settings.tenant,
      user: settings.user,
      store: settings.store,
      sold_at: when.toISOString(),
      number: O.slipNumber(when),
      total: shown(s.total),
      change: shown(Math.max(paid - s.payable, 0)),
      sale: Object.assign({}, sale, { customer: null, due: "0", points: 0, quotation: null }),
      slip: {
        lines: lines.map((line) => ({
          name: line.item.name,
          count: line.count,
          as: (line.item.packs.find((p) => p.unit === line.sold_as) || { label: "" }).label,
          amount: shown(lineSums(line).net),
        })),
        subtotal: shown(s.subtotal),
        discount: shown(s.discount),
        vat: shown(s.vat),
        rounding: shown(s.rounding),
        paid: shown(paid),
        customer: sale.customer_name,
      },
    };
    O.keep(row)
      .then(() => O.takeFromCopy(settings, lines.map((line) => ({ medicine: line.item.id, pieces: pieces(line), batch: line.batch }))))
      .then(() => {
        lastKept = row;
        done({ number: row.number, change: row.change }, row);
        countWaiting();
      })
      .catch(() => { message(say("This computer could not keep the sale. Try again.")); update(); });
  }

  function printSlip(row) {
    const slip = $("pos-slip");
    slip.replaceChildren(
      el("h3", { text: settings.storeName }),
      el("p", { text: row.number + " · " + new Date(row.sold_at).toLocaleString() }),
      row.slip.customer ? el("p", { text: row.slip.customer }) : el("span"),
      el("table", {}, row.slip.lines.map((line) =>
        el("tr", {}, [el("td", { text: line.name + " × " + line.count + " " + line.as }), el("td", { class: "num", text: line.amount })])
      )),
      el("dl", {}, [
        el("dt", { text: say("Subtotal") }), el("dd", { text: row.slip.subtotal }),
        el("dt", { text: say("Discount") }), el("dd", { text: row.slip.discount }),
        el("dt", { text: say("VAT") }), el("dd", { text: row.slip.vat }),
        el("dt", { text: say("Total") }), el("dd", { text: row.total }),
        el("dt", { text: say("Paid") }), el("dd", { text: row.slip.paid }),
        el("dt", { text: say("Change") }), el("dd", { text: row.change }),
      ]),
      el("p", { class: "pos-slip-note", text: say("Sold without internet. The bill number follows when it is sent.") }),
      el("p", { text: settings.who })
    );
    document.body.classList.add("is-printing-slip");
    window.print();
  }
  window.addEventListener("afterprint", () => document.body.classList.remove("is-printing-slip"));

  function drawQueue() {
    return countWaiting().then((rows) => {
      const list = $("pos-queue");
      if (!rows.length) {
        list.replaceChildren(el("li", { class: "pos-queue-empty", text: say("Nothing is waiting.") }));
        return;
      }
      list.replaceChildren(...rows.map((row) => {
        const bits = [
          el("strong", { text: row.number }),
          el("span", { text: new Date(row.sold_at).toLocaleString() }),
          el("span", { class: "num", text: row.total }),
        ];
        if (row.error) {
          bits.push(el("p", { class: "pos-queue-error", text: row.error }));
          const back = el("button", { type: "button", class: "btn btn-secondary btn-sm", text: say("Put back in the basket") });
          back.addEventListener("click", () => putBack(row));
          const remove = el("button", { type: "button", class: "btn btn-ghost btn-sm", text: say("Remove") });
          remove.addEventListener("click", () => {
            if (window.confirm(say("Remove this sale? It will not be sent."))) O.drop(row.ref).then(drawQueue);
          });
          bits.push(el("div", { class: "pos-queue-actions" }, [back, remove]));
        }
        return el("li", { class: "pos-queue-row" + (row.error ? " is-stuck" : "") }, bits);
      }));
    });
  }

  // A refused sale, back on the till to be sold again as things are now.
  function putBack(row) {
    O.copy(settings).then((kept) => {
      const byId = new Map(((kept && kept.medicines) || []).map((m) => [m.id, m]));
      const missing = [];
      lines = [];
      for (const line of row.sale.lines) {
        const item = byId.get(line.medicine);
        if (!item) { missing.push(line.medicine); continue; }
        lines.push({ item: item, sold_as: line.sold_as, count: line.count, batch: "", percent: Number(line.discount_percent || 0) });
      }
      return O.drop(row.ref).then(() => {
        $("pos-queue-dialog").close();
        $("pos-customer").value = row.sale.customer_name || "";
        $("pos-phone").value = row.sale.customer_phone || "";
        saleRef = O.newRef();
        redraw();
        countWaiting();
        if (missing.length) message(say("Some of it is no longer on the shelves."));
      });
    });
  }

  // Something wrong, or (`ok`) news that something worked.
  function message(text, ok) {
    $("pos-message").textContent = text || "";
    $("pos-message").classList.toggle("is-ok", Boolean(ok));
  }

  function post(url, body, json = true) {
    return fetch(url + "?store=" + settings.store, {
      method: "POST",
      headers: json
        ? { "Content-Type": "application/json", "X-CSRFToken": csrf, "X-Requested-With": "XMLHttpRequest" }
        : { "X-CSRFToken": csrf, "X-Requested-With": "XMLHttpRequest" },
      body: json ? JSON.stringify(body) : body,
    }).then((r) => r.json().then((data) => ({ ok: r.ok, data })));
  }

  // ------------------------------------------------------------------ customers
  function facts(row) {
    const owes = paisa(row.owes);
    const parts = [owes < 0 ? say("In credit") + " " + shown(-owes) : say("Owes") + " " + shown(owes)];
    if (paisa(row.limit) > 0) parts.push(say("May still owe") + " " + row.room);
    if (Number(row.discount)) parts.push(say("Usual discount") + " " + Number(row.discount) + "%");
    if (row.points) parts.push(say("Points") + " " + row.points + (pointValue ? " (" + shown(row.points * pointValue) + ")" : ""));
    return parts.join(" · ");
  }

  function choose(row) {
    customer = row;
    $("pos-customer-list").hidden = true;
    $("pos-customer").value = row ? row.name : "";
    $("pos-account").hidden = !row;
    $("pos-due").value = "";
    $("pos-points").value = "";
    if (row) {
      if (row.phone) $("pos-phone").value = row.phone;
      $("pos-account-name").textContent = row.name + (row.patient ? " · " + row.patient : "");
      $("pos-account-facts").textContent = facts(row);
      // Their usual discount goes on the whole sale, where nobody has typed one.
      if (Number(row.discount) && !$("pos-discount").value) {
        $("pos-discount-as").value = "percent";
        $("pos-discount").value = Number(row.discount);
      }
    }
    update();
  }

  let finding = null;
  function findCustomer(term) {
    const list = $("pos-customer-list");
    if (finding) finding.abort();
    if (term.trim().length < 2) { list.hidden = true; return; }
    finding = new AbortController();
    fetch(settings.urls.customers + "?store=" + settings.store + "&q=" + encodeURIComponent(term), {
      signal: finding.signal,
      headers: { "X-Requested-With": "XMLHttpRequest" },
    })
      .then((r) => r.json())
      .then((data) => {
        list.replaceChildren();
        if (!data.results.length) list.appendChild(el("li", { class: "pos-none", text: say("No customer by that name or phone.") }));
        data.results.forEach((row) => {
          const button = el("button", { type: "button" }, [
            el("strong", { text: row.name }),
            el("span", { class: "pos-item-sub", text: [row.phone, facts(row)].filter(Boolean).join(" · ") }),
          ]);
          button.addEventListener("click", () => choose(row));
          list.appendChild(el("li", {}, [button]));
        });
        list.hidden = false;
      })
      .catch(() => {});
  }

  // ------------------------------------------------------------------ quotations
  function loadQuotation(q) {
    $("pos-q").value = "";
    if (q.problem) { message(q.problem); return; }
    lines = [];
    q.lines.forEach((row) => add(row.item, row.sold_as, Number(row.count), row.batch, row.discount_percent));
    if (q.customer) choose(q.customer);
    else {
      $("pos-customer").value = q.name || "";
      $("pos-phone").value = q.phone || "";
    }
    quotation = q.id;
    message(say("Quotation %s is loaded.").replace("%s", q.number), true);
  }

  function quote() {
    if (!lines.length || !$("pos-quote")) return;
    const s = update();
    if (s.short) return;
    post(settings.urls.quote, {
      lines: basket(),
      customer: customer ? customer.id : null,
      customer_name: $("pos-customer").value,
      customer_phone: $("pos-phone").value,
    }).then(({ ok, data }) => {
      if (!ok) { message(data.error || say("Something went wrong. Try again.")); return; }
      message(say("Quotation %s is made.").replace("%s", data.number), true);
      window.open(data.print, "_blank");
    });
  }

  function basket() {
    return lines.map((line) => ({
      medicine: line.item.id,
      count: line.count,
      sold_as: line.sold_as,
      batch: line.batch || null,
      discount_percent: String(line.percent || 0),
    }));
  }

  function pay() {
    const s = update();
    if (!lines.length || $("pos-pay").disabled) return;
    const reason = $("pos-reason").value;
    if (s.beyond && !reason) {
      message(say("Say why there is a discount."));
      $("pos-reason").focus();
      return;
    }
    $("pos-pay").disabled = true;
    const sale = {
      ref: saleRef,
      lines: basket(),
      discount: shown(s.discount),
      discount_reason: reason,
      payments: payments
        .filter((p) => paisa(p.amount) > 0)
        .map((p) => ({ mode: p.mode, amount: p.amount, reference: p.reference || "" })),
      expected_total: shown(s.total),
      customer: customer ? customer.id : null,
      due: shown(s.due),
      points: s.points,
      quotation: quotation,
      customer_name: $("pos-customer").value,
      customer_phone: $("pos-phone").value,
      prescribed_by: $("pos-prescriber").value,
      rx_seen: $("pos-rx-seen").checked,
    };
    if (offline) {
      keepHere(sale, s);
      return;
    }
    post(settings.urls.sell, sale)
      .then(({ ok, data }) => {
        online(true);
        if (!ok) {
          message(data.error || say("Something went wrong. Try again."));
          update();
          return;
        }
        done(data, null);
      })
      .catch((error) => {
        if (error instanceof TypeError) {
          // The server could not be reached. If it took the sale and the answer was lost,
          // sending it again later finds that sale by its ref.
          online(false);
          keepHere(sale, s);
          return;
        }
        message(say(error instanceof SyntaxError ? "You are signed out. Sign in again." : "Something went wrong. Try again."));
        update();
      });
  }

  // The sale went through; `kept` is set when it was kept on this computer instead.
  function done(data, kept) {
    message("");
    $("pos-done-number").textContent = data.number;
    $("pos-done-change").textContent = data.change || "0.00";
    lastSale = kept ? null : data.sale;
    const extra = [];
    if (kept) extra.push(say("Kept on this computer. It is sent when the internet is back."));
    if (data.earned) extra.push(say("Points earned: %s").replace("%s", data.earned));
    if (paisa(data.due)) extra.push(say("Left on account: %s").replace("%s", data.due));
    $("pos-done-extra").textContent = extra.join(" · ");
    $("pos-done-extra").hidden = !extra.length;
    $("pos-done-print").hidden = Boolean(kept);
    $("pos-done-slip").hidden = !kept;
    $("pos-done-text").hidden = Boolean(kept) || !settings.canText;
    $("pos-text-phone").value = data.phone || "";
    $("pos-text-said").textContent = "";
    $("pos-text").disabled = false;
    if (!kept) {
      document.querySelectorAll("#pos-done [data-size]").forEach((a) => {
        a.href = settings.urls.receipt.replace("/0/", "/" + data.sale + "/") + "?size=" + a.dataset.size;
      });
    }
    $("pos-done").showModal();
    $("pos-next").focus();
  }

  function reset() {
    lines = [];
    saleRef = O.newRef();
    payments = cashMode ? [{ mode: cashMode.id, amount: "" }] : settings.modes[0] ? [{ mode: settings.modes[0].id, amount: "" }] : [];
    ["pos-discount", "pos-customer", "pos-phone", "pos-prescriber", "pos-due", "pos-points"].forEach((id) => ($(id).value = ""));
    customer = null;
    quotation = null;
    $("pos-account").hidden = true;
    $("pos-customer-list").hidden = true;
    $("pos-reason").value = "";
    $("pos-rx-seen").checked = false;
    message("");
    drawPayments(0);
    redraw();
    search("");
    $("pos-q").value = "";
    $("pos-q").focus();
  }

  function hold() {
    if (!lines.length) return;
    const label = window.prompt(say("Who is it for? (optional)"), $("pos-customer").value);
    if (label === null) return;
    post(settings.urls.hold, { label: label, lines: basket() }).then(({ ok, data }) => {
      if (!ok) { message(data.error); return; }
      reset();
      message(say("Put aside."), true);
    });
  }

  function showHeld() {
    fetch(settings.urls.held + "?store=" + settings.store, { headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then((r) => r.json())
      .then((data) => {
        const list = $("pos-held");
        list.replaceChildren();
        if (!data.held.length) list.appendChild(el("li", { text: say("Nothing put aside.") }));
        data.held.forEach((cart) => {
          const button = el("button", { type: "button", class: "btn btn-ghost" }, [
            el("strong", { text: cart.label }),
            el("span", { class: "pos-item-sub", text: " " + cart.lines + " " + say("lines") + " · " + cart.at + " · " + cart.by }),
          ]);
          button.addEventListener("click", () => recall(cart.id));
          list.appendChild(el("li", {}, [button]));
        });
        $("pos-held-dialog").showModal();
      });
  }

  function recall(id) {
    const body = new FormData();
    body.append("cart", id);
    post(settings.urls.held, body, false).then(({ ok, data }) => {
      $("pos-held-dialog").close();
      if (!ok) return;
      data.lines.forEach((row) => add(row.item, row.sold_as, Number(row.count), row.batch, row.discount_percent));
    });
  }

  // ------------------------------------------------------------------ wiring
  settings.open = !$("pos-pay").hasAttribute("disabled");
  settings.reasons.forEach((r) => $("pos-reason").appendChild(el("option", { value: r.id, text: r.name })));
  if (vatRate) $("pos-vat-rate").textContent = "(" + settings.vat + "%)";

  let timer = null;
  $("pos-q").addEventListener("input", (event) => {
    clearTimeout(timer);
    timer = setTimeout(() => search(event.target.value), 200);
  });
  // A scanner types the code and presses Enter: add it straight away.
  $("pos-q").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      clearTimeout(timer);
      search(event.target.value, true);
    }
  });
  ["pos-discount", "pos-discount-as"].forEach((id) => $(id).addEventListener("input", () => update()));
  $("pos-discount-as").addEventListener("change", () => update());
  $("pos-add-payment").addEventListener("click", () => {
    const used = new Set(payments.map((p) => String(p.mode)));
    const next = settings.modes.find((m) => !used.has(String(m.id))) || settings.modes[0];
    if (!next) return;
    payments.forEach((p) => (p.touched = true));
    payments.push({ mode: next.id, amount: "", touched: true });
    drawPayments(sums().total);
    update();
  });
  $("pos-pay").addEventListener("click", pay);
  let customerTimer = null;
  $("pos-customer").addEventListener("input", (event) => {
    // Typing over a chosen customer's name means it is somebody else.
    if (customer && event.target.value !== customer.name) {
      customer = null;
      $("pos-account").hidden = true;
      update();
    }
    clearTimeout(customerTimer);
    customerTimer = setTimeout(() => findCustomer(event.target.value), 250);
  });
  $("pos-account-drop").addEventListener("click", () => { choose(null); $("pos-customer").focus(); });
  ["pos-due", "pos-points"].forEach((id) => $(id).addEventListener("input", () => update()));
  if ($("pos-quote")) $("pos-quote").addEventListener("click", quote);
  $("pos-text").addEventListener("click", () => {
    if (!lastSale) return;
    $("pos-text").disabled = true;
    $("pos-text-said").textContent = say("Sending...");
    post(settings.urls.text, { sale: lastSale, phone: $("pos-text-phone").value })
      .then(({ ok, data }) => {
        $("pos-text-said").textContent = ok ? data.said : data.error || say("Something went wrong. Try again.");
        $("pos-text").disabled = ok;
      })
      .catch(() => { $("pos-text-said").textContent = say("Something went wrong. Try again."); $("pos-text").disabled = false; });
  });
  $("pos-done-slip").addEventListener("click", () => { if (lastKept) printSlip(lastKept); });
  $("pos-waiting").addEventListener("click", () => { drawQueue(); $("pos-queue-dialog").showModal(); });
  $("pos-send-now").addEventListener("click", () => {
    $("pos-queue-said").textContent = say("Sending...");
    const tried = offline ? O.refresh(settings).then(() => online(true)) : Promise.resolve();
    tried
      .then(() => sendWaiting())
      .then(() => { $("pos-queue-said").textContent = offline ? say("Still no internet.") : ""; })
      .catch(() => { $("pos-queue-said").textContent = say("Still no internet."); });
  });
  window.addEventListener("online", () => online(true));
  window.addEventListener("offline", () => online(false));
  // Every half minute: send what is waiting, or see whether the server is back.
  setInterval(() => {
    if (offline) O.refresh(settings).then(() => online(true)).catch(() => {});
    else sendWaiting();
  }, 30000);
  // A fresh copy of the shelves every five minutes, for when the line goes.
  setInterval(() => { if (!offline) O.refresh(settings).catch(() => {}); }, 300000);
  $("pos-hold").addEventListener("click", hold);
  $("pos-recall").addEventListener("click", showHeld);
  $("pos-clear").addEventListener("click", () => { if (!lines.length || window.confirm(say("Clear the basket?"))) reset(); });
  $("pos-next").addEventListener("click", () => { $("pos-done").close(); reset(); });
  $("pos-done").addEventListener("close", reset);
  document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));

  document.addEventListener("keydown", (event) => {
    if (document.querySelector("dialog[open]")) return;
    const keys = {
      F2: () => $("pos-q").focus(),
      F4: hold,
      F6: showHeld,
      F8: quote,
      F9: pay,
      Escape: () => {
        if ($("pos-q").value) { $("pos-q").value = ""; search(""); }
        else if (lines.length && window.confirm(say("Clear the basket?"))) reset();
      },
    };
    if (keys[event.key]) {
      event.preventDefault();
      keys[event.key]();
    }
  });

  // The page and its files, kept on this computer so the till opens without internet.
  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker
      .register(settings.urls.worker)
      .then(() => navigator.serviceWorker.ready)
      .then((ready) => {
        const files = Array.from(document.querySelectorAll("script[src], link[rel=stylesheet][href]"), (n) => n.src || n.href);
        if (ready.active) ready.active.postMessage({ keep: [location.href].concat(files) });
      })
      .catch(() => {});
  }

  $("pos-offline").hidden = !offline;
  reset();
  countWaiting();
  if (!offline) {
    O.refresh(settings).catch(() => {});
    sendWaiting();
  }
})();
