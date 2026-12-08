/* SPLICE87 Studio: theme, copy buttons, previews, technique filters, film planner. No network. */
(function () {
  "use strict";
  var root = document.documentElement;
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---- theme (dark first; the choice is remembered when storage is available)
  var themeBtn = document.getElementById("theme");
  function setTheme(t) {
    root.setAttribute("data-theme", t);
    if (themeBtn) {
      themeBtn.textContent = t === "dark" ? "Light" : "Dark";
      themeBtn.setAttribute("aria-pressed", t === "light" ? "true" : "false");
      themeBtn.setAttribute("aria-label", "Switch to " + (t === "dark" ? "light" : "dark") + " theme");
    }
  }
  var saved = null;
  try { saved = localStorage.getItem("s87-studio-theme"); } catch (e) { saved = null; }
  setTheme(saved === "light" ? "light" : "dark");
  if (themeBtn) themeBtn.addEventListener("click", function () {
    var t = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    setTheme(t);
    try { localStorage.setItem("s87-studio-theme", t); } catch (e) { /* private mode */ }
  });

  // ---- copy buttons
  function copyText(text, btn) {
    function done() { btn.textContent = "Copied"; btn.classList.add("done"); setTimeout(function () { btn.textContent = "Copy"; btn.classList.remove("done"); }, 1400); }
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); done(); } catch (e) { btn.textContent = "Select"; }
      document.body.removeChild(ta);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, fallback);
    else fallback();
  }
  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest && ev.target.closest(".copy");
    if (!btn) return;
    var src = btn.getAttribute("data-target") ? document.getElementById(btn.getAttribute("data-target")) : btn.parentNode.querySelector("code, textarea");
    if (src) copyText(src.value !== undefined && src.tagName === "TEXTAREA" ? src.value : src.textContent, btn);
  });

  // ---- previews: play when visible, never autoplay with reduced motion
  var videos = Array.prototype.slice.call(document.querySelectorAll("video.pv"));
  if (!reduce && "IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        var v = en.target;
        if (en.isIntersecting && !v.closest("[hidden]")) { if (v.preload === "none") v.preload = "metadata"; var p = v.play(); if (p && p.catch) p.catch(function () {}); }
        else if (!v.paused && v.muted) v.pause();
      });
    }, { threshold: 0.4 });
    videos.forEach(function (v) { io.observe(v); });
  }

  // ---- family selector for the motion section
  var famButtons = Array.prototype.slice.call(document.querySelectorAll(".famsel button"));
  famButtons.forEach(function (b) {
    b.addEventListener("click", function () {
      var fam = b.getAttribute("data-fam");
      famButtons.forEach(function (x) { x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
      document.querySelectorAll("#motion .pvwrap").forEach(function (w) {
        var show = w.getAttribute("data-fam") === fam;
        w.hidden = !show;
        var v = w.querySelector("video");
        if (v && !show) v.pause();
        if (v && show && !reduce) { var p = v.play(); if (p && p.catch) p.catch(function () {}); }
      });
    });
  });

  // ---- technique filters
  var cards = Array.prototype.slice.call(document.querySelectorAll("#tcards .card"));
  var q = document.getElementById("tq"), fFile = document.getElementById("tfile"), fTag = document.getElementById("ttag"),
      fType = document.getElementById("ttype"), fRoute = document.getElementById("troute"), fEv = document.getElementById("tev"),
      count = document.getElementById("tcount"), none = document.getElementById("tnone"), form = document.getElementById("tfilter");
  function has(list, v) { return (" " + list + " ").indexOf(" " + v + " ") >= 0; }
  function filter() {
    var text = (q.value || "").trim().toLowerCase(), n = 0;
    cards.forEach(function (c) {
      var ok = (!fFile.value || c.getAttribute("data-file") === fFile.value) &&
        (!fTag.value || has(c.getAttribute("data-tags"), fTag.value)) &&
        (!fType.value || has(c.getAttribute("data-types"), fType.value)) &&
        (!fRoute.value || has(c.getAttribute("data-routes"), fRoute.value)) &&
        (!fEv.value || has(c.getAttribute("data-ev"), fEv.value)) &&
        (!text || c.textContent.toLowerCase().indexOf(text) >= 0);
      c.hidden = !ok; if (ok) n++;
    });
    count.textContent = n + " of " + cards.length + " cards";
    none.hidden = n > 0;
  }
  if (form) {
    [q, fFile, fTag, fType, fRoute, fEv].forEach(function (el) { el.addEventListener("input", filter); el.addEventListener("change", filter); });
    form.addEventListener("reset", function () { setTimeout(filter, 0); });
    filter();
  }
  function openCard(id) {
    var el = document.getElementById("t-" + id);
    if (el) { el.hidden = false; el.open = true; }
  }
  if (location.hash.indexOf("#t-") === 0) openCard(location.hash.slice(3));
  window.addEventListener("hashchange", function () { if (location.hash.indexOf("#t-") === 0) openCard(location.hash.slice(3)); });

  // ---- planner
  var dataEl = document.getElementById("plan-data"), out = document.getElementById("planout"), planner = document.getElementById("planner");
  if (!dataEl || !out || !planner) return;
  var D = JSON.parse(dataEl.textContent), P = D.plan;
  function esc(s) { return String(s).replace(/[&<>"']/g, function (ch) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]; }); }
  function uniq(a) { var s = {}, o = []; a.forEach(function (x) { if (!s[x]) { s[x] = 1; o.push(x); } }); return o; }
  var n = 0;
  function cmdBlock(text) { n++; return '<div class="cmd"><pre><code>' + esc(text) + '</code></pre><button type="button" class="copy" aria-label="Copy command">Copy</button></div>'; }
  function render() {
    var ft = (planner.querySelector('input[name="ft"]:checked') || {}).value || "travel";
    var hasSel = P.has.filter(function (h) { var el = planner.querySelector('input[name="has"][value="' + h + '"]'); return el && el.checked; });
    var ids = (P.suggest[ft + "|" + hasSel.join(",")] || []).map(function (k) { return P.ids[k]; });
    var fams = P.families[ft] || [];
    var comps = uniq((P.components.always || []).concat.apply(P.components.always || [], hasSel.map(function (h) { return P.components[h] || []; })));
    var notes = hasSel.map(function (h) { return P.notes[h]; }).filter(Boolean);
    var hasArg = hasSel.length ? " --has " + hasSel.join(",") : "";
    var fam0 = fams[0] || "clean-editorial";
    var lines = ["Film type: " + ft, "Material: " + (hasSel.join(", ") || "none listed"), "",
      "Families to compare: " + fams.join(", "), "Components: " + comps.join(", "), "", "Technique cards (a menu, not a checklist):"]
      .concat(ids.map(function (i) { return "  " + i + "  " + (D.cards[i] || ""); }));
    var h = '<article><h3>Families to compare</h3><ul>' + fams.map(function (f) {
      var p = (D.families[f] || {}).palette || {};
      return '<li><a href="#fam-' + esc(f) + '">' + esc(f) + '</a> <span class="sw">' + Object.keys(p).map(function (k) { return '<span class="chip" title="' + esc(k + " " + p[k]) + '" style="background:' + esc(p[k]) + '"></span>'; }).join("") + '</span><br><span class="small dim">' + esc((D.families[f] || {}).about || "") + "</span></li>";
    }).join("") + '</ul><h3>Components</h3><ul>' + comps.map(function (c) { return '<li><a href="#c-' + esc(c) + '" class="mono">' + esc(c) + '</a> <span class="small dim">' + esc(D.components[c] || "") + "</span></li>"; }).join("") + "</ul>" +
      (notes.length ? '<ul class="small">' + notes.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul>" : "") + "</article>";
    h += '<article><h3>Technique cards</h3><p class="small dim">From creative_direction.py suggest: ' + ids.length + ' candidates, at most three per family file.</p><ol>' +
      ids.map(function (i) { return '<li><a href="#t-' + esc(i) + '" class="mono">' + esc(i) + "</a> " + esc(D.cards[i] || "") + "</li>"; }).join("") + "</ol></article>";
    h += '<article><h3>Commands</h3>' +
      cmdBlock("python3 scripts/creative_direction.py init --project <root> --film-type " + ft + (hasSel.indexOf("narration") >= 0 ? " --narration yes" : "")) +
      cmdBlock("python3 scripts/creative_direction.py suggest --film-type " + ft + hasArg) +
      cmdBlock("python3 scripts/technique_search.py --ids " + (ids.join(",") || "ST1")) +
      cmdBlock('python3 scripts/motion_kit.py style --family ' + fam0 + ' --seed 1 --name "My film" --out editing/art-direction.json') +
      '<h3>Shortlist</h3><textarea id="shortlist" readonly aria-label="Shortlist">' + esc(lines.join("\n")) + '</textarea>' +
      '<button type="button" class="copy" data-target="shortlist">Copy</button></article>';
    out.innerHTML = h;
  }
  planner.addEventListener("change", render);
  render();
})();
