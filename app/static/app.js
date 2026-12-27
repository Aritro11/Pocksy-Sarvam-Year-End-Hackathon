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
