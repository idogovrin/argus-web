(() => {
  const $ = (s) => document.querySelector(s);
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const hour12 = $("#picker").dataset.clock24 !== "true";
  const L = "en-US";
  const fmtDow = new Intl.DateTimeFormat(L, { weekday: "short", timeZone: tz });
  const fmtDay = new Intl.DateTimeFormat(L, { day: "numeric", timeZone: tz });
  const fmtMon = new Intl.DateTimeFormat(L, { month: "short", timeZone: tz });
  const fmtTime = new Intl.DateTimeFormat(L, { hour: "2-digit", minute: "2-digit", hour12, timeZone: tz });
  const fmtFull = new Intl.DateTimeFormat(L, { weekday: "long", month: "long", day: "numeric", timeZone: tz });
  const dayKey = new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: tz });

  let duration = Number($("#durations .chip.active")?.dataset.duration || 30);
  let typeLabel = $("#types .type.active")?.dataset.label || "";
  let byDay = new Map();
  let selectedDay = null;
  let chosen = null;

  $("#tzInput").value = tz;
  $("#tzNote").textContent = `Times are shown in your time zone (${tz}).`;

  function radio(group, btn) {
    group.forEach((c) => {
      c.classList.toggle("active", c === btn);
      c.setAttribute("aria-checked", c === btn ? "true" : "false");
    });
  }

  const typeBtns = document.querySelectorAll("#types .type");
  typeBtns.forEach((btn) => btn.addEventListener("click", () => {
    radio(typeBtns, btn);
    $("#typeInput").value = btn.dataset.type;
    typeLabel = btn.querySelector("strong").textContent;
    if (chosen) showSelected();
  }));
  if (typeBtns.length) typeLabel = $("#types .type.active strong").textContent;

  const durBtns = document.querySelectorAll("#durations .chip");
  durBtns.forEach((chip) => chip.addEventListener("click", () => {
    radio(durBtns, chip);
    duration = Number(chip.dataset.duration);
    load();
  }));

  async function load() {
    $("#days").innerHTML = '<p class="muted">Loading available times…</p>';
    $("#slots").innerHTML = "";
    $("#formCard").classList.add("hidden");
    chosen = null;
    try {
      const res = await fetch(`/api/slots?duration=${duration}`);
      if (!res.ok) throw new Error(res.status);
      const data = await res.json();
      byDay = new Map();
      for (const iso of data.slots) {
        const d = new Date(iso);
        const k = dayKey.format(d);
        if (!byDay.has(k)) byDay.set(k, []);
        byDay.get(k).push({ iso, d });
      }
      renderDays();
    } catch (e) {
      $("#days").innerHTML = '<p class="muted">We couldn\'t load the calendar right now. Please refresh in a few minutes.</p>';
    }
  }

  function renderDays() {
    const box = $("#days");
    box.innerHTML = "";
    if (!byDay.size) {
      box.innerHTML = '<p class="muted">No times are available right now. Try another meeting length or check back later.</p>';
      $("#slots").innerHTML = "";
      return;
    }
    if (!byDay.has(selectedDay)) selectedDay = byDay.keys().next().value;
    for (const [k, slots] of byDay) {
      const d = slots[0].d;
      const b = document.createElement("button");
      b.type = "button";
      b.className = "day" + (k === selectedDay ? " active" : "");
      b.innerHTML = `<span class="dow"></span><span class="dnum"></span><span class="mon"></span>`;
      b.querySelector(".dow").textContent = fmtDow.format(d);
      b.querySelector(".dnum").textContent = fmtDay.format(d);
      b.querySelector(".mon").textContent = fmtMon.format(d);
      b.addEventListener("click", () => { selectedDay = k; renderDays(); });
      box.appendChild(b);
    }
    renderSlots();
  }

  function renderSlots() {
    const box = $("#slots");
    box.innerHTML = "";
    for (const { iso, d } of byDay.get(selectedDay) || []) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "slot";
      b.textContent = fmtTime.format(d);
      b.addEventListener("click", () => choose(b, iso, d));
      box.appendChild(b);
    }
  }

  function showSelected() {
    const { d } = chosen;
    const end = new Date(d.getTime() + duration * 60000);
    const how = typeLabel ? ` · ${typeLabel}` : "";
    $("#selectedText").textContent =
      `${fmtFull.format(d)} · ${fmtTime.format(d)}–${fmtTime.format(end)} (${duration} min)${how}`;
  }

  function choose(btn, iso, d) {
    document.querySelectorAll(".slot").forEach((s) => s.classList.toggle("active", s === btn));
    chosen = { iso, d };
    $("#startInput").value = iso;
    $("#durationInput").value = duration;
    showSelected();
    $("#formCard").classList.remove("hidden");
    $("#formCard").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  $("#bookForm").addEventListener("submit", () => {
    const btn = $("#submitBtn");
    btn.disabled = true;
    btn.textContent = "Sending…";
  });
  window.addEventListener("pageshow", () => {
    const btn = $("#submitBtn");
    btn.disabled = false;
    btn.textContent = "Request meeting";
  });

  load();
})();
