// Draws the dashboard from the JSON the page embeds (app/dashboard_metrics.py).
// Every metric keeps its own chart, in place: cards are always open, rows open
// where they are. Nothing here redraws a chart somewhere else on the page.
(function () {
  const root = document.getElementById("dash");
  const host = document.getElementById("dash-metrics");
  const source = document.getElementById("dashboard-data");
  if (!root || !host || !source) return;

  let data = JSON.parse(source.textContent);
  let range = 30;
  let editing = false;
  const open = new Set();
  const phone = window.matchMedia("(max-width: 720px)");

  const NO_PATH = "M0 0";
  const CHEVRON = '<svg class="dash-chevron" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"></path></svg>';
  const ARROWS = { below: "M12 5v14M5 12l7 7 7-7", above: "M12 19V5M5 12l7-7 7 7" };

  // ---- Dates and numbers -------------------------------------------------
  function dayAt(offsetFromToday) {
    const d = new Date(data.as_of + "T12:00:00");
    d.setDate(d.getDate() - offsetFromToday);
    return d;
  }

  function shortDate(d) {
    const options = { month: "short", day: "numeric" };
    // "Dec 3" in January is plainly last month; "Jan 15" a year ago is not.
    if (dayAt(0) - d > 300 * 86400000) options.year = "numeric";
    return d.toLocaleDateString([], options);
  }

  function clock(totalSeconds) {
    const total = Math.round(totalSeconds);
    const pad = (n) => String(n).padStart(2, "0");
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
  }

  function format(m, value) {
    if (value === 0 && m.format === "number") return "0";
    if (m.format === "clock") return clock(value);
    if (m.format === "minutes" || m.format === "hours") {
      const minutes = Math.round(m.format === "hours" ? value * 60 : value);
      return minutes < 60 ? `${minutes}m` : `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
    }
    return value.toLocaleString([], { minimumFractionDigits: m.decimals, maximumFractionDigits: m.decimals });
  }

  const withUnit = (m, value) => format(m, value) + (m.unit ? (m.unit === "%" ? "%" : ` ${m.unit}`) : "");

  function statusText(m) {
    if (m.status === "normal") return "In normal range";
    if (m.status === "below") return "Below normal";
    if (m.status === "above") return "Above normal";
    if (m.status === "learning") return "Learning your range";
    if (m.status !== "total") return `Last reading ${shortDate(new Date(m.last_reading + "T12:00:00"))}`;
    if (!m.value) return "None in 7 days";
    if (!m.usual) return "Past 7 days";
    const percent = Math.round((m.value / m.usual - 1) * 100);
    if (Math.abs(percent) < 5) return "Near usual";
    return `${Math.abs(percent)}% ${percent > 0 ? "above" : "below"} usual`;
  }

  // ---- Chart geometry ----------------------------------------------------
  // Everything is drawn in a 0-100 box that stretches to fit, so one shape
  // serves the small row chart and the full one.
  function shape(m) {
    const total = m.kind === "total";
    const values = m.series.slice(-range);
    let points = values.map((value, i) => ({ value, label: shortDate(dayAt(values.length - 1 - i)) }));
    if (range === 365 || (total && range === 90)) {
      points = [];
      for (let end = values.length; end >= 7; end -= 7) {
        const week = values.slice(end - 7, end).filter((v) => v !== null);
        const sum = week.reduce((a, b) => a + b, 0);
        points.unshift({
          value: week.length ? (total ? sum : sum / week.length) : null,
          label: `Week of ${shortDate(dayAt(values.length - end + 6))}`,
        });
      }
    }
    const real = points.filter((p) => p.value !== null).map((p) => p.value);
    const min = real.length ? Math.min(...real) : 0;
    const max = real.length ? Math.max(...real) : 0;
    if (!real.length || (total && max === 0)) return { points, blank: true };

    const banded = m.low !== null;
    let bottom = total ? 0 : min;
    let top = max;
    if (banded) {
      const room = (m.high - m.low) * 0.45;
      bottom = Math.min(bottom, m.low - room);
      top = Math.max(top, m.high + room);
    }
    if (!total) {
      const pad = (top - bottom) * 0.06 || Math.abs(top) * 0.02 || 1;
      bottom -= pad;
      top += pad;
    }
    const n = points.length;
    const x = (i) => ((i + 0.5) / n) * 100;
    const y = (v) => ((top - v) / (top - bottom)) * 100;

    let line = "", bars = "", now = "", last = -1, drawing = false;
    points.forEach((p, i) => {
      if (total) {
        if (!p.value) return;
        const width = (100 / n) * (n < 10 ? 0.5 : 0.66);
        const bar = `M${(x(i) - width / 2).toFixed(2)} 100V${y(p.value).toFixed(2)}h${width.toFixed(2)}V100z`;
        if (i === n - 1) now = bar;
        else bars += bar;
      } else if (p.value === null) {
        // A day without a reading breaks an average. Occasional readings
        // (weight, VO2 max) are joined, since gaps are normal for them.
        if (m.kind === "average") drawing = false;
      } else {
        line += `${drawing ? "L" : "M"}${x(i).toFixed(2)} ${y(p.value).toFixed(2)}${drawing ? "" : "h0"}`;
        drawing = true;
        last = i;
      }
    });
    return { points, blank: false, total, banded, min, max, x, y, line, bars, now, last };
  }

  function marks(m, s) {
    if (s.blank) return "";
    const band = s.banded ? `<rect class="dash-band" x="0" width="100" y="${s.y(m.high).toFixed(2)}" height="${(s.y(m.low) - s.y(m.high)).toFixed(2)}"></rect>` : "";
    return `${band}<path class="dash-bars" d="${s.bars || NO_PATH}"></path><path class="dash-bar-now" d="${s.now || NO_PATH}"></path><path class="dash-line" d="${s.line || NO_PATH}"></path>`;
  }

  const spark = (m, s) => `<svg class="dash-spark" aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">${marks(m, s)}</svg>`;

  function chart(m, s, height) {
    if (s.blank) {
      return `<div class="dash-no-chart">${m.kind === "total" ? "Nothing recorded in this range." : "No readings in this range."}</div>`;
    }
    const upper = s.banded ? m.high : s.max;
    const lower = s.banded ? m.low : s.total ? 0 : s.min;
    const labels = [format(m, upper)];
    if (lower !== upper) labels.push(format(m, lower));
    // Labels on a thin band would overlap, so push them apart to 16px.
    const nudge = Math.max(0, (16 - ((s.y(lower) - s.y(upper)) / 100) * height) / 2);
    const gutter = Math.max(30, Math.max(...labels.map((l) => l.length)) * 7.4);
    const scale = labels.map((label, i) => `<span style="top: calc(${s.y(i ? lower : upper).toFixed(2)}% ${i ? "+" : "-"} ${labels.length > 1 ? nudge.toFixed(1) : 0}px)">${label}</span>`).join("");
    const ticks = range === 7
      ? s.points.map((_, i) => dayAt(6 - i).toLocaleDateString([], { weekday: "short" }))
      : [shortDate(dayAt(range - 1)), shortDate(dayAt(Math.floor(range / 2))), "Today"];
    const summary = `${m.name}, last ${range} days. Now ${withUnit(m, m.value)}. Low ${withUnit(m, s.min)}, high ${withUnit(m, s.max)}. ${statusText(m)}.`;
    const dot = s.last >= 0 ? `<span class="dash-dot" style="left: ${s.x(s.last).toFixed(2)}%; top: ${s.y(s.points[s.last].value).toFixed(2)}%"></span>` : "";
    return `<div class="dash-chart">
      <div class="dash-plot-row" style="height: ${height}px">
        <div class="dash-plot" data-plot="${m.id}"><svg role="img" aria-label="${escapeHtml(summary)}" viewBox="0 0 100 100" preserveAspectRatio="none">${marks(m, s)}</svg>${dot}</div>
        <div class="dash-scale" style="width: ${gutter}px">${scale}</div>
      </div>
      <div class="dash-ticks${range === 7 ? " is-daily" : ""}" style="margin-right: ${gutter + 8}px">${ticks.map((t) => `<span>${t}</span>`).join("")}</div>
    </div>`;
  }

  // ---- Pieces ------------------------------------------------------------
  function value(m, compact) {
    // Rows are narrow, and "ml/kg/min" is wider than the number it describes.
    const unit = compact && m.unit.length > 4 ? "" : m.unit;
    return `<span class="dash-value">${format(m, m.value)}${unit ? `<span class="dash-unit">${unit}</span>` : ""}</span>`;
  }

  function status(m, chip) {
    if (!chip) return `<span class="dash-status">${statusText(m)}</span>`;
    return `<span class="dash-status dash-chip${m.good ? "" : " is-warning"}"><svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="${ARROWS[m.status]}"></path></svg>${statusText(m)}</span>`;
  }

  function pinButton(m) {
    if (!editing) return "";
    const action = data.pins.includes(m.id) ? "Unpin" : "Pin";
    return `<button type="button" class="dash-button pin-button" data-pin="${m.id}" aria-label="${action} ${m.name}">${action}</button>`;
  }

  function card(m) {
    return `<article class="dash-card${m.alert && !m.good ? " is-warning" : ""}">
      <div class="dash-card-top"><div><h3>${m.name}</h3>${value(m)}</div><div>${status(m, m.alert)}${pinButton(m)}</div></div>
      ${chart(m, shape(m), phone.matches ? 96 : 120)}
    </article>`;
  }

  function facts(m, s) {
    const items = s.blank ? [] : [`Low ${withUnit(m, s.min)}`, `High ${withUnit(m, s.max)}`];
    if (m.low !== null) items.push(`Normal ${format(m, m.low)} to ${withUnit(m, m.high)}`);
    if (m.usual) items.push(`Usual week ${withUnit(m, m.usual)}`);
    if (m.kind === "reading" && m.status !== "latest") items.push(`Last reading ${shortDate(new Date(m.last_reading + "T12:00:00"))}`);
    return `<div class="dash-facts">${items.map((i) => `<span>${i}</span>`).join("")}</div>`;
  }

  const detail = (m, s) => chart(m, s, 150) + facts(m, s);

  function row(m) {
    const s = shape(m);
    const isOpen = open.has(m.id);
    return `<div class="dash-row">
      <div class="dash-row-line">
        <button type="button" class="dash-row-toggle" data-toggle="${m.id}" aria-expanded="${isOpen}" aria-controls="detail-${m.id}">
          <span class="dash-row-name">${m.name}${status(m)}</span>${spark(m, s)}${value(m, true)}${CHEVRON}
        </button>${pinButton(m)}
      </div>
      <div class="dash-row-detail" id="detail-${m.id}"${isOpen ? "" : " hidden"}>${isOpen ? detail(m, s) : ""}</div>
    </div>`;
  }

  function race(m) {
    const s = shape(m);
    const readings = m.series.slice(-range).filter((v) => v !== null);
    let change = statusText(m);
    if (readings.length > 1) {
      const seconds = Math.round(readings[0] - readings[readings.length - 1]);
      const size = Math.abs(seconds);
      const amount = size < 60 ? `${size}s` : `${Math.floor(size / 60)}m ${size % 60}s`;
      change = seconds ? `${amount} ${seconds > 0 ? "faster" : "slower"} in ${range === 365 ? "a year" : `${range} days`}` : "No change";
    }
    return `<div class="dash-race"><div><h3>${m.name}</h3>${value(m)}</div>${spark(m, s)}<span class="dash-status">${change}</span></div>`;
  }

  function group(title, name, pins) {
    const rows = data.metrics.filter((m) => m.group === name && !m.alert && !pins.includes(m.id));
    const empty = data.empty.filter((m) => m.group === name).map((m) => m.name);
    if (!rows.length && !empty.length) return "";
    return `<section class="dash-section"><div class="dash-heading"><h2>${title}</h2></div>
      ${rows.length ? `<div class="dash-rows">${rows.map(row).join("")}</div>` : ""}
      ${empty.length ? `<p class="dash-note">No readings in the past year: ${empty.join(", ")}.</p>` : ""}
    </section>`;
  }

  // ---- Page --------------------------------------------------------------
  function intro(alerts) {
    const recovery = data.metrics.filter((m) => m.group === "recovery");
    const normal = recovery.filter((m) => m.status === "normal").length;
    let title, note;
    if (alerts.length > 2) title = `${alerts.length} recovery metrics are outside your normal range this week`;
    else if (alerts.length) {
      title = alerts.map((m) => `${m.name} is ${m.status === "below" ? "low" : "high"}`).join(" and ") + " for you this week";
      // Mid-sentence names go lower case, except HRV and brand names.
      title = title.replace(/ and (Stress|Sleep|Respiration|Blood|Resting)/, (_, word) => ` and ${word.toLowerCase()}`);
    } else if (normal) title = "Your recovery looks normal this week";
    else title = data.metrics.length ? "Your week so far" : "Your charts will appear after your first sync";

    if (alerts.length && normal) note = `Your other ${normal === 1 ? "recovery metric is" : `${normal} recovery metrics are`} in the normal range.`;
    else if (normal) note = normal === 1 ? "1 recovery metric is in your normal range." : `All ${normal} recovery metrics with recent readings are in your normal range.`;
    else if (!alerts.length && recovery.length) note = "Normal ranges appear after a few weeks of readings.";

    const hasBand = data.metrics.some((m) => m.low !== null);
    const span = alerts.length === 0 ? " span-3" : alerts.length === 1 ? " span-2" : "";
    return `<div class="dash-intro${span}"><h1>${title}</h1><div class="dash-intro-notes">${note ? `<span>${note}</span>` : ""}${hasBand ? '<span class="dash-key">Your normal range, last 60 days</span>' : ""}</div></div>`;
  }

  function render() {
    const byId = new Map(data.metrics.map((m) => [m.id, m]));
    const alerts = data.metrics.filter((m) => m.alert);
    const pinned = data.pins.map((id) => byId.get(id)).filter((m) => m && !m.alert);
    const races = data.metrics.filter((m) => m.group === "race");
    const recovery = group("Recovery", "recovery", data.pins);
    const training = group("Training and body", "training", data.pins);

    root.classList.toggle("is-editing", editing);
    host.innerHTML = `
      <section class="dash-grid" aria-label="This week">${intro(alerts)}${alerts.map(card).join("")}</section>
      ${!data.metrics.length ? "" : `<section class="dash-section" aria-labelledby="dash-pinned">
        <div class="dash-heading"><h2 id="dash-pinned">Pinned</h2><button type="button" class="dash-button" data-edit-pins></button></div>
        ${pinned.length
          ? phone.matches ? `<div class="dash-rows">${pinned.map(row).join("")}</div>` : `<div class="dash-grid${pinned.length === 2 || pinned.length === 4 ? " is-pairs" : ""}">${pinned.map(card).join("")}</div>`
          : '<p class="dash-note">Nothing pinned here. Choose Edit pins, then Pin, to keep a metric at the top.</p>'}
        <p class="dash-note">Lines and big numbers are 7-day averages, except weight and VO2 max, which show actual readings. Bars are ${range > 30 ? "weekly" : "daily"} totals, and their big number is the past 7 days.</p>
      </section>`}
      ${recovery || training ? `<div class="dash-columns">${recovery}${training}</div>` : ""}
      ${races.length ? `<section class="dash-section"><div class="dash-heading"><h2>Race predictions</h2></div><div class="dash-races">${races.map(race).join("")}</div></section>` : ""}`;

    root.querySelectorAll("[data-edit-pins]").forEach((button) => {
      button.textContent = editing ? "Done" : "Edit pins";
      button.setAttribute("aria-pressed", String(editing));
    });
  }

  // Keep the keyboard where it was when a click rebuilds the page under it.
  function renderKeepingFocus(selector) {
    render();
    const target = [...root.querySelectorAll(selector)].find((el) => el.offsetParent !== null);
    if (target) target.focus({ preventScroll: true });
  }

  async function savePins(previous) {
    try {
      const res = await fetch("/settings/dashboard-pins", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: `pins=${encodeURIComponent(data.pins.join(","))}`,
      });
      if (!res.ok || res.redirected) throw new Error(`status ${res.status}`);
    } catch (err) {
      console.error("Failed to save pins:", err);
      data.pins = previous;
      render();
      window.alert("Couldn't save your pins. Try again in a moment.");
    }
  }

  root.addEventListener("click", (evt) => {
    const button = evt.target.closest("button");
    if (!button) return;

    if (button.dataset.days) {
      range = Number(button.dataset.days);
      button.parentElement.querySelectorAll(".range-btn").forEach((b) => {
        b.classList.toggle("is-active", b === button);
        b.setAttribute("aria-pressed", String(b === button));
      });
      render();
    } else if (button.hasAttribute("data-edit-pins")) {
      editing = !editing;
      renderKeepingFocus("[data-edit-pins]");
    } else if (button.dataset.toggle) {
      const id = button.dataset.toggle;
      const m = data.metrics.find((metric) => metric.id === id);
      const panel = document.getElementById(`detail-${id}`);
      const opening = !open.has(id);
      if (opening) open.add(id);
      else open.delete(id);
      button.setAttribute("aria-expanded", String(opening));
      panel.innerHTML = opening ? detail(m, shape(m)) : "";
      panel.hidden = !opening;
    } else if (button.dataset.pin) {
      const id = button.dataset.pin;
      const previous = data.pins;
      data.pins = previous.includes(id) ? previous.filter((p) => p !== id) : [...previous, id];
      renderKeepingFocus(`[data-pin="${id}"]`);
      savePins(previous);
    }
  });

  // ---- Reading a value off a chart ---------------------------------------
  function clearCursor(except) {
    host.querySelectorAll(".dash-plot").forEach((plot) => {
      if (plot !== except) plot.querySelectorAll(".dash-cursor, .dash-tip").forEach((el) => el.remove());
    });
  }

  function showCursor(evt) {
    const plot = evt.target.closest(".dash-plot");
    clearCursor(plot);
    if (!plot) return;
    const m = data.metrics.find((metric) => metric.id === plot.dataset.plot);
    const { points } = shape(m);
    const box = plot.getBoundingClientRect();
    const i = Math.max(0, Math.min(points.length - 1, Math.floor(((evt.clientX - box.left) / box.width) * points.length)));
    const at = ((i + 0.5) / points.length) * 100;
    let cursor = plot.querySelector(".dash-cursor");
    let tip = plot.querySelector(".dash-tip");
    if (!cursor) {
      cursor = plot.appendChild(Object.assign(document.createElement("span"), { className: "dash-cursor" }));
      tip = plot.appendChild(Object.assign(document.createElement("span"), { className: "dash-tip" }));
    }
    const reading = points[i].value;
    cursor.style.left = tip.style.left = `${at}%`;
    tip.style.transform = `translateX(-${at}%)`;
    tip.textContent = `${points[i].label}: ${reading === null ? "no reading" : m.kind === "total" && !reading ? "none" : withUnit(m, reading)}`;
  }

  host.addEventListener("pointermove", showCursor);
  host.addEventListener("pointerdown", showCursor);
  host.addEventListener("pointerleave", () => clearCursor());
  phone.addEventListener("change", render);

  render();

  // The server's clock is usually UTC, so on a US evening its "today" is
  // already tomorrow. Ask again with the date on the athlete's own clock.
  const now = new Date();
  const localDate = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  if (localDate !== data.as_of) {
    fetch(`/api/dashboard-metrics?as_of=${localDate}`)
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`status ${res.status}`))))
      .then((fresh) => {
        data = { ...fresh, pins: data.pins };
        render();
      })
      .catch((err) => console.error("Failed to load metrics for the local date:", err));
  }
})();
