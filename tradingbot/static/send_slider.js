/* Slide to send (2026-12-08, owner): the Send popups submit step 1
   with a drag, not a button — the owner's photo shows a slider, not
   a "Review send" button. Sliding all the way submits the form; the
   confirm screen still follows (the two-step rule survives — the
   slider is only the submit gesture). One slide can only ever create
   one send intent: the lock is set in the form's submit event, so a
   slide that fails validation does NOT lock the slider — the handle
   snaps back and the user can try again. Without JavaScript the
   plain "Review send →" button underneath still submits. */
(function () {
  function formatAmount(value) {
    var n = Number(value);
    if (!isFinite(n)) return "";
    return n.toLocaleString("en-US", { maximumFractionDigits: 4 });
  }

  document.querySelectorAll("[data-send-popup]").forEach(function (form) {
    var asset = form.querySelector("[data-send-asset]");
    var amount = form.querySelector("[data-send-amount]");
    var usd = form.querySelector("[data-send-usd]");
    var balance = form.querySelector("[data-send-balance]");
    var mark = form.querySelector("[data-send-asset-mark]");

    function selectedOption() {
      return asset ? asset.options[asset.selectedIndex] : null;
    }

    function priceUsd() {
      var opt = selectedOption();
      var raw = opt ? opt.getAttribute("data-price-usd")
        : (amount ? amount.getAttribute("data-price-usd") : null);
      var p = parseFloat(raw);
      return isFinite(p) && p > 0 ? p : null;
    }

    function updateLines() {
      if (asset && balance) {
        var opt = selectedOption();
        var bal = opt ? opt.getAttribute("data-balance") : null;
        var ticker = opt ? (opt.getAttribute("data-ticker") || "") : "";
        if (bal !== null && bal !== "") {
          balance.textContent = "Balance: " + formatAmount(bal) + " " + ticker;
        } else {
          balance.textContent = "Balance unavailable";
        }
      }
      if (asset && mark) {
        var opt2 = selectedOption();
        var svg = mark.querySelector("svg");
        var img = mark.querySelector("[data-send-asset-img]");
        var initial = mark.querySelector("[data-send-asset-initial]");
        var image = opt2 ? opt2.getAttribute("data-image") : null;
        var ticker2 = opt2 ? (opt2.getAttribute("data-ticker") || "") : "";
        var isSol = !opt2 || opt2.value === "SOL";
        if (svg) svg.classList.toggle("hidden", !isSol);
        if (img) {
          if (!isSol && image) {
            img.src = image;
            img.classList.remove("hidden");
          } else {
            img.classList.add("hidden");
          }
        }
        if (initial) {
          if (!isSol && !image) {
            initial.textContent = ticker2.charAt(0) || "?";
            initial.classList.remove("hidden");
          } else {
            initial.classList.add("hidden");
          }
        }
      }
      if (usd && amount) {
        var price = priceUsd();
        var val = parseFloat(amount.value);
        if (price !== null && isFinite(val) && val > 0) {
          usd.textContent = "≈ $" + (val * price).toLocaleString(
            "en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
          usd.classList.remove("hidden");
        } else {
          usd.textContent = "";
          usd.classList.add("hidden");
        }
      }
    }

    if (asset) asset.addEventListener("change", updateLines);
    if (amount) amount.addEventListener("input", updateLines);
    updateLines();

    var slider = form.querySelector("[data-send-slider]");
    if (!slider) return;
    var fallback = form.querySelector(".send-popup-fallback-submit");
    if (fallback) fallback.classList.add("hidden");
    var track = slider.querySelector(".send-slider-track");
    var handle = slider.querySelector(".send-slider-handle");
    if (!track || !handle) return;
    var submitted = false;
    var dragging = false;
    var startX = 0;
    var maxSlide = 0;

    form.addEventListener("submit", function () {
      submitted = true;
      slider.classList.add("done");
    });

    function resetHandle() {
      handle.style.left = "";
      handle.classList.remove("send-slider-dragging");
    }

    function complete() {
      if (submitted) return;
      // requestSubmit runs native validation first: an empty or
      // invalid destination/amount fires no submit event, so the
      // lock above never sets and the handle snaps back.
      form.requestSubmit();
      if (!submitted) resetHandle();
    }

    handle.addEventListener("pointerdown", function (e) {
      if (submitted) return;
      dragging = true;
      startX = e.clientX;
      maxSlide = Math.max(0, track.clientWidth - handle.offsetWidth - 8);
      handle.classList.add("send-slider-dragging");
      try { handle.setPointerCapture(e.pointerId); } catch (err) { /* older WebView */ }
      e.preventDefault();
    });

    handle.addEventListener("pointermove", function (e) {
      if (!dragging || submitted) return;
      var dx = Math.min(Math.max(0, e.clientX - startX), maxSlide);
      handle.style.left = (4 + dx) + "px";
      if (dx >= maxSlide * 0.9) {
        dragging = false;
        handle.style.left = "";
        complete();
      }
    });

    function endDrag() {
      if (!dragging) return;
      dragging = false;
      resetHandle();
    }
    handle.addEventListener("pointerup", endDrag);
    handle.addEventListener("pointercancel", endDrag);

    handle.addEventListener("keydown", function (e) {
      if ((e.key === "Enter" || e.key === " ") && !submitted) {
        e.preventDefault();
        complete();
      }
    });
  });
})();
