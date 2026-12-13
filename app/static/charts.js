/* Графики на SVG без внешних библиотек: линия с перекрестием и столбцы с подсказками. */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];

  function make(name, attrs, parent) {
    const node = document.createElementNS(NS, name);
    for (const key in attrs) node.setAttribute(key, attrs[key]);
    if (parent) parent.appendChild(node);
    return node;
  }

  function fmt(value, digits) {
    return new Intl.NumberFormat("ru-RU", { maximumFractionDigits: digits || 0, minimumFractionDigits: digits || 0 }).format(value);
  }

  function plural(n, forms) {
    n = Math.abs(Math.round(n));
    if (n % 10 === 1 && n % 100 !== 11) return forms[0];
    if (n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14)) return forms[1];
    return forms[2];
  }

  function withUnit(value, d) {
    const text = fmt(value, d.digits);
    if (d.unit) return text + " " + plural(value, d.unit);
    return text + (d.suffix || "");
  }

  function parseUtc(iso) {
    return new Date(iso + "Z");
  }

  function dayLabel(date) {
    return date.getDate() + " " + MONTHS[date.getMonth()];
  }

  function timeLabel(date) {
    return String(date.getHours()).padStart(2, "0") + ":" + String(date.getMinutes()).padStart(2, "0");
  }

  function ticks(max) {
    if (max <= 0) return [0, 1];
    const raw = max / 4;
    const power = Math.pow(10, Math.floor(Math.log10(raw)));
    const n = raw / power;
    let step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * power;
    if (Number.isInteger(max) && step < 1) step = 1;
    const out = [];
    for (let v = 0; v < max + step - 1e-9; v += step) out.push(+v.toFixed(6));
    return out;
  }

  function tooltip(box) {
    const tip = document.createElement("div");
    tip.className = "c-tip";
    tip.hidden = true;
    const value = document.createElement("b");
    const label = document.createElement("span");
    tip.append(value, label);
    box.appendChild(tip);
    return {
      show(x, y, v, l) {
        value.textContent = v;
        label.textContent = l;
        tip.hidden = false;
        const half = tip.offsetWidth / 2;
        tip.style.left = Math.min(Math.max(x, half), box.clientWidth - half) + "px";
        tip.style.top = y + "px";
      },
      hide() { tip.hidden = true; }
    };
  }

  function line(box, d) {
    const values = d.values || [];
    const n = values.length;
    if (!n) return;
    const compact = !!d.compact;
    const W = box.clientWidth;
    const H = box.clientHeight || (compact ? 46 : 260);
    const m = compact ? { t: 6, r: 6, b: 6, l: 6 } : { t: 12, r: 12, b: 30, l: 40 };
    const max = Math.max.apply(null, values.concat([0]));
    const yt = compact ? [0, Math.max(max, 1)] : ticks(max);
    const top = yt[yt.length - 1] || 1;
    const x = (i) => m.l + (n === 1 ? (W - m.l - m.r) / 2 : (i * (W - m.l - m.r)) / (n - 1));
    const y = (v) => m.t + (H - m.t - m.b) * (1 - v / top);

    const svg = make("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": d.title || "" }, box);
    const dates = d.labels ? d.labels.map(parseUtc) : null;

    if (!compact) {
      yt.forEach((v) => {
        make("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: v === 0 ? "c-axis" : "c-grid" }, svg);
        make("text", { x: m.l - 8, y: y(v) + 4, "text-anchor": "end", class: "c-tick" }, svg).textContent = fmt(v);
      });
      if (dates) {
        const count = Math.max(2, Math.min(7, Math.floor((W - m.l - m.r) / 110)));
        const sameDay = dates[0].toDateString() === dates[n - 1].toDateString() || d.hours < 6 && n <= 36;
        for (let k = 0; k < count; k++) {
          const i = Math.round((k * (n - 1)) / (count - 1));
          const date = dates[i];
          const anchor = k === 0 ? "start" : k === count - 1 ? "end" : "middle";
          const text = sameDay ? timeLabel(date) : d.hours < 6 ? dayLabel(date) + ", " + timeLabel(date) : dayLabel(date);
          make("text", { x: x(i), y: H - 8, "text-anchor": anchor, class: "c-tick" }, svg).textContent = text;
        }
      }
    }

    const pts = values.map((v, i) => [x(i), y(v)]);
    const path = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + "," + p[1].toFixed(1)).join("");
    make("path", { d: `${path}L${pts[n - 1][0]},${y(0)}L${pts[0][0]},${y(0)}Z`, class: "c-area" }, svg);
    make("path", { d: path, class: "c-line" }, svg);
    make("circle", { cx: pts[n - 1][0], cy: pts[n - 1][1], r: 4, class: "c-dot" }, svg);

    const cross = make("line", { y1: m.t, y2: H - m.b, class: "c-cross", visibility: "hidden" }, svg);
    const dot = make("circle", { r: 4, class: "c-dot", visibility: "hidden" }, svg);
    const tip = tooltip(box);
    let current = -1;

    function label(i) {
      if (dates) {
        const start = dates[i];
        const end = new Date(start.getTime() + (d.hours || 1) * 3600e3);
        const text = d.hours >= 24 ? dayLabel(start) : dayLabel(start) + ", " + timeLabel(start) + "–" + timeLabel(end);
        return i === n - 1 ? text + ", интервал ещё идёт" : text;
      }
      const ago = (n - 1 - i) * (d.windowHours || 1);
      return ago === 0 ? `последние ${d.windowHours} ч` : `${ago + d.windowHours}–${ago} ч назад`;
    }

    function show(i) {
      current = i;
      cross.setAttribute("x1", pts[i][0]);
      cross.setAttribute("x2", pts[i][0]);
      dot.setAttribute("cx", pts[i][0]);
      dot.setAttribute("cy", pts[i][1]);
      cross.setAttribute("visibility", "visible");
      dot.setAttribute("visibility", "visible");
      tip.show(pts[i][0], pts[i][1], withUnit(values[i], d), label(i));
    }

    function hide() {
      cross.setAttribute("visibility", "hidden");
      dot.setAttribute("visibility", "hidden");
      tip.hide();
    }

    const hit = make("rect", { x: 0, y: 0, width: W, height: H, class: "c-hit" }, svg);
    hit.addEventListener("pointermove", (e) => {
      const rect = svg.getBoundingClientRect();
      const px = e.clientX - rect.left;
      const i = n === 1 ? 0 : Math.round(((px - m.l) / (W - m.l - m.r)) * (n - 1));
      show(Math.max(0, Math.min(n - 1, i)));
    });
    hit.addEventListener("pointerleave", hide);
    box.onfocus = () => show(current >= 0 ? current : n - 1);
    box.onblur = hide;
    box.onkeydown = (e) => {
      if (e.key === "ArrowLeft") { show(Math.max(0, current - 1)); e.preventDefault(); }
      if (e.key === "ArrowRight") { show(Math.min(n - 1, current + 1)); e.preventDefault(); }
    };
  }

  function columns(box, d) {
    const values = d.values || [];
    const n = values.length;
    if (!n) return;
    const W = box.clientWidth;
    const H = box.clientHeight || 220;
    const m = { t: 22, r: 4, b: 28, l: 40 };
    const max = Math.max.apply(null, values.concat([0]));
    const yt = ticks(max);
    const top = yt[yt.length - 1] || 1;
    const band = (W - m.l - m.r) / n;
    const bw = Math.min(24, band * 0.62);
    const y = (v) => m.t + (H - m.t - m.b) * (1 - v / top);
    const svg = make("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": d.title || "" }, box);

    yt.forEach((v) => {
      make("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: v === 0 ? "c-axis" : "c-grid" }, svg);
      make("text", { x: m.l - 8, y: y(v) + 4, "text-anchor": "end", class: "c-tick" }, svg).textContent = fmt(v, v % 1 ? 1 : 0);
    });

    const tip = tooltip(box);
    const bars = [];
    const maxIndex = values.indexOf(max);
    values.forEach((v, i) => {
      const cx = m.l + band * i + band / 2;
      const h = Math.max(0, y(0) - y(v));
      const r = Math.min(4, h, bw / 2);
      const x0 = cx - bw / 2;
      const yTop = y(0) - h;
      const shape = h > 0
        ? `M${x0},${y(0)}V${yTop + r}Q${x0},${yTop} ${x0 + r},${yTop}H${x0 + bw - r}Q${x0 + bw},${yTop} ${x0 + bw},${yTop + r}V${y(0)}Z`
        : "";
      bars.push(make("path", { d: shape, class: "c-bar" }, svg));
      if (i % 3 === 0) {
        make("text", { x: cx, y: H - 8, "text-anchor": "middle", class: "c-tick" }, svg).textContent = d.labels[i];
      }
      if (i === maxIndex && max > 0) {
        make("text", { x: cx, y: yTop - 6, "text-anchor": "middle", class: "c-label" }, svg).textContent = fmt(v, d.digits);
      }
      const hit = make("rect", { x: cx - band / 2, y: m.t, width: band, height: H - m.t - m.b, class: "c-hit" }, svg);
      hit.addEventListener("pointerenter", () => {
        bars.forEach((b) => b.classList.remove("is-hover"));
        bars[i].classList.add("is-hover");
        tip.show(cx, yTop, withUnit(v, d), `${d.labels[i]}:00–${(d.labels[i] + 1) % 24}:00`);
      });
    });
    svg.addEventListener("pointerleave", () => {
      bars.forEach((b) => b.classList.remove("is-hover"));
      tip.hide();
    });

    let current = -1;
    function focusBar(i) {
      current = i;
      bars.forEach((b) => b.classList.remove("is-hover"));
      bars[i].classList.add("is-hover");
      const cx = m.l + band * i + band / 2;
      tip.show(cx, y(values[i]), withUnit(values[i], d), `${d.labels[i]}:00–${(d.labels[i] + 1) % 24}:00`);
    }
    box.onfocus = () => focusBar(current >= 0 ? current : maxIndex);
    box.onblur = () => { bars.forEach((b) => b.classList.remove("is-hover")); tip.hide(); };
    box.onkeydown = (e) => {
      if (e.key === "ArrowLeft") { focusBar(Math.max(0, current - 1)); e.preventDefault(); }
      if (e.key === "ArrowRight") { focusBar(Math.min(n - 1, current + 1)); e.preventDefault(); }
    };
  }

  function fillTable(box, d) {
    const details = box.nextElementSibling;
    if (!details || !details.classList.contains("chart-table") || !d.labels) return;
    const body = details.querySelector("tbody");
    body.textContent = "";
    for (let i = d.labels.length - 1; i >= 0; i--) {
      const date = parseUtc(d.labels[i]);
      const row = document.createElement("tr");
      const when = document.createElement("td");
      when.textContent = dayLabel(date) + (d.hours >= 24 ? "" : ", " + timeLabel(date));
      const value = document.createElement("td");
      value.className = "num";
      value.textContent = fmt(d.values[i]);
      row.append(when, value);
      body.appendChild(row);
    }
  }

  function render(box) {
    const d = JSON.parse(box.dataset.chart);
    box.querySelectorAll("svg, .c-tip").forEach((node) => node.remove());
    if (d.type === "columns") columns(box, d);
    else line(box, d);
    fillTable(box, d);
  }

  function renderAll() {
    document.querySelectorAll("[data-chart]").forEach(render);
  }

  /* Отдельный выбор источника у графика: перезагружает данные только этого графика. */
  document.addEventListener("change", async (e) => {
    const select = e.target.closest("[data-chart-source]");
    if (!select) return;
    const head = select.closest(".chart-head");
    let box = head ? head.nextElementSibling : null;
    while (box && !box.matches("[data-chart]")) box = box.nextElementSibling;
    if (!box) return;
    const url = new URL(select.dataset.endpoint, window.location.href);
    const params = JSON.parse(select.dataset.params || "{}");
    for (const key in params) url.searchParams.set(key, params[key]);
    url.searchParams.set("source", select.value);
    box.classList.add("is-loading");
    try {
      const response = await fetch(url, { cache: "no-store" });
      const data = await response.json();
      const d = JSON.parse(box.dataset.chart);
      d.values = data.values;
      if (data.labels) d.labels = data.labels;
      if (data.hours) d.hours = data.hours;
      box.dataset.chart = JSON.stringify(d);
      render(box);
    } finally {
      box.classList.remove("is-loading");
    }
  });

  let timer;
  window.addEventListener("resize", () => {
    clearTimeout(timer);
    timer = setTimeout(renderAll, 150);
  });
  document.addEventListener("DOMContentLoaded", renderAll);
})();
