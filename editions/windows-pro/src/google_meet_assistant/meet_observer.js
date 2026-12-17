(() => {
  const VERSION = 9;
  const prev = window.__openbotMeetObserver;
  if (prev && prev.active) {
    if ((prev.version || 1) >= VERSION) {
      return { status: "already_active", version: prev.version, count: prev.count || 0 };
    }
    try { prev.stop(); } catch {}
  }

  // ---- Background-tab rAF fallback & 16x16 keepalive video probe (v7) ----
  const origRAF = window.__openbotOrigRAF || window.requestAnimationFrame.bind(window);
  const origCAF = window.__openbotOrigCAF || window.cancelAnimationFrame.bind(window);
  window.__openbotOrigRAF = origRAF;
  window.__openbotOrigCAF = origCAF;

  const rafDiag = {
    nativeTicks: 0,
    interceptedCalls: 0,
    nativeFires: 0,
    fallbackFires: 0,
    lastNativeRafAt: 0,
    videoKeepalive: "probing",
    baselineOrigRafTicks: null,
    videoOrigRafTicks: null,
    videoError: null,
  };

  let rafStopped = false;
  let rafSeq = 900000000;
  const rafPending = new Map();
  let rafNativeId = null;
  let rafFallbackTimer = null;
  let lastRafFlushAt = 0;

  function flushRaf(viaNative, ts) {
    lastRafFlushAt = Date.now();
    if (viaNative) {
      rafNativeId = null;
      rafDiag.nativeTicks += 1;
      rafDiag.nativeFires += 1;
      rafDiag.lastNativeRafAt = Date.now();
      if (rafFallbackTimer !== null) {
        clearTimeout(rafFallbackTimer);
        rafFallbackTimer = null;
      }
    } else {
      rafFallbackTimer = null;
      rafDiag.fallbackFires += 1;
      if (rafNativeId !== null) {
        try { origCAF(rafNativeId); } catch {}
        rafNativeId = null;
      }
    }
    if (rafStopped || rafPending.size === 0) return;
    const batch = Array.from(rafPending.entries());
    rafPending.clear();
    const frameTs = typeof ts === "number" ? ts : (typeof performance !== "undefined" ? performance.now() : Date.now());
    for (const [, fn] of batch) {
      try { fn(frameTs); } catch {}
    }
  }

  window.requestAnimationFrame = (cb) => {
    rafDiag.interceptedCalls += 1;
    if (rafStopped) return origRAF(cb);
    if (typeof cb !== "function") return origRAF(cb);
    const id = ++rafSeq;
    rafPending.set(id, cb);
    if (rafNativeId === null) {
      try { rafNativeId = origRAF((ts) => flushRaf(true, ts)); } catch {}
    }
    if (rafFallbackTimer === null) {
      const stalled = !rafDiag.lastNativeRafAt || (Date.now() - rafDiag.lastNativeRafAt > 300);
      const delay = stalled ? 120 : 250;
      rafFallbackTimer = setTimeout(() => flushRaf(false), delay);
    }
    return id;
  };

  window.cancelAnimationFrame = (id) => {
    if (rafPending.has(id)) {
      rafPending.delete(id);
      if (rafPending.size === 0) {
        if (rafFallbackTimer !== null) {
          clearTimeout(rafFallbackTimer);
          rafFallbackTimer = null;
        }
        if (rafNativeId !== null) {
          try { origCAF(rafNativeId); } catch {}
          rafNativeId = null;
        }
      }
      return;
    }
    try { return origCAF(id); } catch {}
  };

  let keepaliveVideo = null;
  let keepaliveTimer = null;
  let keepaliveStream = null;

  function stopVideoKeepalive() {
    if (keepaliveTimer !== null) {
      clearInterval(keepaliveTimer);
      keepaliveTimer = null;
    }
    if (keepaliveStream) {
      try { keepaliveStream.getTracks().forEach((t) => t.stop()); } catch {}
      keepaliveStream = null;
    }
    if (keepaliveVideo) {
      try { keepaliveVideo.pause(); } catch {}
      try { keepaliveVideo.srcObject = null; } catch {}
      try { keepaliveVideo.remove(); } catch {}
      keepaliveVideo = null;
    }
    try {
      for (const el of Array.from(document.querySelectorAll('video[data-openbot-keepalive="1"]'))) {
        try { el.pause(); el.srcObject = null; el.remove(); } catch {}
      }
    } catch {}
  }

  function measureOrigRaf(ms) {
    return new Promise((resolve) => {
      let ticks = 0;
      let active = true;
      let mid = null;
      const step = () => {
        if (!active || rafStopped) return;
        ticks += 1;
        try { mid = origRAF(step); } catch {}
      };
      try { mid = origRAF(step); } catch {}
      setTimeout(() => {
        active = false;
        if (mid !== null) {
          try { origCAF(mid); } catch {}
        }
        resolve(ticks);
      }, ms);
    });
  }

  (async () => {
    try {
      const baseline = await measureOrigRaf(1200);
      if (rafStopped) return;
      rafDiag.baselineOrigRafTicks = baseline;
      if (baseline > 3) {
        rafDiag.videoKeepalive = "not_needed";
        return;
      }
      const c = document.createElement("canvas");
      c.width = 16;
      c.height = 16;
      const ctx = c.getContext("2d");
      let flip = false;
      const draw = () => {
        if (!ctx || rafStopped) return;
        flip = !flip;
        ctx.fillStyle = flip ? "#010101" : "#020202";
        ctx.fillRect(0, 0, 16, 16);
        ctx.fillStyle = flip ? "#ffffff" : "#00ff00";
        ctx.fillRect(0, 0, 1, 1);
      };
      draw();
      keepaliveTimer = setInterval(draw, 400);
      keepaliveStream = c.captureStream(2);
      keepaliveVideo = document.createElement("video");
      keepaliveVideo.muted = true;
      keepaliveVideo.autoplay = true;
      keepaliveVideo.playsInline = true;
      keepaliveVideo.setAttribute("data-openbot-keepalive", "1");
      keepaliveVideo.style.cssText = "position:fixed;right:0;bottom:0;width:16px;height:16px;opacity:0.01;pointer-events:none;z-index:-1;";
      keepaliveVideo.srcObject = keepaliveStream;
      (document.body || document.documentElement).appendChild(keepaliveVideo);
      try { await keepaliveVideo.play(); } catch (pe) { rafDiag.videoError = String(pe); }
      const after = await measureOrigRaf(1200);
      if (rafStopped) {
        stopVideoKeepalive();
        return;
      }
      rafDiag.videoOrigRafTicks = after;
      if (after >= 6) {
        rafDiag.videoKeepalive = "active";
      } else {
        stopVideoKeepalive();
        rafDiag.videoKeepalive = "ineffective_removed";
      }
    } catch (e) {
      rafDiag.videoError = String(e);
      stopVideoKeepalive();
      rafDiag.videoKeepalive = "error_removed";
    }
  })();

  const BRIDGE_URL = "http://127.0.0.1:18765/caption";
  const STORAGE_KEY = "openbot_meet_captions_v1";
  const elemIds = new WeakMap();
  const lastSent = new Map();
  let seq = 0;

  function loadBackup() {
    try {
      return JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
    } catch {
      return [];
    }
  }

  function saveBackup(item) {
    try {
      const arr = loadBackup();
      const idx = arr.findIndex((x) => x.id === item.id);
      if (idx >= 0) arr[idx] = item;
      else arr.push(item);
      if (arr.length > 500) arr.splice(0, arr.length - 500);
      localStorage.setItem(STORAGE_KEY, JSON.stringify(arr));
    } catch {}
  }

  function getElemId(el) {
    if (!elemIds.has(el)) {
      seq += 1;
      elemIds.set(el, "dom-" + Date.now() + "-" + seq);
    }
    return elemIds.get(el);
  }

  const norm = (s) => (s || "").replace(/\s+/g, " ").trim();

  // One caption block = one direct child of the region that holds a speaker header and a text node.
  // Known Meet structure (2026-11): div.nMcdL > [div.adE6rb (img + span.NWpY1d name), div.ygicle (text)].
  // Falls back to structure (header child with <img>, then text child) if class names change.
  function parseBlock(block) {
    if (!block || block.nodeType !== 1) return null;
    if (block.classList.contains("IMKgW") || block.tagName === "BUTTON" || block.querySelector("button")) return null;
    if (block.style.display === "none") return null;

    let speakerEl = block.querySelector("span.NWpY1d");
    let textEl = block.querySelector("div.ygicle");
    if (!textEl) {
      const kids = Array.from(block.children).filter((el) => norm(el.textContent));
      if (kids.length >= 2 && kids[0].querySelector("img")) {
        speakerEl = speakerEl || kids[0];
        textEl = kids[kids.length - 1];
      } else if (kids.length === 1 && !kids[0].querySelector("img")) {
        textEl = kids[0];
      }
    }
    if (!textEl) return null;
    const text = norm(textEl.textContent);
    if (!text) return null;
    let speaker = norm(speakerEl && speakerEl.textContent);
    if (!speaker) {
      const img = block.querySelector("img[alt]");
      speaker = norm(img && img.alt) || "參與者";
    }
    return { block, speaker, text };
  }

  function extractBlocks() {
    const region = document.querySelector('[role="region"][aria-label="字幕"]');
    if (!region) return [];
    const items = [];
    for (const child of Array.from(region.children)) {
      const p = parseBlock(child);
      if (!p) continue;
      items.push({ id: getElemId(p.block), speaker: p.speaker, text: p.text, ts: new Date().toISOString() });
    }
    return items;
  }

  const captionDiag = { lastOk: null, lastError: null, retries: 0, inFlight: false };
  let lastCaptionScanAt = 0;

  async function scanAndSend() {
    if (captionDiag.inFlight) return;
    lastCaptionScanAt = Date.now();
    const items = extractBlocks();
    const pending = [];
    for (const item of items) {
      const sig = item.speaker + "\n" + item.text;
      if (lastSent.get(item.id) !== sig) {
        pending.push({ item, sig });
      }
    }
    if (pending.length === 0) return;

    captionDiag.inFlight = true;
    try {
      const resp = await fetch(BRIDGE_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: pending.map((p) => p.item) }),
      });
      if (!resp.ok) {
        throw new Error("HTTP " + resp.status);
      }
      for (const p of pending) {
        lastSent.set(p.item.id, p.sig);
        saveBackup(p.item);
      }
      window.__openbotMeetObserver.count = (window.__openbotMeetObserver.count || 0) + pending.length;
      captionDiag.lastOk = new Date().toISOString();
      captionDiag.lastError = null;
    } catch (e) {
      captionDiag.lastError = String(e);
      captionDiag.retries += 1;
    } finally {
      captionDiag.inFlight = false;
    }
  }


  // ---- Slide capture (v3): grab the presented screen from its <video> ----
  const SLIDE_URL = "http://127.0.0.1:18765/slide";
  const PRESENT_RE = /簡報|正在分享|分享畫面|presentation|presenting|is presenting/i;
  const tiny = document.createElement("canvas"); tiny.width = 160; tiny.height = 90;
  const tctx = tiny.getContext("2d", { willReadFrequently: true });
  let lastSaved = null, slideCount = 0;
  const slideDiag = { lastCheck: null, candidates: [], picked: null, saved: 0, lastError: null };

  // Real Meet (2026-11): the presenter label "林佳穎 (正在分享螢幕畫面和新增註解)" sits ~10 levels above the
  // shared-screen <video>, on the whole stage, so match it page-wide, then take the largest video.
  const PRESENTER_RE = /([^\s()（）]{1,30})\s*[（(]\s*(?:正在分享螢幕畫面|正在分享畫面|正在簡報|is presenting|presenting)/i;
  function presenterLabel() {
    const m = (document.body.innerText || "").match(PRESENTER_RE);
    if (m) return m[1] + " (簡報)";
    for (const el of document.querySelectorAll("[aria-label]")) {
      const t = el.getAttribute("aria-label") || "";
      if (PRESENT_RE.test(t) && /分享|present/i.test(t)) return t.replace(/\s+/g, " ").trim().slice(0, 60);
    }
    return "";
  }
  const labelOf = () => presenterLabel();

  function findPresentationVideo() {
    const vids = Array.from(document.querySelectorAll("video")).filter((v) => {
      if (v.dataset && v.dataset.openbotKeepalive) return false;
      const r = v.getBoundingClientRect();
      return v.readyState >= 2 && v.videoWidth >= 960 && r.width > 300 && r.height > 160;
    });
    const label = presenterLabel();
    slideDiag.presenter = label;
    slideDiag.candidates = vids.map((v) => ({ w: v.videoWidth, h: v.videoHeight,
      box: [Math.round(v.getBoundingClientRect().width), Math.round(v.getBoundingClientRect().height)] }));
    if (!label && !window.__openbotSlideAnyVideo) return null;  // nobody is presenting
    const area = (v) => { const r = v.getBoundingClientRect(); return r.width * r.height; };
    vids.sort((a, b) => area(b) - area(a));
    return vids[0] || null;
  }

  function signature(v) {
    tctx.drawImage(v, 0, 0, 160, 90);
    const d = tctx.getImageData(0, 0, 160, 90).data, g = new Uint8Array(160 * 90);
    for (let i = 0; i < g.length; i++) g[i] = (d[i * 4] * 3 + d[i * 4 + 1] * 6 + d[i * 4 + 2]) / 10;
    return g;
  }
  // Fraction (%) of thumbnail pixels that changed noticeably: catches a few changed lines of text.
  const diff = (a, b) => { if (!a || !b) return 100; let n = 0; for (let i = 0; i < a.length; i++) if (Math.abs(a[i] - b[i]) > 24) n++; return (100 * n) / a.length; };

  // One image per notes section: the bridge raises "want" at the start of each 3-min section;
  // we poll it and capture the presented screen once (skipped if identical to the last image).
  const WANT_URL = "http://127.0.0.1:18765/slide-wanted";
  async function postSlide(payload) {
    await fetch(SLIDE_URL, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  }
  let lastSlideAt = 0;
  async function captureSlide() {
    lastSlideAt = Date.now();
    slideDiag.lastCheck = new Date().toISOString();
    try {
      const want = await fetch(WANT_URL).then((r) => r.json()).catch(() => ({ want: false }));
      slideDiag.want = !!want.want;
      if (!want.want) return;
      const v = findPresentationVideo();
      slideDiag.picked = v ? { w: v.videoWidth, h: v.videoHeight, label: labelOf(v) } : null;
      if (!v) return;  // nobody presenting yet: keep the request open
      const sig = signature(v);
      slideDiag.dSaved = Math.round(diff(sig, lastSaved) * 100) / 100;
      if (lastSaved && diff(sig, lastSaved) < 0.05) { await postSlide({ same: true }); return; }
      lastSaved = sig;
      const scale = Math.min(1, 1600 / v.videoWidth);
      const c = document.createElement("canvas");
      c.width = Math.round(v.videoWidth * scale); c.height = Math.round(v.videoHeight * scale);
      c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
      slideCount++; slideDiag.saved = slideCount;
      await postSlide({ ts: new Date().toISOString(), w: c.width, h: c.height, label: slideDiag.picked.label,
                        dataUrl: c.toDataURL("image/jpeg", 0.85) });
    } catch (e) { slideDiag.lastError = String(e); }
  }
  const slideTimer = setInterval(captureSlide, 5000);

  // ---- Presence & participant count reporting (v8) ----
  const PRESENCE_URL = "http://127.0.0.1:18765/presence";
  const LEAVE_SEL = 'button[aria-label*="離開通話"], button[aria-label*="退出通話"], button[aria-label*="Leave call"]';
  const JOIN_BTN_SEL = 'button[aria-label*="立即加入"], button[aria-label*="要求加入"], button[aria-label*="Join now"], button[aria-label*="Ask to join"]';
  const PEOPLE_SEL = 'button[aria-label*="參與者"], button[aria-label*="與會者"], button[aria-label*="People"], button[aria-label*="Show everyone"], button[data-panel-id="1"]';
  const ENDED_RE = /(你已離開通話|已將你移出通話|通話已結束|有人將你移出會議|已從通話中斷線|連線已中斷|你已返回主畫面|You left the meeting|You left the call|You've been removed|You've been disconnected|The call ended|Returning to home screen)/i;
  const PREJOIN_RE = /(立即加入|要求加入|準備好了嗎|Join now|Ask to join|Ready to join)/i;
  const presenceDiag = { lastCheck: null, lastPayload: null, lastError: null };

  function detectPresence() {
    const leaveBtn = document.querySelector(LEAVE_SEL);
    const bodyText = (document.body && document.body.innerText) || "";
    if (!leaveBtn) {
      const m = bodyText.match(ENDED_RE);
      if (m) {
        return {
          in_call: false,
          call_ended: true,
          total_participants: 0,
          raw_label: m[0],
          ts: new Date().toISOString(),
        };
      }
      const joinBtn = document.querySelector(JOIN_BTN_SEL);
      const pm = bodyText.match(PREJOIN_RE);
      if (joinBtn || pm) {
        return {
          in_call: false,
          call_ended: false,
          prejoin: true,
          total_participants: null,
          raw_label: "prejoin:" + (pm ? pm[0] : "button"),
          ts: new Date().toISOString(),
        };
      }
    }

    let total = null;
    let rawLabel = "";
    const peopleBtns = Array.from(document.querySelectorAll(PEOPLE_SEL));
    for (const btn of peopleBtns) {
      const aria = btn.getAttribute("aria-label") || "";
      const am = aria.match(/(\d{1,4})/);
      if (am) {
        const n = parseInt(am[1], 10);
        if (n >= 1) {
          total = n;
          rawLabel = aria.slice(0, 80);
          break;
        }
      }
      const containers = [btn, btn.parentElement].filter(Boolean);
      for (const box of containers) {
        const badge = box.querySelector(".uGOf1d");
        if (badge) {
          const bm = norm(badge.textContent).match(/^(\d{1,4})$/);
          if (bm && parseInt(bm[1], 10) >= 1) {
            total = parseInt(bm[1], 10);
            rawLabel = (aria || "badge") + ":" + bm[1];
            break;
          }
        }
        for (const el of Array.from(box.querySelectorAll("span, div"))) {
          if (el.children.length > 0) continue;
          const t = norm(el.textContent);
          if (/^\d{1,4}$/.test(t) && parseInt(t, 10) >= 1) {
            total = parseInt(t, 10);
            rawLabel = (aria || "node") + ":" + t;
            break;
          }
        }
        if (total !== null) break;
      }
      if (total !== null) break;
    }

    if (total === null && leaveBtn) {
      const ids = new Set();
      for (const el of Array.from(document.querySelectorAll("[data-participant-id]"))) {
        const pid = el.getAttribute("data-participant-id");
        if (pid) ids.add(pid);
      }
      if (ids.size >= 1) {
        total = ids.size;
        rawLabel = "data-participant-id:" + ids.size;
      }
    }

    return {
      in_call: !!leaveBtn,
      call_ended: false,
      total_participants: total,
      raw_label: rawLabel,
      ts: new Date().toISOString(),
    };
  }

  // ---- Caption guard (v9): turn live captions back on if they get switched off ----
  const CAPTION_REGION_SEL = '[role="region"][aria-label="字幕"], [role="region"][aria-label="Captions"]';
  const CC_ON_RE = /^(開啟字幕|开启字幕|Turn on captions)/i;
  const captionGuard = { captionsOn: null, lastClickAt: null, clicks: 0, lastError: null };
  let lastCcClickMs = 0;
  function ensureCaptions(inCall) {
    if (!inCall) return;
    const on = !!document.querySelector(CAPTION_REGION_SEL);
    captionGuard.captionsOn = on;
    if (on) { captionGuard.lastError = null; return; }
    const now = Date.now();
    if (now - lastCcClickMs < 15000) return;
    try {
      const btn = Array.from(document.querySelectorAll("button[aria-label]")).find((b) =>
        CC_ON_RE.test((b.getAttribute("aria-label") || "").trim()));
      if (!btn) { captionGuard.lastError = "cc_button_not_found"; return; }
      lastCcClickMs = now;
      btn.click();
      captionGuard.clicks += 1;
      captionGuard.lastClickAt = new Date(now).toISOString();
      captionGuard.lastError = null;
    } catch (e) {
      captionGuard.lastError = String(e);
    }
  }

  let lastPresenceAt = 0;
  function reportPresence() {
    lastPresenceAt = Date.now();
    presenceDiag.lastCheck = new Date().toISOString();
    try {
      const payload = detectPresence();
      ensureCaptions(payload.in_call);
      payload.captions_on = captionGuard.captionsOn;
      presenceDiag.lastPayload = payload;
      fetch(PRESENCE_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }).catch(() => {});
    } catch (e) {
      presenceDiag.lastError = String(e);
    }
  }
  const presenceTimer = setInterval(reportPresence, 5000);

  const obs = new MutationObserver(() => scanAndSend());
  obs.observe(document.body, { childList: true, subtree: true, characterData: true });
  const timer = setInterval(scanAndSend, 700);

  // Web Worker ticker resists Chromium background-tab setInterval throttling
  const workerDiag = { active: false, ticks: 0, lastTickAt: null, error: null };
  let tickWorker = null;
  try {
    const workerSrc = "setInterval(() => postMessage(1), 700);";
    const blob = new Blob([workerSrc], { type: "application/javascript" });
    const blobUrl = URL.createObjectURL(blob);
    tickWorker = new Worker(blobUrl);
    URL.revokeObjectURL(blobUrl);
    workerDiag.active = true;
    tickWorker.onmessage = () => {
      if (rafStopped) return;
      const now = Date.now();
      workerDiag.ticks += 1;
      workerDiag.lastTickAt = new Date(now).toISOString();
      if (now - lastCaptionScanAt >= 500) scanAndSend();
      if (now - lastPresenceAt >= 4800) reportPresence();
      if (now - lastSlideAt >= 4800) captureSlide();
      if (rafPending.size > 0 && now - lastRafFlushAt >= 120) flushRaf(false);
    };
    tickWorker.onerror = (ev) => {
      workerDiag.active = false;
      workerDiag.error = String((ev && ev.message) || "worker_error");
    };
  } catch (e) {
    workerDiag.error = String(e);
  }

  window.__openbotMeetObserver = {
    active: true,
    version: VERSION,
    count: 0,
    startedAt: new Date().toISOString(),
    stop() {
      rafStopped = true;
      if (tickWorker) {
        try { tickWorker.terminate(); } catch {}
        tickWorker = null;
        workerDiag.active = false;
      }
      if (rafFallbackTimer !== null) {
        clearTimeout(rafFallbackTimer);
        rafFallbackTimer = null;
      }
      if (rafNativeId !== null) {
        try { origCAF(rafNativeId); } catch {}
        rafNativeId = null;
      }
      rafPending.clear();
      try {
        window.requestAnimationFrame = origRAF;
        window.cancelAnimationFrame = origCAF;
      } catch {}
      stopVideoKeepalive();
      obs.disconnect();
      clearInterval(timer);
      clearInterval(slideTimer);
      clearInterval(presenceTimer);
      this.active = false;
    },
    scanNow: scanAndSend,
    captionDiag,
    rafDiag,
    slideDiag,
    captureSlide,
    presenceDiag,
    reportPresence,
    captionGuard,
    workerDiag,
  };
  scanAndSend();
  reportPresence();
  return { status: "installed", startedAt: window.__openbotMeetObserver.startedAt };
})();
