(() => {
  const $ = (s) => document.querySelector(s);
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const fmtDow = new Intl.DateTimeFormat("he-IL", { weekday: "short", timeZone: tz });
  const fmtDay = new Intl.DateTimeFormat("he-IL", { day: "numeric", timeZone: tz });
  const fmtMon = new Intl.DateTimeFormat("he-IL", { month: "short", timeZone: tz });
  const fmtTime = new Intl.DateTimeFormat("he-IL", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: tz });
  const fmtFull = new Intl.DateTimeFormat("he-IL", { weekday: "long", day: "numeric", month: "long", timeZone: tz });
  const dayKey = new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: tz });

  let duration = Number($("#durations .chip.active")?.dataset.duration || 30);
  let byDay = new Map();
  let selectedDay = null;

  $("#tzInput").value = tz;
  $("#tzNote").textContent = `השעות מוצגות לפי אזור הזמן שלך (${tz}).`;

  document.querySelectorAll("#durations .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll("#durations .chip").forEach((c) => {
        c.classList.toggle("active", c === chip);
        c.setAttribute("aria-checked", c === chip ? "true" : "false");
      });
      duration = Number(chip.dataset.duration);
      load();
    });
  });

  async function load() {
    $("#days").innerHTML = '<p class="muted">טוען מועדים פנויים…</p>';
    $("#slots").innerHTML = "";
    $("#formCard").classList.add("hidden");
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
      $("#days").innerHTML = '<p class="muted">לא הצלחנו לטעון את היומן כרגע. נסו לרענן בעוד כמה דקות.</p>';
    }
  }

  function renderDays() {
    const box = $("#days");
    box.innerHTML = "";
    if (!byDay.size) {
      box.innerHTML = '<p class="muted">אין כרגע מועדים פנויים. נסו משך פגישה אחר או חזרו בהמשך.</p>';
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

  function choose(btn, iso, d) {
    document.querySelectorAll(".slot").forEach((s) => s.classList.toggle("active", s === btn));
    $("#startInput").value = iso;
    $("#durationInput").value = duration;
    const end = new Date(d.getTime() + duration * 60000);
    $("#selectedText").textContent = `${fmtFull.format(d)} · ${fmtTime.format(d)}–${fmtTime.format(end)} (${duration} דק׳)`;
    $("#formCard").classList.remove("hidden");
    $("#formCard").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  $("#bookForm").addEventListener("submit", () => {
    const btn = $("#submitBtn");
    btn.disabled = true;
    btn.textContent = "שולח…";
  });

  load();
})();
