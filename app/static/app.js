/* Pocksy shared progressive-enhancement interactions */
(function () {
  "use strict";

  // Service worker registration for PWA & Android Web Share Target
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(function (err) {
      console.warn("SW register failed:", err);
    });
  }

  // Frosted sticky topbar elevation on scroll
  const topbar = document.querySelector(".topbar");
  if (topbar) {
    const syncTopbar = function () {
      topbar.classList.toggle("scrolled", window.scrollY > 12);
    };
    syncTopbar();
    window.addEventListener("scroll", syncTopbar, { passive: true });
  }

  // Shared segmented-pill tab switching with active-tab centering
  document.querySelectorAll(".underline-tabs").forEach(function (rail) {
    const tabs = rail.querySelectorAll(".utab");
    if (!tabs.length) return;
    const active = rail.querySelector(".utab.active");
    if (active && typeof active.scrollIntoView === "function") {
      active.scrollIntoView({ behavior: "auto", inline: "center", block: "nearest" });
    }
    tabs.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const target = btn.getAttribute("data-tab");
        if (!target) return;
        if (navigator.vibrate) { try { navigator.vibrate(8); } catch (_e) {} }
        tabs.forEach(function (b) {
          const on = b === btn;
          b.classList.toggle("active", on);
          b.setAttribute("aria-selected", on ? "true" : "false");
        });
        document.querySelectorAll(".pane").forEach(function (p) {
          p.classList.toggle("active", p.id === "pane-" + target);
        });
        if (typeof btn.scrollIntoView === "function") {
          btn.scrollIntoView({ behavior: "smooth", inline: "center", block: "nearest" });
        }
        try {
          const url = new URL(window.location.href);
          url.searchParams.set("tab", target);
          window.history.replaceState(null, "", url.pathname + url.search + url.hash);
        } catch (_e) {}
      });
    });
  });

  // Subtle haptic tap on primary interactive buttons (progressive enhancement)
  document.addEventListener("click", function (ev) {
    if (!navigator.vibrate) return;
    const hit = ev.target && ev.target.closest && ev.target.closest(".btn-primary, .btn-chip, .mic-btn, .tabbar-add, .pip-icon-btn");
    if (hit && !hit.disabled) {
      try { navigator.vibrate(8); } catch (_e) {}
    }
  }, { passive: true });

  // Dropzone filename feedback & drag-over state
  document.querySelectorAll("[data-file-label]").forEach(function (inp) {
    const labelEl = document.getElementById(inp.getAttribute("data-file-label"));
    const dropLabel = inp.id ? document.querySelector('label[for="' + inp.id + '"]') : null;
    inp.addEventListener("change", function () {
      if (labelEl && inp.files && inp.files[0]) {
        labelEl.textContent = inp.files[0].name;
      }
    });
    if (dropLabel) {
      ["dragenter", "dragover"].forEach(function (evt) {
        dropLabel.addEventListener(evt, function (e) {
          e.preventDefault();
          dropLabel.classList.add("dragover");
        });
      });
      ["dragleave", "drop"].forEach(function (evt) {
        dropLabel.addEventListener(evt, function () {
          dropLabel.classList.remove("dragover");
        });
      });
    }
  });
})();

// Profile slide-over drawer
(function () {
  "use strict";
  const layer = document.getElementById("drawerLayer");
  const drawer = document.getElementById("profileDrawer");
  const backdrop = document.getElementById("drawerBackdrop");
  if (!layer || !drawer || !backdrop) return;
  function openDrawer() {
    layer.hidden = false;
    requestAnimationFrame(function () {
      drawer.classList.add("open");
    });
    drawer.setAttribute("aria-hidden", "false");
    document.querySelectorAll("[data-open-drawer]").forEach(function (b) {
      b.setAttribute("aria-expanded", "true");
    });
  }
  function closeDrawer() {
    drawer.classList.remove("open");
    drawer.setAttribute("aria-hidden", "true");
    document.querySelectorAll("[data-open-drawer]").forEach(function (b) {
      b.setAttribute("aria-expanded", "false");
    });
    setTimeout(function () {
      if (!drawer.classList.contains("open")) layer.hidden = true;
    }, 200);
  }
  document.addEventListener("click", function (ev) {
    if (ev.target && ev.target.closest && ev.target.closest("[data-open-drawer]")) {
      ev.preventDefault();
      openDrawer();
    } else if (ev.target && ev.target.closest && ev.target.closest("[data-close-drawer]")) {
      closeDrawer();
    }
  });
  backdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && drawer.classList.contains("open")) closeDrawer();
  });
})();

