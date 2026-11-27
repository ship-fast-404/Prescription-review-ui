/* Review workspace: autosave of the annotated verbatim, and the image viewer. No libraries. */
(function () {
  "use strict";

  var form = document.getElementById("work");
  if (!form) { return; }

  // ------------------------------------------------------------------ autosave
  var area = document.getElementById("text");
  var revision = form.elements["revision"];
  var docPk = Number(form.elements["doc"].value);
  var csrf = form.elements["csrfmiddlewaretoken"].value;
  var statusChip = document.getElementById("save-status");
  var changedNote = document.getElementById("changed");
  var banner = document.getElementById("banner");
  var modelText = JSON.parse(document.getElementById("model-text").textContent);
  var submitBtn = document.getElementById("submit");          // "Submit and next": the main button
  var actionButtons = document.querySelectorAll(".foot button");
  var resetBtn = document.getElementById("reset");

  var SAVE_DELAY = 1500;      // after the last key
  var RETRY_DELAY = 5000;     // after a failed save
  var savedText = norm(area.value);
  var timer = null, saving = false, queued = false, stopped = false, leaving = false, failed = false;

  function norm(s) { return s.replace(/\r\n?/g, "\n"); }
  function isDirty() { return norm(area.value) !== savedText; }
  function setStatus(kind, text) { statusChip.className = "chip " + kind; statusChip.textContent = text; }

  function showChanged() {
    var same = norm(area.value) === modelText;
    changedNote.textContent = same ? "Same as the model's verbatim" : "Edited: differs from the model's verbatim";
    changedNote.className = "small " + (same ? "mut" : "");
    resetBtn.disabled = same || stopped;
  }

  function stop(message) {
    // Newer text exists elsewhere, or the session ended: this page must not write any more.
    stopped = true;
    clearTimeout(timer);
    area.disabled = true;
    Array.prototype.forEach.call(actionButtons, function (b) { b.disabled = true; });
    resetBtn.disabled = true;
    Array.prototype.forEach.call(document.querySelectorAll("#symbols button"), function (b) { b.disabled = true; });
    setStatus("failed", "Not saved");
    document.getElementById("banner-text").textContent = message;
    banner.hidden = false;
  }

  function schedule(delay) {
    clearTimeout(timer);
    timer = setTimeout(save, delay);
  }

  function save(keepalive) {
    if (stopped || !isDirty()) { return Promise.resolve(true); }
    if (saving) { queued = true; return Promise.resolve(false); }
    saving = true;
    var text = norm(area.value);
    setStatus("saving", "Saving…");
    return fetch(form.dataset.saveUrl, {
      method: "POST",
      credentials: "same-origin",
      keepalive: keepalive === true,
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify({ doc: docPk, text: text, revision: Number(revision.value) })
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (response.ok) {
          revision.value = data.revision;
          savedText = text;
          failed = false;
          if (isDirty()) { setStatus("unsaved", "Unsaved changes"); }
          else if (data.on_disk === false) { setStatus("failed", "Saved, but not in the output folder"); }
          else { setStatus("saved", "Saved " + data.saved_at); }
          return true;
        }
        if (response.status === 409 || response.status === 401 || response.status === 403) {
          stop(data.message || "This page can no longer save. Reload it.");
          return false;
        }
        throw new Error("HTTP " + response.status);
      });
    }).catch(function () {
      failed = true;
      setStatus("failed", "Not saved, trying again");
      schedule(RETRY_DELAY);
      return false;
    }).then(function (ok) {
      saving = false;
      if (queued) { queued = false; schedule(0); }
      return ok;
    });
  }

  area.addEventListener("input", function () {
    if (stopped) { return; }
    setStatus("unsaved", "Unsaved changes");
    showChanged();
    schedule(SAVE_DELAY);
  });
  area.addEventListener("blur", function () { if (isDirty()) { schedule(0); } });

  document.addEventListener("keydown", function (e) {
    if (!(e.ctrlKey || e.metaKey)) { return; }
    if (e.key.toLowerCase() === "s") { e.preventDefault(); schedule(0); }
    if (e.key === "Enter") { e.preventDefault(); submitBtn.click(); }
  });

  // Symbols and markers that are not on the keyboard. A marker with "|" wraps the selected text.
  document.getElementById("symbols").addEventListener("click", function (e) {
    var button = e.target.closest("button");
    if (!button || stopped) { return; }
    var start = area.selectionStart, end = area.selectionEnd;
    var selected = area.value.slice(start, end);
    var text, caret;
    if (button.dataset.wrap) {
      var parts = button.dataset.wrap.split("|");
      text = parts[0] + selected + parts[1];
      caret = start + parts[0].length + selected.length;
    } else {
      text = button.dataset.insert;
      caret = start + text.length;
    }
    area.focus();
    area.setRangeText(text, start, end, "end");
    area.setSelectionRange(caret, caret);
    area.dispatchEvent(new Event("input"));
  });

  resetBtn.addEventListener("click", function () {
    if (!window.confirm("Replace your text with the model's verbatim? Your changes to this document will be lost.")) { return; }
    area.value = modelText;
    area.dispatchEvent(new Event("input"));
    area.focus();
  });

  // Submit and Skip send the text with the form itself, so nothing typed is left behind.
  form.addEventListener("submit", function (e) {
    var isSkip = e.submitter && e.submitter.dataset.kind === "skip";
    if (stopped) { e.preventDefault(); return; }
    if (!isSkip && !window.confirm("Submit " + form.dataset.docId + "?\n\nA submitted document is final and cannot be changed.")) {
      e.preventDefault();
      return;
    }
    leaving = true;
    clearTimeout(timer);
  });

  // Links and the Log out button first save, then go.
  Array.prototype.forEach.call(document.querySelectorAll(".js-save-first"), function (el) {
    var isForm = el.tagName === "FORM";
    el.addEventListener(isForm ? "submit" : "click", function (e) {
      if (leaving || stopped || !isDirty()) { leaving = true; return; }
      e.preventDefault();
      save().then(function (ok) {
        if (!ok && !stopped && !window.confirm("The last changes could not be saved. Leave anyway?")) { return; }
        leaving = true;
        if (isForm) { el.submit(); } else { window.location.href = el.href; }
      });
    });
  });

  // Leaving without a click (reload, closing the tab, typing another address): the browser's "beacon"
  // delivers the last text even though the page is going away. It is sent as early as possible
  // (beforeunload), so that a reloaded page already shows the text, and again at pagehide if the text
  // changed in between.
  var beaconText = null;
  function lastSave() {
    if (leaving || stopped || !isDirty() || !navigator.sendBeacon) { return; }
    var text = norm(area.value);
    if (text === beaconText) { return; }
    beaconText = text;
    navigator.sendBeacon(form.dataset.saveUrl, new URLSearchParams({
      csrfmiddlewaretoken: csrf, doc: String(docPk), text: text, revision: revision.value }));
  }
  window.addEventListener("beforeunload", function (e) {
    if (leaving || stopped || !isDirty()) { return; }
    if (failed) { e.preventDefault(); e.returnValue = ""; return; }     // the server is not answering: ask before leaving
    lastSave();
  });
  window.addEventListener("pagehide", lastSave);
  // Switching to another tab or window: save now, the page stays alive.
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden" && !leaving && isDirty() && beaconText === null) { schedule(0); }
    if (document.visibilityState === "visible") { refresh(); }
  });
  // Is this page showing an older copy than the server holds? That happens when the page is reloaded a
  // moment before the last save arrives, and when the document was edited in another tab. As long as
  // nothing has been typed here, the newer text is simply taken over.
  function refresh() {
    if (stopped || leaving || saving || isDirty()) { return; }
    var before = norm(area.value);
    fetch(form.dataset.stateUrl, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) {
        if (!data || stopped || saving || norm(area.value) !== before) { return; }
        if (data.status !== "IN_PROGRESS") { stop("This document has already been submitted. Reload to get your current document."); return; }
        if (data.revision > Number(revision.value)) {
          area.value = data.text;
          savedText = norm(data.text);
          revision.value = data.revision;
          beaconText = null;
          setStatus("saved", "Saved " + data.saved_at);
          showChanged();
        }
      }).catch(function () { /* the next save will report a problem, if there is one */ });
  }
  setTimeout(refresh, 150);
  setTimeout(refresh, 1200);
  window.addEventListener("focus", refresh);

  // Coming back with the Back button shows an old copy of the page: load the current one instead.
  window.addEventListener("pageshow", function (e) { if (e.persisted) { window.location.reload(); } });

  showChanged();

  // ------------------------------------------------------------------ image viewer
  var viewer = document.getElementById("viewer");
  var img = document.getElementById("page");
  if (!img) { return; }
  var zoomLabel = document.getElementById("zoom-label");
  var scale = 1, tx = 0, ty = 0, rotation = 0, fitScale = 1;

  function apply() {
    img.style.transform = "translate(-50%, -50%) translate(" + tx + "px, " + ty + "px) rotate(" + rotation + "deg) scale(" + scale + ")";
    zoomLabel.textContent = Math.round(scale * 100) + "%";
  }
  function fit() {
    var w = img.naturalWidth, h = img.naturalHeight;
    if (!w || !h) { return; }
    if (rotation % 180 !== 0) { var t = w; w = h; h = t; }
    fitScale = Math.min(viewer.clientWidth / w, viewer.clientHeight / h) * 0.98;
    scale = fitScale; tx = 0; ty = 0;
    apply();
  }
  function zoomAt(factor, cx, cy) {
    var next = Math.min(8, Math.max(fitScale * 0.5, scale * factor));
    var k = next / scale;
    tx = cx - (cx - tx) * k;
    ty = cy - (cy - ty) * k;
    scale = next;
    apply();
  }
  function centre(e) {
    var r = viewer.getBoundingClientRect();
    return [e.clientX - r.left - r.width / 2, e.clientY - r.top - r.height / 2];
  }

  if (img.complete && img.naturalWidth) { fit(); } else { img.addEventListener("load", fit); }
  img.addEventListener("error", function () {
    viewer.innerHTML = '<div class="missing">The image could not be shown. Reload the page; if it stays like this, tell the administrator.</div>';
  });
  window.addEventListener("resize", function () { if (Math.abs(scale - fitScale) < 1e-6) { fit(); } });

  viewer.addEventListener("wheel", function (e) {
    e.preventDefault();
    var c = centre(e);
    zoomAt(Math.exp(-e.deltaY * 0.0015), c[0], c[1]);
  }, { passive: false });

  var drag = null;
  viewer.addEventListener("pointerdown", function (e) {
    drag = { x: e.clientX, y: e.clientY };
    viewer.setPointerCapture(e.pointerId);
    viewer.classList.add("dragging");
  });
  viewer.addEventListener("pointermove", function (e) {
    if (!drag) { return; }
    tx += e.clientX - drag.x; ty += e.clientY - drag.y;
    drag = { x: e.clientX, y: e.clientY };
    apply();
  });
  function endDrag() { drag = null; viewer.classList.remove("dragging"); }
  viewer.addEventListener("pointerup", endDrag);
  viewer.addEventListener("pointercancel", endDrag);
  viewer.addEventListener("dblclick", function (e) {
    if (Math.abs(scale - fitScale) < 1e-6) { var c = centre(e); zoomAt(1 / scale, c[0], c[1]); } else { fit(); }
  });

  document.getElementById("zoom-in").addEventListener("click", function () { zoomAt(1.25, 0, 0); });
  document.getElementById("zoom-out").addEventListener("click", function () { zoomAt(0.8, 0, 0); });
  document.getElementById("fit").addEventListener("click", fit);
  zoomLabel.addEventListener("click", function () { zoomAt(1 / scale, 0, 0); });
  document.getElementById("rotate").addEventListener("click", function () { rotation = (rotation + 270) % 360; fit(); });
})();
