(() => {
  const metaEl = document.getElementById("genesis-meta");
  const chainEl = document.getElementById("chain-status");
  const scrubber = document.getElementById("scrubber");
  const tickLabel = document.getElementById("tick-label");
  const eventDetail = document.getElementById("event-detail");
  const canvas = document.getElementById("ask-chart");
  const ctx = canvas.getContext("2d");

  let events = [];
  let currentIdx = 0;
  let timer = null;

  async function sha256Hex(text) {
    const data = new TextEncoder().encode(text);
    const digest = await crypto.subtle.digest("SHA-256", data);
    return Array.from(new Uint8Array(digest))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  }

  async function verifyHashChain(items) {
    let prevHash = "0".repeat(64);
    for (let i = 0; i < items.length; i++) {
      const ev = items[i];
      if (ev.prev_hash !== prevHash) {
        return { ok: false, at: i };
      }
      if (ev.event_hash) {
        const clone = { ...ev };
        delete clone.event_hash;
        const sortObj = (o) =>
          o && typeof o === "object" && !Array.isArray(o)
            ? Object.keys(o)
                .sort()
                .reduce((acc, k) => {
                  acc[k] = sortObj(o[k]);
                  return acc;
                }, {})
            : o;
        const payload = JSON.stringify(sortObj(clone));
        const expected = await sha256Hex(payload);
        if (ev.event_hash !== expected) {
          return { ok: false, at: i };
        }
        prevHash = ev.event_hash;
      }
    }
    return { ok: true, count: items.length };
  }

  function drawChart(uptoIdx) {
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    if (!events.length) return;

    const slice = events.slice(0, uptoIdx + 1);
    const metrics = slice.map((e) => {
      const ask = e.homeostasis_shadow || {};
      return {
        a: Number(ask.a_stress ?? 0.0),
        s: Number(ask.satya_trust ?? 0.0),
        k: Number(ask.kaizen_drive ?? 0.0),
      };
    });

    const series = [
      { key: "a", color: "#f85149", label: "A" },
      { key: "s", color: "#3fb950", label: "S" },
      { key: "k", color: "#58a6ff", label: "K" },
    ];

    const stepX = events.length > 1 ? (w - 40) / (events.length - 1) : 0;

    series.forEach((s) => {
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      metrics.forEach((m, idx) => {
        const x = 20 + idx * stepX;
        const y = h - 20 - Math.max(0, Math.min(1, m[s.key])) * (h - 40);
        if (idx === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    });
  }

  function renderTick(idx) {
    if (!events.length) return;
    currentIdx = Math.max(0, Math.min(idx, events.length - 1));
    scrubber.value = String(currentIdx);
    tickLabel.textContent = `Tick: ${currentIdx + 1} / ${events.length}`;
    eventDetail.textContent = JSON.stringify(events[currentIdx], null, 2);
    drawChart(currentIdx);
  }

  async function init() {
    try {
      const runRes = await fetch("../public_telemetry/run.json");
      if (runRes.ok) {
        const run = await runRes.json();
        metaEl.textContent = `Genesis ${run.genesis_date || "2026-12-19"} | Day ${run.day_n ?? 1} | sha=${run.git_sha || "n/a"}`;
      } else {
        metaEl.textContent = "run.json not found";
      }
    } catch {
      metaEl.textContent = "Failed to load run.json";
    }

    try {
      const evRes = await fetch("../public_telemetry/events.jsonl");
      if (!evRes.ok) throw new Error("events.jsonl not found");
      const text = await evRes.text();
      events = text
        .split("\n")
        .map((l) => l.trim())
        .filter(Boolean)
        .map((l) => JSON.parse(l));

      scrubber.max = String(Math.max(0, events.length - 1));
      const check = await verifyHashChain(events);
      if (check.ok) {
        chainEl.textContent = `Hash Chain: Verified (${events.length} events)`;
        chainEl.className = "badge ok";
      } else {
        chainEl.textContent = `Hash Chain: Mismatch at #${check.at}`;
        chainEl.className = "badge err";
      }
      renderTick(0);
    } catch (err) {
      chainEl.textContent = "Hash Chain: Unavailable";
      chainEl.className = "badge err";
      eventDetail.textContent = String(err);
    }
  }

  document.getElementById("btn-play").addEventListener("click", () => {
    if (timer || !events.length) return;
    timer = setInterval(() => {
      if (currentIdx >= events.length - 1) {
        clearInterval(timer);
        timer = null;
        return;
      }
      renderTick(currentIdx + 1);
    }, 250);
  });

  document.getElementById("btn-pause").addEventListener("click", () => {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  });

  scrubber.addEventListener("input", (e) => {
    renderTick(Number(e.target.value));
  });

  init();
})();
