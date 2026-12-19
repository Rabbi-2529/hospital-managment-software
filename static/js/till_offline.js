/* The till without internet.
 *
 * The till keeps a copy of what is on its store's shelves on this computer, and searches it
 * when the server cannot be reached. A sale made then is kept here, in a queue, and sent
 * when the line is back. Each sale carries its own id (`ref`): if it is sent twice, because
 * an answer was lost on the way back, the server gives back the first one. Nothing is sold
 * twice.
 *
 * Only the person who made a sale sends it, into their own open register. A sale the server
 * refuses (the price changed, another till sold the last pack) stays here with the reason,
 * for somebody to look at.
 *
 * Kept in IndexedDB: "kv" holds each store's copy; "queue" holds the sales, by ref.
 */
window.TillOffline = (function () {
  "use strict";

  const NAME = "hms-till";
  const VERSION = 1;
  let opened = null;

  function db() {
    if (!window.indexedDB) return Promise.reject(new Error("no IndexedDB"));
    if (!opened) {
      opened = new Promise((resolve, reject) => {
        const request = indexedDB.open(NAME, VERSION);
        request.onupgradeneeded = () => {
          const base = request.result;
          if (!base.objectStoreNames.contains("kv")) base.createObjectStore("kv");
          if (!base.objectStoreNames.contains("queue")) base.createObjectStore("queue", { keyPath: "ref" });
        };
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
    }
    return opened;
  }

  function run(store, mode, work) {
    return db().then(
      (base) =>
        new Promise((resolve, reject) => {
          const tx = base.transaction(store, mode);
          const result = work(tx.objectStore(store));
          tx.oncomplete = () => resolve(result && "result" in result ? result.result : result);
          tx.onerror = () => reject(tx.error);
          tx.onabort = () => reject(tx.error);
        })
    );
  }

  const copyKey = (settings) => "copy:" + settings.tenant + ":" + settings.store;

  // ------------------------------------------------------------------ the copy
  function refresh(settings) {
    return fetch(settings.urls.copy + "?store=" + settings.store, { headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then((r) => {
        if (!r.ok || !(r.headers.get("Content-Type") || "").includes("json")) throw new Error("no copy");
        return r.json();
      })
      .then((copy) => run("kv", "readwrite", (s) => s.put(copy, copyKey(settings))).then(() => copy));
  }

  function copy(settings) {
    return run("kv", "readonly", (s) => s.get(copyKey(settings))).catch(() => null);
  }

  // The same as the server's search, as near as a copy can: a scanned code first, then
  // every word in the name, the generic or the maker, those in stock first.
  function search(kept, term) {
    if (!kept) return { results: [], best: false };
    const medicines = kept.medicines || [];
    term = (term || "").trim();
    if (!term) {
      const byId = new Map(medicines.map((m) => [m.id, m]));
      let best = (kept.best || []).map((id) => byId.get(id)).filter((m) => m && m.available);
      if (best.length < 12) best = best.concat(medicines.filter((m) => m.available && !best.includes(m))).slice(0, 12);
      return { results: best, best: true };
    }
    const code = term.toLowerCase();
    const scanned = medicines.find((m) => (m.codes || []).some((c) => String(c).toLowerCase() === code));
    if (scanned) return { results: [scanned], best: false };
    const words = code.split(/\s+/);
    const found = medicines.filter((m) => {
      const text = [m.name, m.generic, m.maker].join(" ").toLowerCase();
      return words.every((w) => text.includes(w));
    });
    found.sort((a, b) => (b.available > 0) - (a.available > 0) || a.name.localeCompare(b.name));
    return { results: found.slice(0, 12), best: false };
  }

  // Take what a kept sale sold off the copy, so the next one does not sell it again.
  function takeFromCopy(settings, lines) {
    return copy(settings).then((kept) => {
      if (!kept) return null;
      const byId = new Map(kept.medicines.map((m) => [m.id, m]));
      for (const line of lines) {
        const medicine = byId.get(line.medicine);
        if (!medicine) continue;
        let wanted = line.pieces;
        const batches = line.batch ? medicine.batches.filter((b) => String(b.id) === String(line.batch)) : medicine.batches;
        for (const b of batches) {
          if (!wanted) break;
          const units = Math.min(b.units, wanted);
          b.units -= units;
          wanted -= units;
        }
        medicine.batches = medicine.batches.filter((b) => b.units > 0);
        medicine.available = medicine.batches.reduce((n, b) => n + b.units, 0);
      }
      return run("kv", "readwrite", (s) => s.put(kept, copyKey(settings))).then(() => kept);
    });
  }

  // ------------------------------------------------------------------ the queue
  // A random id where crypto.randomUUID is not offered (a page not served over https).
  function newRef() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    const bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  // What the slip says until the server gives it a number of its own.
  function slipNumber(when) {
    const pad = (n) => String(n).padStart(2, "0");
    const letters = Math.random().toString(36).slice(2, 6).toUpperCase();
    return "OFF-" + pad(when.getMonth() + 1) + pad(when.getDate()) + "-" + letters;
  }

  function keep(row) {
    return run("queue", "readwrite", (s) => s.put(row));
  }

  function drop(ref) {
    return run("queue", "readwrite", (s) => s.delete(ref));
  }

  // This person's kept sales in this business, oldest first.
  function waiting(tenant, user) {
    return run("queue", "readonly", (s) => s.getAll())
      .then((rows) =>
        (rows || [])
          .filter((row) => String(row.tenant) === String(tenant) && String(row.user) === String(user))
          .sort((a, b) => a.sold_at.localeCompare(b.sold_at))
      )
      .catch(() => []);
  }

  let sending = null;

  // Send what is waiting, a few at a time, store by store. Resolves to
  // {sent, refused, offline, signedOut}.
  function send(settings) {
    if (sending) return sending;
    const said = { sent: 0, refused: 0, offline: false, signedOut: false };
    sending = waiting(settings.tenant, settings.user)
      .then((rows) => {
        const csrf = document.querySelector("input[name=csrfmiddlewaretoken]");
        const stores = [...new Set(rows.map((row) => row.store))];
        let chain = Promise.resolve();
        for (const store of stores) {
          const mine = rows.filter((row) => row.store === store);
          for (let i = 0; i < mine.length; i += settings.offlineBatch || 20) {
            const batch = mine.slice(i, i + (settings.offlineBatch || 20));
            chain = chain.then(() => {
              if (said.offline || said.signedOut) return null;
              return fetch(settings.urls.sync + "?store=" + store, {
                method: "POST",
                headers: {
                  "Content-Type": "application/json",
                  "X-CSRFToken": csrf ? csrf.value : "",
                  "X-Requested-With": "XMLHttpRequest",
                },
                body: JSON.stringify({ sales: batch.map((row) => ({ ref: row.ref, sold_at: row.sold_at, sale: row.sale })) }),
              })
                .then((r) => {
                  // Signed out, or the page is too old to post: a sign-in page comes back.
                  if (!(r.headers.get("Content-Type") || "").includes("json")) {
                    said.signedOut = true;
                    return null;
                  }
                  return r.json().then((data) => {
                    const work = [];
                    for (const answer of data.results || []) {
                      const row = batch.find((b) => b.ref === answer.ref);
                      if (!row) continue;
                      if (answer.ok) {
                        said.sent += 1;
                        work.push(drop(row.ref));
                      } else {
                        said.refused += 1;
                        row.error = answer.error;
                        work.push(keep(row));
                      }
                    }
                    return Promise.all(work);
                  });
                })
                .catch(() => {
                  said.offline = true;
                });
            });
          }
        }
        return chain;
      })
      .then(() => said)
      .finally(() => {
        sending = null;
      });
    return sending;
  }

  // The register page: say how many are still waiting before it is closed.
  function warnHere() {
    document.querySelectorAll("[data-till-waiting]").forEach((box) => {
      waiting(box.dataset.tenant, box.dataset.user).then((rows) => {
        if (!rows.length) return;
        const count = box.querySelector("[data-till-count]");
        if (count) count.textContent = rows.length;
        box.hidden = false;
      });
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", warnHere);
  else warnHere();

  return { refresh, copy, search, takeFromCopy, newRef, slipNumber, keep, drop, waiting, send };
})();