// Global 1-tap instant voice recording from center Mic nav button
(function () {
  "use strict";
  const layer = document.getElementById("voiceSheetLayer");
  const backdrop = document.getElementById("voiceSheetBackdrop");
  const trigger = document.getElementById("globalVoiceBtn");
  const orbWrap = document.getElementById("vsOrbWrap");
  const wave = document.getElementById("vsWave");
  const titleEl = document.getElementById("vsTitle");
  const subEl = document.getElementById("vsSub");
  const timerEl = document.getElementById("vsTimer");
  const stopBtn = document.getElementById("vsStopBtn");
  const cancelBtn = document.getElementById("vsCancelBtn");
  if (!layer || !trigger || !stopBtn || !cancelBtn) return;

  let recorder = null;
  let stream = null;
  let chunks = [];
  let timerId = null;
  let secondsLeft = 30;
  let cancelled = false;
  let active = false;

  function cleanupMedia() {
    if (timerId) { clearInterval(timerId); timerId = null; }
    if (stream) { stream.getTracks().forEach(function (t) { t.stop(); }); stream = null; }
    active = false;
    trigger.classList.remove("is-recording");
    if (orbWrap) orbWrap.classList.remove("recording");
    if (wave) wave.classList.remove("recording");
  }

  function closeSheet() {
    layer.classList.remove("open");
    setTimeout(function () {
      if (!layer.classList.contains("open")) layer.hidden = true;
    }, 180);
  }

  function openSheet() {
    layer.hidden = false;
    requestAnimationFrame(function () {
      layer.classList.add("open");
    });
  }

  function finishCancel() {
    cancelled = true;
    if (recorder && recorder.state !== "inactive") {
      try { recorder.stop(); } catch (_e) {}
    }
    cleanupMedia();
    closeSheet();
  }

  function finishStop() {
    cancelled = false;
    if (recorder && recorder.state !== "inactive") {
      recorder.stop();
    }
  }

  async function startVoice() {
    if (active) {
      finishStop();
      return;
    }
    cancelled = false;
    openSheet();
    stopBtn.disabled = true;
    if (titleEl) titleEl.textContent = "Starting mic…";
    if (subEl) subEl.textContent = "Speak amount & payee";

    if (!navigator.mediaDevices || !window.MediaRecorder) {
      if (titleEl) titleEl.textContent = "Mic unavailable";
      if (subEl) subEl.textContent = "Use Type to log instead.";
      return;
    }

    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (_err) {
      if (titleEl) titleEl.textContent = "Mic blocked";
      if (subEl) subEl.textContent = "Allow microphone access in your browser.";
      return;
    }

    try {
      recorder = new MediaRecorder(stream);
    } catch (_err) {
      cleanupMedia();
      if (titleEl) titleEl.textContent = "Mic unavailable";
      if (subEl) subEl.textContent = "Use Type to log instead.";
      return;
    }

    chunks = [];
    secondsLeft = 30;
    active = true;
    stopBtn.disabled = false;
    trigger.classList.add("is-recording");
    if (orbWrap) orbWrap.classList.add("recording");
    if (wave) wave.classList.add("recording");
    if (titleEl) titleEl.textContent = "Listening…";
    if (subEl) subEl.innerHTML = '“Chai 20, auto 60” · <span id="vsTimer">0:30</span>';

    timerId = setInterval(function () {
      secondsLeft -= 1;
      const tEl = document.getElementById("vsTimer");
      if (tEl) tEl.textContent = "0:" + String(Math.max(0, secondsLeft)).padStart(2, "0");
      if (secondsLeft <= 0) finishStop();
    }, 1000);

    recorder.ondataavailable = function (ev) {
      if (ev.data && ev.data.size > 0) chunks.push(ev.data);
    };

    recorder.onstop = async function () {
      const wasCancelled = cancelled;
      cleanupMedia();
      if (wasCancelled) return;
      stopBtn.disabled = true;
      if (titleEl) titleEl.textContent = "Reading your note…";
      if (subEl) subEl.textContent = "Preparing confirmation preview";
      const cleanType = (recorder.mimeType || "audio/webm").split(";")[0].trim() || "audio/webm";
      const ext = cleanType.includes("mp4") ? "m4a" : (cleanType.includes("ogg") ? "ogg" : "webm");
      const blob = new Blob(chunks, { type: cleanType });
      const fd = new FormData();
      fd.append("audio", blob, "note." + ext);
      fd.append("spoken_lang", "unknown");
      try {
        const resp = await fetch("/capture/voice", { method: "POST", body: fd });
        const data = await resp.json();
        if (!resp.ok || !data.ok) {
          if (titleEl) titleEl.textContent = "Couldn’t read that";
          if (subEl) subEl.textContent = data.error || "Try again.";
          return;
        }
        if (data.stage_url) {
          window.location.href = data.stage_url;
          return;
        }
        if (titleEl) titleEl.textContent = "No amount found";
        if (subEl) subEl.textContent = data.transcript ? ('“' + data.transcript + '”') : "Try saying the rupee amount clearly.";
      } catch (_err) {
        if (titleEl) titleEl.textContent = "Upload failed";
        if (subEl) subEl.textContent = "Check connection and try again.";
      }
    };

    recorder.start();
  }

  trigger.addEventListener("click", startVoice);
  stopBtn.addEventListener("click", finishStop);
  cancelBtn.addEventListener("click", finishCancel);
  if (backdrop) backdrop.addEventListener("click", finishCancel);
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && layer.classList.contains("open")) finishCancel();
  });
})();
