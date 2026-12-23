(() => {
  const state = {
    video: null,
    mode: "fixed",
    jobId: null,
    pollTimer: null,
    renderedClipCount: 0,
    mainSegments: [],
    deletedSegments: [],
    selectedSegId: null,
    nextSegId: 1,
    undoStack: [],
    zoom: 1.0,
    timelineSec: 0,
    stripUrl: "",
    waveformPeaks: [],
    customSegments: [
      { start: "00:00", end: "00:45", title: "Opening Clip" },
    ],
  };

  const el = (id) => document.getElementById(id);

  function showSourceError(msg) {
    const banner = el("source-error-banner");
    banner.textContent = msg;
    banner.classList.remove("hidden");
  }

  function clearSourceError() {
    const banner = el("source-error-banner");
    banner.textContent = "";
    banner.classList.add("hidden");
  }

  function formatSec(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(rem)}` : `${pad(m)}:${pad(rem)}`;
  }

  function formatSecTenths(sec) {
    const s = Math.max(0, sec || 0);
    const base = formatSec(Math.floor(s));
    const t = Math.floor((s - Math.floor(s)) * 10);
    return `${base}.${t}`;
  }

  function formatBytes(bytes) {
    if (!bytes) return "0 MB";
    const mb = bytes / (1024 * 1024);
    if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
    return `${mb.toFixed(1)} MB`;
  }

  function parseTimestampSec(val) {
    const text = String(val || "").trim();
    if (!text) return null;
    if (/^\d+(\.\d+)?$/.test(text)) return parseFloat(text);
    const parts = text.split(":").map(Number);
    if (parts.some(Number.isNaN)) return null;
    if (parts.length === 2) return parts[0] * 60 + parts[1];
    if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
    return null;
  }

  function cloneSegments(segs) {
    return segs.map((s) => ({ ...s }));
  }

  function pushUndo() {
    state.undoStack.push({
      segments: cloneSegments(state.mainSegments),
      deleted: cloneSegments(state.deletedSegments),
      selectedId: state.selectedSegId,
      timelineSec: state.timelineSec,
    });
    if (state.undoStack.length > 35) state.undoStack.shift();
    el("btn-cc-undo").disabled = state.undoStack.length === 0;
  }

  function getTotalKeptSec() {
    return state.mainSegments.reduce((acc, seg) => acc + Math.max(0, seg.end - seg.start), 0);
  }

  function timelineToSource(tTimeline) {
    const totalKept = Math.max(0.1, getTotalKeptSec());
    const clampedT = Math.min(totalKept, Math.max(0, tTimeline));
    let cursor = 0;
    for (let i = 0; i < state.mainSegments.length; i++) {
      const seg = state.mainSegments[i];
      const dur = Math.max(0, seg.end - seg.start);
      if (clampedT <= cursor + dur + 0.0001 || i === state.mainSegments.length - 1) {
        const offset = Math.min(dur, Math.max(0, clampedT - cursor));
        return {
          seg,
          segIdx: i,
          segTlStart: cursor,
          segTlEnd: cursor + dur,
          srcTime: seg.start + offset,
        };
      }
      cursor += dur;
    }
    return null;
  }

  function sourceToTimeline(srcSec) {
    let cursor = 0;
    for (let i = 0; i < state.mainSegments.length; i++) {
      const seg = state.mainSegments[i];
      const dur = Math.max(0, seg.end - seg.start);
      if (srcSec >= seg.start - 0.05 && srcSec <= seg.end + 0.05) {
        return cursor + Math.min(dur, Math.max(0, srcSec - seg.start));
      }
      cursor += dur;
    }
    return null;
  }

  let viralCandidates = [];

  function setLoadedVideo(video) {
    clearSourceError();
    viralCandidates = [];
    el("viral-results-list").innerHTML = "";
    el("viral-results-list").classList.add("hidden");
    el("viral-scan-status").textContent = "";
    state.video = video;
    state.nextSegId = 1;
    state.mainSegments = [
      { id: state.nextSegId++, start: 0, end: Math.max(0.5, video.duration) },
    ];
    state.deletedSegments = [];
    state.selectedSegId = state.mainSegments[0].id;
    state.undoStack = [];
    state.zoom = 1.0;
    state.timelineSec = 0;
    state.waveformPeaks = [];

    el("cc-zoom").value = "1";
    el("cc-zoom-val").textContent = "1.0x";
    el("btn-cc-undo").disabled = true;

    el("local-path-input").value = video.path;
    el("meta-filename").textContent = video.filename;
    el("meta-duration").textContent = video.duration_formatted || formatSec(video.duration);
    el("meta-resolution").textContent = `${video.width}×${video.height}`;
    el("meta-fps").textContent = `${video.fps} fps`;
    el("meta-size").textContent = formatBytes(video.file_size_bytes);
    el("video-meta").classList.remove("hidden");

    const player = el("source-player");
    player.src = `/api/local-video?path=${encodeURIComponent(video.path)}`;
    player.classList.remove("hidden");
    el("monitor-empty").classList.add("hidden");
    el("monitor-tools").classList.remove("hidden");
    el("capcut-box").classList.remove("hidden");
    el("btn-start-job").disabled = false;

    state.stripUrl = `/api/filmstrip?path=${encodeURIComponent(video.path)}&count=16`;
    fetch(`/api/waveform?path=${encodeURIComponent(video.path)}&buckets=180`)
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (data && Array.isArray(data.peaks)) {
          state.waveformPeaks = data.peaks;
          renderCapCutTimeline();
        }
      })
      .catch(() => {});

    renderCapCutTimeline();
    updateFixedEstimate();
  }

  function getMainKeptIntervalsSec() {
    if (!state.video) return { kept: [], deleted: [], totalKept: 0, totalRemoved: 0 };
    const total = Math.max(0.5, state.video.duration);
    const kept = state.mainSegments
      .filter((seg) => seg.end - seg.start >= 1.0)
      .map((seg) => [seg.start, seg.end]);
    const totalKept = kept.reduce((acc, [s, e]) => acc + (e - s), 0);
    const totalRemoved = Math.max(0, total - totalKept);
    return { kept, deleted: state.deletedSegments, totalKept, totalRemoved };
  }

  function renderRuler(totalKept) {
    const ruler = el("cc-ruler");
    ruler.innerHTML = "";
    const targetTicks = Math.max(6, Math.min(28, Math.round(10 * state.zoom)));
    const rawStep = totalKept / targetTicks;
    const niceSteps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800];
    const step = niceSteps.find((s) => s >= rawStep) || Math.ceil(rawStep);
    for (let t = 0; t <= totalKept; t += step) {
      const tick = document.createElement("div");
      tick.className = "cc-tick";
      tick.style.left = `${(t / totalKept) * 100}%`;
      tick.textContent = formatSec(t);
      ruler.appendChild(tick);
    }
  }

  function updateInspector() {
    const seg = state.mainSegments.find((s) => s.id === state.selectedSegId);
    const info = el("cc-sel-info");
    if (!seg) {
      info.textContent = "Click any clip on track • Drag edges to trim • Press S to split";
      el("cc-seg-start").value = "";
      el("cc-seg-end").value = "";
      return;
    }
    const idx = state.mainSegments.indexOf(seg) + 1;
    const dur = Math.max(0, seg.end - seg.start);
    info.textContent = `Clip #${idx} (${dur.toFixed(1)}s)`;
    el("cc-seg-start").value = formatSec(seg.start);
    el("cc-seg-end").value = formatSec(seg.end);
  }

  function updatePlayheadDom() {
    const totalKept = Math.max(0.5, getTotalKeptSec());
    const pct = Math.min(100, Math.max(0, (state.timelineSec / totalKept) * 100));
    el("cc-playhead").style.left = `${pct}%`;
    el("monitor-timecode").textContent = `${formatSecTenths(state.timelineSec)} / ${formatSecTenths(totalKept)}`;
  }

  function renderDeletedStrip() {
    const strip = el("cc-deleted-strip");
    if (!state.deletedSegments.length) {
      strip.classList.add("hidden");
      strip.innerHTML = "";
      return;
    }
    strip.classList.remove("hidden");
    strip.innerHTML = `<span style="color:#ff9c9f;font-weight:600;">Removed Parts:</span>`;
    state.deletedSegments.forEach((dseg, idx) => {
      const chip = document.createElement("span");
      chip.className = "cc-del-chip";
      const dur = Math.round(dseg.end - dseg.start);
      chip.innerHTML = `<span>${formatSec(dseg.start)}→${formatSec(dseg.end)} (${dur}s)</span><button type="button" title="Restore back to timeline">↺ Restore</button>`;
      chip.querySelector("button").addEventListener("click", () => {
        pushUndo();
        const restored = state.deletedSegments.splice(idx, 1)[0];
        state.mainSegments.push({ id: state.nextSegId++, start: restored.start, end: restored.end });
        state.mainSegments.sort((a, b) => a.start - b.start);
        state.selectedSegId = state.mainSegments.find((s) => s.start === restored.start && s.end === restored.end)?.id || state.selectedSegId;
        renderCapCutTimeline();
        updateFixedEstimate();
      });
      strip.appendChild(chip);
    });
  }

  function renderCapCutTimeline() {
    if (!state.video) return;
    const movieTotal = Math.max(0.5, state.video.duration);
    const totalKept = Math.max(0.5, getTotalKeptSec());
    state.timelineSec = Math.min(totalKept, Math.max(0, state.timelineSec));

    el("cc-canvas").style.width = `${Math.round(state.zoom * 100)}%`;
    renderRuler(totalKept);

    const layer = el("cc-segments-layer");
    const audioLayer = el("cc-audio-layer");
    layer.innerHTML = "";
    audioLayer.innerHTML = "";

    let tlCursor = 0;
    const peaks = state.waveformPeaks;

    state.mainSegments.forEach((seg, idx) => {
      const segDur = Math.max(0.5, seg.end - seg.start);
      const leftPct = (tlCursor / totalKept) * 100;
      const widthPct = Math.max(0.6, (segDur / totalKept) * 100);
      tlCursor += segDur;

      // Video filmstrip segment block
      const box = document.createElement("div");
      box.className = `cc-seg${seg.id === state.selectedSegId ? " selected" : ""}`;
      box.style.left = `${leftPct}%`;
      box.style.width = `${widthPct}%`;
      box.dataset.id = String(seg.id);

      if (state.stripUrl) {
        box.style.backgroundImage = `url("${state.stripUrl}")`;
        box.style.backgroundSize = `${(movieTotal / segDur) * 100}% 100%`;
        const posX = movieTotal > segDur ? (seg.start / (movieTotal - segDur)) * 100 : 0;
        box.style.backgroundPosition = `${Math.min(100, Math.max(0, posX))}% 0%`;
      }

      box.innerHTML = `
        <div class="cc-handle cc-handle-l" title="Drag to trim left"></div>
        <div class="cc-seg-label">Clip #${idx + 1} • ${formatSec(seg.start)}–${formatSec(seg.end)} (${Math.round(segDur)}s)</div>
        <div class="cc-handle cc-handle-r" title="Drag to trim right"></div>
      `;

      box.addEventListener("mousedown", (e) => {
        if (e.target.classList.contains("cc-handle")) return;
        state.selectedSegId = seg.id;
        renderCapCutTimeline();
      });

      const bindHandle = (handleEl, side) => {
        handleEl.addEventListener("mousedown", (e) => {
          e.stopPropagation();
          e.preventDefault();
          state.selectedSegId = seg.id;
          pushUndo();
          const startX = e.clientX;
          const origStart = seg.start;
          const origEnd = seg.end;
          const canvasWidth = Math.max(200, el("cc-canvas").getBoundingClientRect().width);
          const secPerPx = totalKept / canvasWidth;
          const prevEnd = idx > 0 ? state.mainSegments[idx - 1].end : 0;
          const nextStart = idx < state.mainSegments.length - 1 ? state.mainSegments[idx + 1].start : movieTotal;

          const onMove = (mv) => {
            const deltaSec = (mv.clientX - startX) * secPerPx;
            if (side === "left") {
              seg.start = Number(Math.min(origEnd - 1.0, Math.max(prevEnd, origStart + deltaSec)).toFixed(2));
              el("source-player").currentTime = seg.start;
              const tl = sourceToTimeline(seg.start);
              if (tl !== null) state.timelineSec = tl;
            } else {
              seg.end = Number(Math.max(origStart + 1.0, Math.min(nextStart, origEnd + deltaSec)).toFixed(2));
              el("source-player").currentTime = seg.end;
              const tl = sourceToTimeline(seg.end);
              if (tl !== null) state.timelineSec = tl;
            }
            renderCapCutTimeline();
            updateFixedEstimate();
          };
          const onUp = () => {
            document.removeEventListener("mousemove", onMove);
            document.removeEventListener("mouseup", onUp);
          };
          document.addEventListener("mousemove", onMove);
          document.addEventListener("mouseup", onUp);
        });
      };
      bindHandle(box.querySelector(".cc-handle-l"), "left");
      bindHandle(box.querySelector(".cc-handle-r"), "right");
      layer.appendChild(box);

      // Audio waveform segment block
      const aBox = document.createElement("div");
      aBox.className = `cc-audio-seg${seg.id === state.selectedSegId ? " selected" : ""}`;
      aBox.dataset.id = String(seg.id);
      aBox.style.left = `${leftPct}%`;
      aBox.style.width = `${widthPct}%`;

      if (peaks.length) {
        const iStart = Math.max(0, Math.floor((seg.start / movieTotal) * peaks.length));
        const iEnd = Math.min(peaks.length, Math.max(iStart + 4, Math.ceil((seg.end / movieTotal) * peaks.length)));
        const slice = peaks.slice(iStart, iEnd);
        const step = Math.max(1, Math.floor(slice.length / 70));
        for (let k = 0; k < slice.length; k += step) {
          const bar = document.createElement("div");
          bar.className = "cc-wave-bar";
          bar.style.height = `${Math.round(slice[k] * 100)}%`;
          aBox.appendChild(bar);
        }
      }
      audioLayer.appendChild(aBox);
    });

    updatePlayheadDom();
    updateInspector();
    renderDeletedStrip();

    const { kept, totalKept: keptSum, totalRemoved } = getMainKeptIntervalsSec();
    const summary = el("main-trim-summary");
    if (totalRemoved < 0.5 && state.deletedSegments.length === 0) {
      summary.textContent = `Full movie kept (${formatSec(movieTotal)}).`;
    } else {
      summary.textContent = `Kept: ${formatSec(keptSum)} (${kept.length} clip${kept.length === 1 ? "" : "s"}) • Removed: ${formatSec(totalRemoved)}`;
    }
  }

  function updateFixedEstimate() {
    const out = el("fixed-estimate");
    if (!state.video) {
      out.textContent = "Select a movie to see estimated clip count.";
      return;
    }
    const dur = parseFloat(el("fixed-duration").value) || 45;
    const overlap = parseFloat(el("fixed-overlap").value) || 0;
    const maxClips = parseInt(el("fixed-max-clips").value, 10) || 0;
    const { kept, totalKept } = getMainKeptIntervalsSec();

    if (!kept.length) {
      out.textContent = "No kept segments remain on the CapCut timeline.";
      return;
    }
    const step = Math.max(1, dur - Math.min(overlap, dur - 1));
    let count = 0;
    for (const [ks, ke] of kept) {
      let cursor = ks;
      while (cursor < ke - 1.0) {
        const clipEnd = Math.min(ke, cursor + dur);
        if (clipEnd - cursor < 2.0) break;
        count += 1;
        if (clipEnd >= ke) break;
        cursor += step;
      }
    }
    if (maxClips > 0) count = Math.min(count, maxClips);
    out.textContent = `Estimated shorts: ~${count} clip${count === 1 ? "" : "s"} across ${formatSec(totalKept)} of kept movie.`;
  }

  function renderCustomSegments() {
    const container = el("custom-segments-list");
    container.innerHTML = "";
    state.customSegments.forEach((seg, idx) => {
      const row = document.createElement("div");
      row.className = "seg-row";
      row.innerHTML = `
        <input type="text" value="${seg.start}" data-idx="${idx}" data-field="start" placeholder="00:00" />
        <input type="text" value="${seg.end}" data-idx="${idx}" data-field="end" placeholder="00:45" />
        <input type="text" value="${seg.title || ""}" data-idx="${idx}" data-field="title" placeholder="Clip Title" />
        <button type="button" class="seg-del" data-del="${idx}" title="Remove">✕</button>
      `;
      container.appendChild(row);
    });

    container.querySelectorAll("input").forEach((inp) => {
      inp.addEventListener("input", (e) => {
        const i = Number(e.target.dataset.idx);
        const f = e.target.dataset.field;
        state.customSegments[i][f] = e.target.value;
      });
    });

    container.querySelectorAll(".seg-del").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        const i = Number(e.target.dataset.del);
        state.customSegments.splice(i, 1);
        renderCustomSegments();
      });
    });
  }

  function switchMode(mode) {
    state.mode = mode;
    document.querySelectorAll("#mode-tabs .tab").forEach((t) => {
      t.classList.toggle("active", t.dataset.mode === mode);
    });
    ["fixed", "scene", "viral", "custom"].forEach((m) => {
      el(`panel-${m}`).classList.toggle("hidden", m !== mode);
    });
  }

  let currentFsParent = "";
  let currentFsKind = "video";

  async function openFsDirectory(dirPath = "", kind = currentFsKind) {
    currentFsKind = kind;
    try {
      const res = await fetch(`/api/fs/list?path=${encodeURIComponent(dirPath)}&kind=${encodeURIComponent(kind)}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not list directory");

      const modalTitle = el("pc-browser-modal").querySelector("h3");
      if (modalTitle) {
        modalTitle.textContent = kind === "bg" ? "Select Background Image or Video from PC" : "Select Movie from Your PC";
      }
      el("btn-os-dialog").classList.toggle("hidden", kind === "bg");
      el("fs-current-path").value = data.current_path;
      currentFsParent = data.parent_path || "";
      el("btn-fs-up").disabled = !currentFsParent;

      const shortcutsEl = el("fs-shortcuts");
      shortcutsEl.innerHTML = "";
      (data.shortcuts || []).forEach((sc) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "chip-btn";
        btn.textContent = sc.label;
        btn.addEventListener("click", () => openFsDirectory(sc.path, kind));
        shortcutsEl.appendChild(btn);
      });

      const entriesEl = el("fs-entries");
      entriesEl.innerHTML = "";
      if (!data.entries.length) {
        entriesEl.innerHTML = '<div style="padding:16px;color:#93a1b8;font-size:0.85rem;">No matching folders or files here.</div>';
      } else {
        data.entries.forEach((entry) => {
          const item = document.createElement("button");
          item.type = "button";
          item.className = "fs-item";
          const isImg = /\.(jpg|jpeg|png|webp|bmp)$/i.test(entry.name);
          const icon = entry.is_dir ? "📁" : (isImg ? "🖼" : "🎬");
          item.innerHTML = `
            <span>${icon} ${entry.name}</span>
            <span class="fs-item-meta">${entry.is_dir ? "Folder" : formatBytes(entry.size_bytes)}</span>
          `;
          item.addEventListener("click", async () => {
            if (entry.is_dir) {
              openFsDirectory(entry.path, kind);
            } else if (kind === "bg") {
              setDeviceBackground(entry.path, isImg ? "image" : "video");
              el("pc-browser-modal").classList.add("hidden");
            } else {
              try {
                item.disabled = true;
                await loadLocalMoviePath(entry.path);
                el("pc-browser-modal").classList.add("hidden");
              } catch (err) {
                showSourceError(err.message);
                el("pc-browser-modal").classList.add("hidden");
              } finally {
                item.disabled = false;
              }
            }
          });
          entriesEl.appendChild(item);
        });
      }
      el("pc-browser-modal").classList.remove("hidden");
    } catch (err) {
      showSourceError(err.message || "Could not open PC folder browser.");
    }
  }

  async function loadLocalMoviePath(filePath) {
    clearSourceError();
    const res = await fetch("/api/probe-local", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file_path: filePath }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Could not load file");
    setLoadedVideo(data.video);
  }

  // Open in-app PC File Explorer modal
  el("btn-browse").addEventListener("click", () => openFsDirectory("", "video"));
  el("btn-close-modal").addEventListener("click", () => el("pc-browser-modal").classList.add("hidden"));
  el("btn-fs-up").addEventListener("click", () => {
    if (currentFsParent) openFsDirectory(currentFsParent, currentFsKind);
  });

  // Optional native Windows file dialog inside modal
  el("btn-os-dialog").addEventListener("click", async () => {
    el("btn-os-dialog").disabled = true;
    try {
      const res = await fetch("/api/browse-file", { method: "POST" });
      const data = await res.json();
      if (data.fallback_to_browser) {
        showSourceError("Native OS dialog unavailable here — please pick your file from the folder list.");
        return;
      }
      if (!data.cancelled && data.video) {
        setLoadedVideo(data.video);
        el("pc-browser-modal").classList.add("hidden");
      }
    } catch (err) {
      showSourceError(err.message);
    } finally {
      el("btn-os-dialog").disabled = false;
    }
  });

  // Load typed local path
  async function handleLoadTypedPath() {
    const filePath = el("local-path-input").value.trim();
    if (!filePath) return showSourceError("Please enter a local movie file path.");
    try {
      await loadLocalMoviePath(filePath);
    } catch (err) {
      showSourceError(err.message);
    }
  }

  el("btn-load-path").addEventListener("click", handleLoadTypedPath);
  el("local-path-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      handleLoadTypedPath();
    }
  });

  function uploadMovieFile(file) {
    if (!file) return;
    clearSourceError();
    const form = new FormData();
    form.append("file", file);

    const wrap = el("upload-progress-wrap");
    const bar = el("upload-progress-bar");
    const txt = el("upload-progress-text");
    bar.style.width = "0%";
    txt.textContent = `Uploading ${file.name}... 0%`;
    wrap.classList.remove("hidden");

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable) {
        const pct = Math.round((ev.loaded / ev.total) * 100);
        bar.style.width = `${pct}%`;
        txt.textContent = `Uploading ${file.name}... ${pct}%`;
      }
    };
    xhr.onload = () => {
      wrap.classList.add("hidden");
      if (xhr.status >= 200 && xhr.status < 300) {
        const data = JSON.parse(xhr.responseText);
        setLoadedVideo(data.video);
      } else {
        let msg = "Upload failed";
        try { msg = JSON.parse(xhr.responseText).detail || msg; } catch {}
        showSourceError(msg);
      }
    };
    xhr.onerror = () => {
      wrap.classList.add("hidden");
      showSourceError("Network error while uploading file. Make sure the local server is running.");
    };
    xhr.send(form);
  }

  // Upload file input
  el("file-upload").addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    uploadMovieFile(file);
  });

  // Drag & Drop support on Step 1 card
  const sourceCard = el("source-card");
  ["dragenter", "dragover"].forEach((evt) => {
    sourceCard.addEventListener(evt, (e) => {
      e.preventDefault();
      sourceCard.classList.add("drag-over");
    });
  });
  ["dragleave", "drop"].forEach((evt) => {
    sourceCard.addEventListener(evt, (e) => {
      e.preventDefault();
      sourceCard.classList.remove("drag-over");
    });
  });
  sourceCard.addEventListener("drop", (e) => {
    const file = e.dataTransfer?.files?.[0];
    if (file) uploadMovieFile(file);
  });

  // Player time tracking, CapCut magnetic playback & toolbar actions
  const player = el("source-player");
  player.addEventListener("timeupdate", () => {
    const cur = player.currentTime || 0;
    el("player-current-time").textContent = formatSec(cur);
    if (!state.video || !state.mainSegments.length) return;

    const tl = sourceToTimeline(cur);
    if (tl !== null) {
      state.timelineSec = tl;
      updatePlayheadDom();
    }

    if (!player.paused && el("main-auto-skip").checked) {
      // Find active kept segment or jump cleanly to next kept segment
      const mapped = timelineToSource(state.timelineSec);
      const activeSeg = mapped?.seg;
      if (!activeSeg || cur < activeSeg.start - 0.1 || cur >= activeSeg.end - 0.08) {
        const nextSeg = state.mainSegments.find((s) => s.start > cur + 0.05) ||
          (mapped && mapped.segIdx + 1 < state.mainSegments.length ? state.mainSegments[mapped.segIdx + 1] : null);
        if (nextSeg && cur >= (activeSeg?.end ?? 0) - 0.08) {
          player.currentTime = nextSeg.start;
          const nextTl = sourceToTimeline(nextSeg.start);
          if (nextTl !== null) state.timelineSec = nextTl;
          updatePlayheadDom();
        } else if (!nextSeg && cur >= (state.mainSegments[state.mainSegments.length - 1]?.end ?? 0) - 0.08) {
          player.pause();
        }
      }
    }
  });

  function setPlayBtns(playing) {
    el("btn-cc-play").textContent = playing ? "⏸ Pause" : "▶ Play";
    el("btn-mon-play").textContent = playing ? "⏸ Pause" : "▶ Play";
  }

  player.addEventListener("play", () => setPlayBtns(true));
  player.addEventListener("pause", () => setPlayBtns(false));

  function toggleMainPlay() {
    if (!state.video) return;
    if (player.paused) {
      const mapped = timelineToSource(state.timelineSec);
      if (mapped && (player.currentTime < mapped.seg.start || player.currentTime >= mapped.seg.end - 0.1)) {
        player.currentTime = mapped.srcTime;
      }
      player.play();
    } else {
      player.pause();
    }
  }

  el("btn-mon-play").addEventListener("click", toggleMainPlay);
  el("btn-mon-back").addEventListener("click", () => {
    if (!state.video) return;
    state.timelineSec = Math.max(0, state.timelineSec - 5);
    const mapped = timelineToSource(state.timelineSec);
    if (mapped) player.currentTime = mapped.srcTime;
    updatePlayheadDom();
  });
  el("btn-mon-fwd").addEventListener("click", () => {
    if (!state.video) return;
    state.timelineSec = Math.min(getTotalKeptSec(), state.timelineSec + 5);
    const mapped = timelineToSource(state.timelineSec);
    if (mapped) player.currentTime = mapped.srcTime;
    updatePlayheadDom();
  });

  function seekMainFromClientX(clientX) {
    if (!state.video) return;
    const rect = el("cc-canvas").getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
    const totalKept = Math.max(0.5, getTotalKeptSec());
    state.timelineSec = ratio * totalKept;

    const mapped = timelineToSource(state.timelineSec);
    if (mapped) {
      player.currentTime = mapped.srcTime;
      if (mapped.seg.id !== state.selectedSegId) {
        state.selectedSegId = mapped.seg.id;
        updateInspector();
        document.querySelectorAll(".cc-seg, .cc-audio-seg").forEach((b) => {
          b.classList.toggle("selected", Number(b.dataset.id) === state.selectedSegId);
        });
      }
    }
    updatePlayheadDom();
  }

  ["cc-ruler", "cc-track", "cc-audio-track", "cc-playhead"].forEach((id) => {
    el(id).addEventListener("mousedown", (e) => {
      if (e.target.classList.contains("cc-handle")) return;
      seekMainFromClientX(e.clientX);
      const onMove = (mv) => seekMainFromClientX(mv.clientX);
      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
      };
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
  });

  function capCutSplitAtPlayhead() {
    if (!state.video) return;
    const mapped = timelineToSource(state.timelineSec);
    if (!mapped) return;
    const { seg, segIdx, srcTime } = mapped;
    if (srcTime <= seg.start + 0.8 || srcTime >= seg.end - 0.8) {
      showSourceError("Move the playhead at least 1s inside a clip to Split.");
      return;
    }
    clearSourceError();
    pushUndo();
    const cutT = Number(srcTime.toFixed(2));
    const leftSeg = { id: seg.id, start: seg.start, end: cutT };
    const rightSeg = { id: state.nextSegId++, start: cutT, end: seg.end };
    state.mainSegments.splice(segIdx, 1, leftSeg, rightSeg);
    state.selectedSegId = rightSeg.id;
    renderCapCutTimeline();
    updateFixedEstimate();
  }

  function capCutTrimEdge(side) {
    if (!state.video) return;
    const mapped = timelineToSource(state.timelineSec);
    if (!mapped) return;
    const { seg, segIdx, srcTime } = mapped;
    const cutT = Number(srcTime.toFixed(2));
    if (side === "left") {
      if (cutT <= seg.start + 0.2 || cutT >= seg.end - 0.8) {
        return showSourceError("Move playhead inside the clip to Trim Left.");
      }
      clearSourceError();
      pushUndo();
      state.deletedSegments.push({ id: state.nextSegId++, start: seg.start, end: cutT });
      seg.start = cutT;
      state.timelineSec = sourceToTimeline(seg.start) ?? state.timelineSec;
    } else {
      if (cutT >= seg.end - 0.2 || cutT <= seg.start + 0.8) {
        return showSourceError("Move playhead inside the clip to Trim Right.");
      }
      clearSourceError();
      pushUndo();
      state.deletedSegments.push({ id: state.nextSegId++, start: cutT, end: seg.end });
      seg.end = cutT;
    }
    state.selectedSegId = seg.id;
    renderCapCutTimeline();
    updateFixedEstimate();
  }

  function capCutDeleteSelected() {
    const idx = state.mainSegments.findIndex((s) => s.id === state.selectedSegId);
    if (idx === -1) return;
    if (state.mainSegments.length <= 1) {
      return showSourceError("Split first (press S) or use Trim Left/Right so at least 1 clip remains.");
    }
    clearSourceError();
    pushUndo();
    const [removed] = state.mainSegments.splice(idx, 1);
    state.deletedSegments.push(removed);
    const nextSel = state.mainSegments[Math.min(idx, state.mainSegments.length - 1)];
    state.selectedSegId = nextSel.id;
    state.timelineSec = Math.min(state.timelineSec, Math.max(0, getTotalKeptSec() - 0.1));
    const mapped = timelineToSource(state.timelineSec);
    if (mapped) player.currentTime = mapped.srcTime;
    renderCapCutTimeline();
    updateFixedEstimate();
  }

  function capCutUndo() {
    if (!state.undoStack.length) return;
    const snap = state.undoStack.pop();
    state.mainSegments = snap.segments;
    state.deletedSegments = snap.deleted;
    state.selectedSegId = snap.selectedId;
    state.timelineSec = snap.timelineSec ?? 0;
    el("btn-cc-undo").disabled = state.undoStack.length === 0;
    renderCapCutTimeline();
    updateFixedEstimate();
  }

  el("btn-cc-play").addEventListener("click", toggleMainPlay);
  el("btn-cc-split").addEventListener("click", capCutSplitAtPlayhead);
  el("btn-cc-trim-left").addEventListener("click", () => capCutTrimEdge("left"));
  el("btn-cc-trim-right").addEventListener("click", () => capCutTrimEdge("right"));
  el("btn-cc-delete").addEventListener("click", capCutDeleteSelected);
  el("btn-cc-undo").addEventListener("click", capCutUndo);
  el("btn-cc-reset").addEventListener("click", () => {
    if (!state.video) return;
    clearSourceError();
    pushUndo();
    state.mainSegments = [
      { id: state.nextSegId++, start: 0, end: Math.max(0.5, state.video.duration) },
    ];
    state.deletedSegments = [];
    state.selectedSegId = state.mainSegments[0].id;
    state.timelineSec = 0;
    player.currentTime = 0;
    renderCapCutTimeline();
    updateFixedEstimate();
  });

  el("cc-zoom").addEventListener("input", (e) => {
    state.zoom = parseFloat(e.target.value) || 1.0;
    el("cc-zoom-val").textContent = `${state.zoom.toFixed(1)}x`;
    renderCapCutTimeline();
  });

  ["cc-seg-start", "cc-seg-end"].forEach((id) => {
    el(id).addEventListener("change", () => {
      const seg = state.mainSegments.find((s) => s.id === state.selectedSegId);
      if (!seg || !state.video) return;
      const idx = state.mainSegments.indexOf(seg);
      const minBound = idx > 0 ? state.mainSegments[idx - 1].end : 0;
      const maxBound = idx < state.mainSegments.length - 1 ? state.mainSegments[idx + 1].start : state.video.duration;
      const newS = parseTimestampSec(el("cc-seg-start").value);
      const newE = parseTimestampSec(el("cc-seg-end").value);
      if (newS === null || newE === null || newE - newS < 1.0 || newS < minBound || newE > maxBound) {
        updateInspector();
        return showSourceError("Invalid segment range (must be >= 1s and not overlap neighbor clips).");
      }
      clearSourceError();
      pushUndo();
      seg.start = newS;
      seg.end = newE;
      renderCapCutTimeline();
      updateFixedEstimate();
    });
  });

  // CapCut hotkeys when main timeline is active & modal is closed
  document.addEventListener("keydown", (e) => {
    if (!state.video) return;
    if (!el("clip-editor-modal").classList.contains("hidden")) return;
    if (!el("pc-browser-modal").classList.contains("hidden")) return;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;

    if (e.code === "Space") {
      e.preventDefault();
      toggleMainPlay();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      capCutUndo();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b") {
      e.preventDefault();
      capCutSplitAtPlayhead();
    } else if (e.key.toLowerCase() === "s") {
      e.preventDefault();
      capCutSplitAtPlayhead();
    } else if (e.key.toLowerCase() === "q" || e.key === "[") {
      e.preventDefault();
      capCutTrimEdge("left");
    } else if (e.key.toLowerCase() === "w" || e.key === "]") {
      e.preventDefault();
      capCutTrimEdge("right");
    } else if (e.key === "Delete") {
      e.preventDefault();
      capCutDeleteSelected();
    }
  });
  player.addEventListener("error", () => {
    if (state.video) {
      showSourceError("Browser preview is unsupported for this container/codec (e.g. MKV/HEVC), but FFmpeg can still cut it into MP4 shorts!");
    }
  });

  el("btn-mark-start").addEventListener("click", () => {
    const cur = player.currentTime || 0;
    const end = state.video ? Math.min(state.video.duration, cur + 45) : cur + 45;
    state.customSegments.push({
      start: formatSec(cur),
      end: formatSec(end),
      title: `Highlight ${state.customSegments.length + 1}`,
    });
    renderCustomSegments();
    switchMode("custom");
  });

  el("btn-mark-end").addEventListener("click", () => {
    if (!state.customSegments.length) return;
    state.customSegments[state.customSegments.length - 1].end = formatSec(player.currentTime || 0);
    renderCustomSegments();
    switchMode("custom");
  });

  // Tabs & duration presets
  document.querySelectorAll("#mode-tabs .tab").forEach((tab) => {
    tab.addEventListener("click", () => switchMode(tab.dataset.mode));
  });

  document.querySelectorAll(".chip-btn[data-dur]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".chip-btn[data-dur]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      el("fixed-duration").value = btn.dataset.dur;
      updateFixedEstimate();
    });
  });

  ["fixed-duration", "fixed-overlap", "fixed-max-clips"].forEach((id) => {
    el(id).addEventListener("input", updateFixedEstimate);
  });

  // Custom segments controls
  el("btn-add-segment").addEventListener("click", () => {
    state.customSegments.push({
      start: "00:00",
      end: "00:45",
      title: `Clip ${state.customSegments.length + 1}`,
    });
    renderCustomSegments();
  });

  el("btn-toggle-bulk").addEventListener("click", () => {
    el("bulk-paste-box").classList.toggle("hidden");
  });

  el("btn-apply-bulk").addEventListener("click", () => {
    const lines = el("bulk-timestamps-input").value.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    const parsed = [];
    for (const line of lines) {
      const [timesPart, titlePart] = line.split("|").map((s) => s.trim());
      const match = timesPart.match(/^([^\s-]+)\s*[-–to]+\s*([^\s-]+)$/i);
      if (match) {
        parsed.push({
          start: match[1],
          end: match[2],
          title: titlePart || `Clip ${parsed.length + 1}`,
        });
      }
    }
    if (!parsed.length) return showSourceError("No valid lines found. Format: 00:01:10 - 00:01:55 | Title");
    clearSourceError();
    state.customSegments = parsed;
    renderCustomSegments();
    el("bulk-paste-box").classList.add("hidden");
  });

  // Subtitles, part label, global text & voiceover audio toggles
  el("enable-subtitles").addEventListener("change", (e) => {
    el("subtitle-options").classList.toggle("hidden", !e.target.checked);
  });
  el("add-part-label").addEventListener("change", (e) => {
    el("part-prefix").classList.toggle("hidden", !e.target.checked);
  });
  el("enable-global-text").addEventListener("change", (e) => {
    el("global-text-options").classList.toggle("hidden", !e.target.checked);
  });
  el("audio-mode").addEventListener("change", (e) => {
    const mode = e.target.value;
    const needsFile = mode === "mix_voiceover" || mode === "replace_audio";
    el("custom-audio-box").classList.toggle("hidden", !needsFile);
    el("orig-vol-wrap").classList.toggle("hidden", mode !== "mix_voiceover");
  });
  el("orig-audio-vol").addEventListener("input", (e) => {
    el("orig-vol-val").textContent = `${Math.round(parseFloat(e.target.value) * 100)}%`;
  });
  el("audio-upload").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    clearSourceError();
    const form = new FormData();
    form.append("file", file);
    try {
      const res = await fetch("/api/upload-audio", { method: "POST", body: form });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Audio upload failed");
      el("custom-audio-path").value = data.path;
    } catch (err) {
      showSourceError(err.message);
    }
  });

  // Dedicated Background Music (BGM) controls
  el("bgm-mode").addEventListener("change", (e) => {
    const mode = e.target.value;
    el("bgm-vol-wrap").classList.toggle("hidden", mode === "none");
    el("custom-bgm-box").classList.toggle("hidden", mode !== "custom");
  });
  el("bgm-audio-vol").addEventListener("input", (e) => {
    el("bgm-vol-val").textContent = `${Math.round(parseFloat(e.target.value) * 100)}%`;
  });
  el("ed-bgm-vol").addEventListener("input", (e) => {
    el("ed-bgm-vol-val").textContent = `${Math.round(parseFloat(e.target.value) * 100)}%`;
  });
  el("bgm-upload").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    clearSourceError();
    const form = new FormData();
    form.append("file", file);
    try {
      const res = await fetch("/api/upload-audio", { method: "POST", body: form });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "BGM upload failed");
      el("bgm-audio-path").value = data.path;
    } catch (err) {
      showSourceError(err.message);
    }
  });

  // Live Mic Voiceover Recorder ("Bol Kar Voice Add")
  let micRecorder = null;
  let micStream = null;
  let micChunks = [];
  let micTimer = null;
  let micSeconds = 0;

  function setMicButtonsIdle() {
    el("btn-mic-record").textContent = "🎙 Record Voice (Bol Kar)";
    el("btn-mic-record").classList.remove("mic-recording");
    el("btn-ed-mic-record").textContent = "🎙 Record Voice";
    el("btn-ed-mic-record").classList.remove("mic-recording");
  }

  async function toggleMicRecording(source = "step3") {
    if (micRecorder && micRecorder.state === "recording") {
      micRecorder.stop();
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      el("mic-status-text").textContent = "Microphone API not available in this browser context.";
      return;
    }
    try {
      micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      micChunks = [];
      micSeconds = 0;
      const mimeType = MediaRecorder.isTypeSupported("audio/webm") ? "audio/webm" : "";
      micRecorder = mimeType ? new MediaRecorder(micStream, { mimeType }) : new MediaRecorder(micStream);
      micRecorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) micChunks.push(ev.data);
      };
      micRecorder.onstop = async () => {
        clearInterval(micTimer);
        setMicButtonsIdle();
        if (micStream) micStream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(micChunks, { type: micRecorder.mimeType || "audio/webm" });
        const preview = el("mic-preview-audio");
        preview.src = URL.createObjectURL(blob);
        preview.classList.remove("hidden");
        el("mic-status-text").textContent = "Uploading recorded voiceover...";
        try {
          const form = new FormData();
          form.append("file", blob, "voiceover_mic.webm");
          const res = await fetch("/api/upload-audio", { method: "POST", body: form });
          const data = await res.json();
          if (!res.ok) throw new Error(data.detail || "Voiceover upload failed");
          el("custom-audio-path").value = data.path;
          if (el("audio-mode").value === "original" || el("audio-mode").value === "mute") {
            el("audio-mode").value = "mix_voiceover";
            el("audio-mode").dispatchEvent(new Event("change"));
          } else {
            el("custom-audio-box").classList.remove("hidden");
          }
          if (el("ed-audio-mode").value === "original" || el("ed-audio-mode").value === "mute") {
            el("ed-audio-mode").value = "mix_voiceover";
          }
          el("mic-status-text").textContent = `Voiceover saved (${micSeconds}s)! Ready to mix.`;
          if (source === "studio") showEdBanner(`Voiceover recorded (${micSeconds}s) & attached! Click Apply to render.`, "ok");
        } catch (err) {
          el("mic-status-text").textContent = err.message;
          if (source === "studio") showEdBanner(err.message, "err");
        }
      };
      micRecorder.start(250);
      const activeBtn = source === "studio" ? el("btn-ed-mic-record") : el("btn-mic-record");
      activeBtn.classList.add("mic-recording");
      activeBtn.textContent = "⏹ Stop Recording (0s)";
      el("mic-status-text").textContent = "Recording... Speak now!";
      micTimer = setInterval(() => {
        micSeconds += 1;
        activeBtn.textContent = `⏹ Stop (${micSeconds}s)`;
        el("mic-status-text").textContent = `Recording live: ${micSeconds}s...`;
      }, 1000);
    } catch (err) {
      const msg = "Mic permission denied or no microphone connected.";
      el("mic-status-text").textContent = msg;
      if (source === "studio") showEdBanner(msg, "err");
    }
  }

  el("btn-mic-record").addEventListener("click", () => toggleMicRecording("step3"));
  el("btn-ed-mic-record").addEventListener("click", () => toggleMicRecording("studio"));

  // Custom Device Background (Image / Video) + Preview
  function setDeviceBackground(pathStr, mediaType = "") {
    const clean = (pathStr || "").trim();
    el("bg-media-path").value = clean;
    if (!clean) {
      el("bg-preview-wrap").classList.add("hidden");
      el("bg-preview-img").classList.add("hidden");
      el("bg-preview-vid").classList.add("hidden");
      el("btn-bg-clear").classList.add("hidden");
      return;
    }
    const isImg = mediaType === "image" || /\.(jpg|jpeg|png|webp|bmp)$/i.test(clean);
    const url = `/api/local-media?path=${encodeURIComponent(clean)}`;
    const imgEl = el("bg-preview-img");
    const vidEl = el("bg-preview-vid");
    if (isImg) {
      vidEl.pause();
      vidEl.src = "";
      vidEl.classList.add("hidden");
      imgEl.src = url;
      imgEl.classList.remove("hidden");
    } else {
      imgEl.src = "";
      imgEl.classList.add("hidden");
      vidEl.src = url;
      vidEl.classList.remove("hidden");
    }
    const fname = clean.split(/[/\\]/).pop();
    el("bg-preview-label").textContent = `${isImg ? "Image" : "Video"} background active: ${fname}`;
    el("bg-preview-wrap").classList.remove("hidden");
    el("btn-bg-clear").classList.remove("hidden");
    if (el("crop-mode").value === "vertical_blur") {
      el("crop-mode").value = "vertical_custom_bg";
    }
  }

  el("btn-bg-browse").addEventListener("click", () => openFsDirectory("", "bg"));
  el("btn-bg-clear").addEventListener("click", () => setDeviceBackground(""));
  el("bg-media-path").addEventListener("change", () => setDeviceBackground(el("bg-media-path").value));
  el("bg-upload").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    clearSourceError();
    const form = new FormData();
    form.append("file", file);
    try {
      const res = await fetch("/api/upload-background", { method: "POST", body: form });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Background upload failed");
      setDeviceBackground(data.path, data.media_type);
    } catch (err) {
      showSourceError(err.message);
    }
  });

  // Free AI Viral Clips Finder (Audio Peaks + OpenCV Motion + Optional Whisper/LLM)
  el("viral-ai-provider").addEventListener("change", (e) => {
    el("viral-key-wrap").classList.toggle("hidden", e.target.value === "local_free");
  });

  function renderViralCandidates() {
    const box = el("viral-results-list");
    box.innerHTML = "";
    if (!viralCandidates.length) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    viralCandidates.forEach((cand, idx) => {
      const card = document.createElement("div");
      card.className = "viral-card";
      const tagsHtml = (cand.reasons || [])
        .map((r) => `<span class="viral-reason-tag">${r}</span>`)
        .join("");
      const hookHtml = cand.hook_text
        ? `<div class="viral-hook-snippet">"${cand.hook_text}"</div>`
        : "";
      card.innerHTML = `
        <div class="viral-card-top">
          <input type="checkbox" class="viral-check" data-vidx="${idx}" checked />
          <span class="viral-score-pill">🔥 ${cand.viral_score}/100</span>
          <span class="viral-time-badge">${cand.start_formatted} → ${cand.end_formatted} (${cand.duration}s)</span>
          <strong style="font-size: 0.78rem; margin-right: auto;">${cand.title}</strong>
          <button type="button" class="btn btn-xs btn-viral-preview" data-start="${cand.start}">▶ Preview</button>
        </div>
        <div class="viral-reasons-row">${tagsHtml}</div>
        ${hookHtml}
      `;
      box.appendChild(card);
    });

    box.querySelectorAll(".btn-viral-preview").forEach((btn) => {
      btn.addEventListener("click", () => {
        const s = parseFloat(btn.dataset.start) || 0;
        if (state.video) {
          player.currentTime = s;
          player.play().catch(() => {});
        }
      });
    });
  }

  el("btn-viral-scan").addEventListener("click", async () => {
    if (!state.video) return showSourceError("Please select a movie first before scanning for viral clips.");
    clearSourceError();
    const { kept } = getMainKeptIntervalsSec();
    el("btn-viral-scan").disabled = true;
    el("viral-scan-status").textContent = "Scanning audio peaks & visual action with local AI...";
    try {
      const res = await fetch("/api/viral-scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_path: state.video.path,
          target_duration: parseFloat(el("viral-duration").value) || 40,
          max_clips: parseInt(el("viral-max-clips").value, 10) || 6,
          keep_intervals: kept.map(([s, e]) => ({ start: String(s), end: String(e) })),
          analyze_speech: el("viral-analyze-speech").checked,
          ai_provider: el("viral-ai-provider").value,
          api_key: el("viral-api-key").value.trim() || null,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Viral scan failed");
      viralCandidates = data.candidates || [];
      el("viral-scan-status").textContent = `Found ${viralCandidates.length} viral moments! Uncheck any you want to skip, then click "Cut Entire Movie into Shorts".`;
      renderViralCandidates();
    } catch (err) {
      el("viral-scan-status").textContent = "";
      showSourceError(err.message);
    } finally {
      el("btn-viral-scan").disabled = false;
    }
  });

  // Start batch job
  el("btn-start-job").addEventListener("click", async () => {
    if (!state.video) return showSourceError("Please select a movie first.");

    const { kept } = getMainKeptIntervalsSec();
    const globalTextEnabled = el("enable-global-text").checked;

    let selectedCustomSegments = state.customSegments;
    if (state.mode === "viral") {
      const checkedBoxes = Array.from(document.querySelectorAll("#viral-results-list .viral-check:checked"));
      if (viralCandidates.length > 0) {
        selectedCustomSegments = checkedBoxes.map((cb) => {
          const c = viralCandidates[Number(cb.dataset.vidx)];
          return { start: String(c.start), end: String(c.end), title: c.title };
        });
        if (!selectedCustomSegments.length) {
          return showSourceError("Please keep at least one viral clip checked to cut.");
        }
      } else {
        selectedCustomSegments = [];
      }
    }

    const payload = {
      source_path: state.video.path,
      cutting_mode: state.mode,
      clip_duration: parseFloat(el("fixed-duration").value) || 45,
      overlap_seconds: parseFloat(el("fixed-overlap").value) || 0,
      keep_intervals: kept.map(([s, e]) => ({ start: String(s), end: String(e) })),
      max_clips:
        state.mode === "scene"
          ? parseInt(el("scene-max-clips").value, 10) || 0
          : state.mode === "viral"
            ? parseInt(el("viral-max-clips").value, 10) || 6
            : parseInt(el("fixed-max-clips").value, 10) || 0,
      scene_threshold: parseFloat(el("scene-threshold").value) || 27,
      min_scene_seconds: parseFloat(el("scene-min").value) || 15,
      max_scene_seconds: parseFloat(el("scene-max").value) || 58,
      viral_clip_duration: parseFloat(el("viral-duration").value) || 40,
      viral_analyze_speech: el("viral-analyze-speech").checked,
      viral_ai_provider: el("viral-ai-provider").value,
      viral_api_key: el("viral-api-key").value.trim() || null,
      custom_segments: selectedCustomSegments,
      crop_mode: el("crop-mode").value,
      background_media_path: el("bg-media-path").value.trim() || null,
      quality: el("render-quality").value,
      enable_subtitles: el("enable-subtitles").checked,
      whisper_model: el("whisper-model").value,
      subtitle_language: el("subtitle-language").value,
      subtitle_style: el("subtitle-style").value,
      add_part_label: el("add-part-label").checked,
      part_label_prefix: el("part-prefix").value.trim() || "Part",
      global_text: globalTextEnabled ? el("global-text-input").value.trim() || null : null,
      global_text_position: el("global-text-pos").value,
      global_text_color: el("global-text-color").value,
      global_text_style: el("global-text-style").value,
      global_text_size: el("global-text-size").value,
      global_text_font: el("global-text-font").value,
      creator_template: el("creator-template").value,
      add_progress_bar: el("add-progress-bar").checked,
      watermark_text: el("watermark-text").value.trim() || null,
      audio_mode: el("audio-mode").value,
      custom_audio_path: el("custom-audio-path").value.trim() || null,
      original_audio_volume: parseFloat(el("orig-audio-vol").value),
      bgm_mode: el("bgm-mode").value,
      bgm_audio_path: el("bgm-audio-path").value.trim() || null,
      bgm_volume: parseFloat(el("bgm-audio-vol").value),
    };

    try {
      el("btn-start-job").disabled = true;
      el("btn-cancel-job").classList.remove("hidden");
      el("bulk-actions").classList.add("hidden");
      el("batch-text-bar").classList.add("hidden");
      el("fb-scheduler-card").classList.add("hidden");
      el("fb-schedule-table-wrap").classList.add("hidden");
      el("fb-status-banner").classList.add("hidden");
      el("empty-results").classList.add("hidden");
      el("job-status-box").classList.remove("hidden");
      el("clips-grid").innerHTML = "";
      state.renderedClipCount = 0;

      const res = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not start job");

      state.jobId = data.job_id;
      startPolling(data.job_id);
    } catch (err) {
      el("job-status-label").textContent = `Error: ${err.message}`;
      showSourceError(err.message);
      el("btn-start-job").disabled = false;
      el("btn-cancel-job").classList.add("hidden");
    }
  });

  el("btn-cancel-job").addEventListener("click", async () => {
    if (!state.jobId) return;
    await fetch(`/api/jobs/${state.jobId}/cancel`, { method: "POST" });
  });

  el("btn-open-folder").addEventListener("click", async () => {
    if (!state.jobId) return;
    await fetch(`/api/jobs/${state.jobId}/open-folder`, { method: "POST" });
  });

  function renderClipCardContent(card, clip) {
    card.dataset.url = clip.url;
    const dlHref = clip.url.includes("?") ? `${clip.url}&download=true` : `${clip.url}?download=true`;
    const editedTag = clip.edited ? '<span class="edited-pill">Edited</span>' : "";
    card.innerHTML = `
      <video controls preload="metadata" src="${clip.url}"></video>
      <div class="clip-info">
        <div class="clip-title" title="${clip.filename}">${clip.title}${editedTag}</div>
        <div class="clip-meta-row">
          <span>${clip.start_formatted} → ${clip.end_formatted}</span>
          <span>${clip.duration}s • ${formatBytes(clip.size_bytes)}</span>
        </div>
        <div class="clip-actions-row">
          <button type="button" class="btn btn-primary btn-xs btn-edit-clip">Edit Timeline</button>
          <button type="button" class="btn btn-secondary btn-xs btn-split-clip" title="Break this clip into smaller parts">✂ Break</button>
          <a class="btn btn-secondary btn-xs clip-download" href="${dlHref}" download="${clip.filename}">
            Download
          </a>
        </div>
      </div>
    `;
    card.querySelector(".btn-edit-clip").addEventListener("click", () => openClipEditor(clip));
    card.querySelector(".btn-split-clip").addEventListener("click", () => openSplitModal(clip));
  }

  function replaceJobClipsInDom(clips, zipSizeBytes) {
    el("clips-grid").innerHTML = "";
    state.renderedClipCount = 0;
    syncClipsGrid(clips || []);
    el("job-clip-counter").textContent = `${clips.length} / ${clips.length} shorts completed`;
    if (zipSizeBytes) {
      el("btn-download-zip").textContent = `Download All (${clips.length} Shorts ZIP • ${formatBytes(zipSizeBytes)})`;
    }
  }

  function syncClipsGrid(clips) {
    const grid = el("clips-grid");
    for (let i = 0; i < clips.length; i++) {
      const clip = clips[i];
      if (i >= state.renderedClipCount) {
        const card = document.createElement("div");
        card.className = "clip-card";
        card.dataset.filename = clip.filename;
        renderClipCardContent(card, clip);
        grid.appendChild(card);
      } else {
        const existing = grid.querySelector(`.clip-card[data-filename="${CSS.escape(clip.filename)}"]`);
        if (existing && existing.dataset.url !== clip.url) {
          renderClipCardContent(existing, clip);
        }
      }
    }
    state.renderedClipCount = clips.length;
  }

  function startPolling(jobId) {
    if (state.pollTimer) clearInterval(state.pollTimer);
    const poll = async () => {
      try {
        const res = await fetch(`/api/jobs/${jobId}`);
        if (!res.ok) return;
        const job = await res.json();

        el("job-status-label").textContent = job.message || job.status;
        el("job-progress-pct").textContent = `${Math.round(job.progress || 0)}%`;
        el("job-progress-fill").style.width = `${Math.min(100, job.progress || 0)}%`;
        el("job-clip-counter").textContent = `${job.completed_clips || 0} / ${job.total_clips || "?"} shorts completed`;

        if (Array.isArray(job.clips) && job.clips.length > 0) {
          syncClipsGrid(job.clips);
        }

        if (job.zip_ready) {
          el("btn-download-zip").href = `/api/jobs/${jobId}/download-all`;
          el("btn-download-zip").textContent = `Download All (${job.clips.length} Shorts ZIP • ${formatBytes(job.zip_size_bytes)})`;
          el("bulk-actions").classList.remove("hidden");
        }

        if (["completed", "failed", "cancelled"].includes(job.status)) {
          clearInterval(state.pollTimer);
          state.pollTimer = null;
          el("btn-start-job").disabled = false;
          el("btn-batch-apply-text").disabled = false;
          el("btn-cancel-job").classList.add("hidden");
          if (Array.isArray(job.clips) && job.clips.length > 0) {
            el("batch-text-bar").classList.remove("hidden");
            el("fb-scheduler-card").classList.remove("hidden");
          }
          if (job.status === "failed" && job.error) {
            el("job-status-label").textContent = `Processing failed: ${job.error}`;
          }
        }
      } catch (err) {
        console.error(err);
      }
    };
    poll();
    state.pollTimer = setInterval(poll, 800);
  }

  async function triggerBatchEditAll(payload) {
    if (!state.jobId) return;
    el("btn-start-job").disabled = true;
    el("btn-batch-apply-text").disabled = true;
    el("btn-cancel-job").classList.remove("hidden");
    el("job-status-box").classList.remove("hidden");
    const res = await fetch(`/api/jobs/${state.jobId}/apply-edit-all`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      el("btn-start-job").disabled = false;
      el("btn-batch-apply-text").disabled = false;
      el("btn-cancel-job").classList.add("hidden");
      throw new Error(data.detail || "Batch edit failed");
    }
    startPolling(state.jobId);
  }

  el("btn-batch-apply-text").addEventListener("click", async () => {
    const text = el("batch-text-input").value.trim();
    if (!text) return showSourceError("Please enter text to apply to all shorts.");
    clearSourceError();
    try {
      await triggerBatchEditAll({
        text_overlays: [{
          text,
          start: 0.0,
          end: 600.0,
          position: el("batch-text-pos").value,
          color: el("batch-text-color").value,
          style: el("batch-text-style").value,
          size: "medium",
          font_family: el("batch-text-font").value,
        }],
        source_clip_duration: 600.0,
        include_trim: false,
      });
    } catch (err) {
      showSourceError(err.message);
    }
  });

  // --- FACEBOOK BATCH SCHEDULER ---
  let fbPollTimer = null;

  function initFbDefaults() {
    const dt = new Date(Date.now() + 20 * 60 * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    el("fb-start-dt").value =
      `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:${pad(dt.getMinutes())}`;

    try {
      const savedPage = localStorage.getItem("mss_fb_page_id");
      const savedToken = localStorage.getItem("mss_fb_token");
      if (savedPage) el("fb-page-id").value = savedPage;
      if (savedToken) el("fb-access-token").value = savedToken;
    } catch {}
  }

  function showFbBanner(msg, type = "") {
    const b = el("fb-status-banner");
    b.textContent = msg;
    b.className = `fb-banner ${type}`.trim();
    b.classList.remove("hidden");
  }

  function saveFbCredsIfChecked() {
    try {
      if (el("fb-remember-creds").checked) {
        localStorage.setItem("mss_fb_page_id", el("fb-page-id").value.trim());
        localStorage.setItem("mss_fb_token", el("fb-access-token").value.trim());
      } else {
        localStorage.removeItem("mss_fb_page_id");
        localStorage.removeItem("mss_fb_token");
      }
    } catch {}
  }

  function getFbPreviewPayload() {
    return {
      schedule_mode: el("fb-schedule-mode").value,
      start_datetime: el("fb-start-dt").value,
      interval_hours: parseFloat(el("fb-interval-hours").value) || 6,
      daily_slots: el("fb-daily-slots").value.trim(),
      caption_template: el("fb-caption-template").value,
      max_posts: parseInt(el("fb-max-posts").value, 10) || 0,
    };
  }

  function renderFbTable(items) {
    const tbody = el("fb-schedule-tbody");
    tbody.innerHTML = "";
    items.forEach((item) => {
      const tr = document.createElement("tr");
      const statusText = item.error ? `failed: ${item.error}` : (item.status || "ready");
      tr.innerHTML = `
        <td>${item.index}</td>
        <td>${item.filename}</td>
        <td>${item.scheduled_time_iso}</td>
        <td>${item.caption}</td>
        <td>${statusText}</td>
      `;
      tbody.appendChild(tr);
    });
    el("fb-schedule-table-wrap").classList.remove("hidden");
  }

  el("btn-fb-help").addEventListener("click", () => {
    el("fb-help-box").classList.toggle("hidden");
  });

  el("fb-schedule-mode").addEventListener("change", (e) => {
    const isDaily = e.target.value === "daily_slots";
    el("fb-interval-wrap").classList.toggle("hidden", isDaily);
    el("fb-slots-wrap").classList.toggle("hidden", !isDaily);
  });

  el("btn-fb-verify").addEventListener("click", async () => {
    const page_id = el("fb-page-id").value.trim();
    const access_token = el("fb-access-token").value.trim();
    if (!page_id || !access_token) {
      return showFbBanner("Please enter both Facebook Page ID and Page Access Token.", "err");
    }
    saveFbCredsIfChecked();
    el("btn-fb-verify").disabled = true;
    try {
      const res = await fetch("/api/facebook/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ page_id, access_token }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Verification failed");
      showFbBanner(`Connected to Facebook Page: ${data.page.name} (ID: ${data.page.id})`, "ok");
    } catch (err) {
      showFbBanner(err.message, "err");
    } finally {
      el("btn-fb-verify").disabled = false;
    }
  });

  el("btn-fb-preview").addEventListener("click", async () => {
    if (!state.jobId) return;
    try {
      const res = await fetch(`/api/jobs/${state.jobId}/facebook-preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(getFbPreviewPayload()),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not preview schedule");
      renderFbTable(data.items);
      showFbBanner(`Preview ready for ${data.items.length} clips.`, "ok");
    } catch (err) {
      showFbBanner(err.message, "err");
    }
  });

  el("btn-fb-csv").addEventListener("click", async () => {
    if (!state.jobId) return;
    try {
      const res = await fetch(`/api/jobs/${state.jobId}/schedule-csv`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(getFbPreviewPayload()),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || "CSV export failed");
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `facebook_schedule_${state.jobId}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showFbBanner("Downloaded schedule CSV for Meta Business Suite.", "ok");
    } catch (err) {
      showFbBanner(err.message, "err");
    }
  });

  el("btn-fb-schedule-all").addEventListener("click", async () => {
    if (!state.jobId) return;
    const page_id = el("fb-page-id").value.trim();
    const access_token = el("fb-access-token").value.trim();
    if (!page_id || !access_token) {
      return showFbBanner("Enter your Facebook Page ID & Token first (or use Download Schedule CSV for Meta Business Suite).", "err");
    }
    saveFbCredsIfChecked();

    const payload = {
      ...getFbPreviewPayload(),
      page_id,
      access_token,
      post_type: el("fb-post-type").value,
    };

    try {
      el("btn-fb-schedule-all").disabled = true;
      const res = await fetch(`/api/jobs/${state.jobId}/schedule-facebook`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const batch = await res.json();
      if (!res.ok) throw new Error(batch.detail || "Could not start Facebook scheduling");
      showFbBanner(batch.message, "");
      renderFbTable(batch.items || []);

      if (fbPollTimer) clearInterval(fbPollTimer);
      fbPollTimer = setInterval(async () => {
        try {
          const stRes = await fetch(`/api/jobs/${state.jobId}/facebook-status`);
          if (!stRes.ok) return;
          const st = await stRes.json();
          renderFbTable(st.items || []);
          const tone = st.status === "completed" && st.failed === 0 ? "ok" : (st.failed > 0 ? "err" : "");
          showFbBanner(st.message, tone);
          if (st.status === "completed" || st.status === "failed") {
            clearInterval(fbPollTimer);
            fbPollTimer = null;
            el("btn-fb-schedule-all").disabled = false;
          }
        } catch {}
      }, 1000);
    } catch (err) {
      showFbBanner(err.message, "err");
      el("btn-fb-schedule-all").disabled = false;
    }
  });

  // --- CLIP TIMELINE STUDIO EDITOR ---
  const editor = {
    clip: null,
    origSpan: 10.0,
    preset: "none",
    overlays: [],
  };

  const edVideo = el("ed-video");

  function showEdBanner(msg, type = "") {
    const b = el("ed-status-banner");
    b.textContent = msg;
    b.className = `fb-banner ${type}`.trim();
    b.classList.remove("hidden");
  }

  function hideEdBanner() {
    el("ed-status-banner").classList.add("hidden");
  }

  function updateEditorPreviewCss() {
    const b = parseFloat(el("ed-brightness").value) || 0;
    const c = parseFloat(el("ed-contrast").value) || 1;
    const s = parseFloat(el("ed-saturation").value) || 1;
    const speed = parseFloat(el("ed-speed").value) || 1;
    const vol = parseFloat(el("ed-volume").value);

    el("ed-val-bright").textContent = b.toFixed(2);
    el("ed-val-contrast").textContent = c.toFixed(2);
    el("ed-val-sat").textContent = s.toFixed(2);
    el("ed-val-vol").textContent = `${Math.round(vol * 100)}%`;

    let extra = "";
    if (editor.preset === "cinematic") extra = "contrast(1.12) saturate(1.08)";
    else if (editor.preset === "vibrant") extra = "saturate(1.35) contrast(1.08)";
    else if (editor.preset === "warm") extra = "sepia(0.22) saturate(1.15)";
    else if (editor.preset === "cool") extra = "hue-rotate(12deg) saturate(1.05)";
    else if (editor.preset === "bw") extra = "grayscale(1) contrast(1.15)";
    else if (editor.preset === "vintage") extra = "sepia(0.65) contrast(0.95)";
    else if (editor.preset === "sharpen") extra = "contrast(1.08)";

    edVideo.style.filter = `brightness(${(1 + b).toFixed(2)}) contrast(${c.toFixed(2)}) saturate(${s.toFixed(2)}) ${extra}`.trim();
    edVideo.playbackRate = speed;
    edVideo.volume = Math.min(1, Math.max(0, vol));
  }

  function renderTimelineTrack() {
    const total = Math.max(0.5, edVideo.duration || editor.clip?.duration || editor.origSpan);
    const cur = edVideo.currentTime || 0;
    el("ed-playhead-text").textContent = `${cur.toFixed(1)}s`;
    el("ed-total-dur-text").textContent = `${total.toFixed(1)}s`;

    const pct = Math.min(100, Math.max(0, (cur / total) * 100));
    el("ed-timeline-playhead").style.left = `${pct}%`;

    const tStart = parseFloat(el("ed-trim-start").value) || 0;
    const tEnd = parseFloat(el("ed-trim-end").value) || editor.origSpan;
    const leftPct = Math.min(100, Math.max(0, (tStart / Math.max(0.5, editor.origSpan)) * 100));
    const rightPct = Math.min(100, Math.max(leftPct, (tEnd / Math.max(0.5, editor.origSpan)) * 100));
    const trimEl = el("ed-timeline-trim-range");
    trimEl.style.left = `${leftPct}%`;
    trimEl.style.width = `${Math.max(1, rightPct - leftPct)}%`;

    const lane = el("ed-timeline-overlays-lane");
    lane.innerHTML = "";
    editor.overlays.forEach((ov) => {
      const sPct = Math.min(100, Math.max(0, (ov.start / total) * 100));
      const ePct = Math.min(100, Math.max(sPct + 2, (ov.end / total) * 100));
      const bar = document.createElement("div");
      bar.className = "timeline-ov-bar";
      bar.style.left = `${sPct}%`;
      bar.style.width = `${ePct - sPct}%`;
      bar.title = `${ov.text} (${ov.start}s - ${ov.end}s)`;
      lane.appendChild(bar);
    });
  }

  function renderLiveOverlays() {
    const cur = edVideo.currentTime || 0;
    const stage = el("ed-live-overlays");
    stage.innerHTML = "";
    const colorCss = {
      yellow: "#ffe500",
      white: "#ffffff",
      cyan: "#00f0ff",
      red: "#ff5c5c",
      green: "#5ee67a",
    };
    const sizeCss = {
      small: "0.85rem",
      medium: "1.1rem",
      large: "1.45rem",
    };
    editor.overlays.forEach((ov) => {
      if (!ov.text.trim()) return;
      if (cur >= ov.start && cur <= ov.end) {
        const div = document.createElement("div");
        div.className = `ed-overlay-item pos-${ov.position} style-${ov.style}`;
        div.style.color = colorCss[ov.color] || "#ffe500";
        div.style.fontSize = sizeCss[ov.size] || "1.1rem";
        div.style.fontFamily = `"${ov.font_family || "Nirmala UI"}", sans-serif`;
        div.textContent = ov.text;
        stage.appendChild(div);
      }
    });
  }

  function renderEditorOverlaysList() {
    const list = el("ed-overlays-list");
    list.innerHTML = "";
    if (!editor.overlays.length) {
      list.innerHTML = '<p class="hint">No text overlays added yet. Click "+ Add Text at Playhead" to place text on the timeline.</p>';
      renderTimelineTrack();
      renderLiveOverlays();
      return;
    }

    editor.overlays.forEach((ov, idx) => {
      const row = document.createElement("div");
      row.className = "ed-ov-row";
      row.innerHTML = `
        <div class="ed-ov-top">
          <input type="text" value="${ov.text.replace(/"/g, "&quot;")}" data-idx="${idx}" data-field="text" placeholder="Enter overlay text..." />
          <button type="button" class="seg-del" data-del="${idx}" title="Delete">✕</button>
        </div>
        <div class="ed-ov-meta">
          <input type="number" step="0.1" min="0" value="${ov.start}" data-idx="${idx}" data-field="start" title="Start sec" />
          <input type="number" step="0.1" min="0.2" value="${ov.end}" data-idx="${idx}" data-field="end" title="End sec" />
          <select data-idx="${idx}" data-field="position">
            <option value="top" ${ov.position === "top" ? "selected" : ""}>Top</option>
            <option value="middle" ${ov.position === "middle" ? "selected" : ""}>Middle</option>
            <option value="bottom" ${ov.position === "bottom" ? "selected" : ""}>Bottom</option>
          </select>
          <select data-idx="${idx}" data-field="color">
            <option value="yellow" ${ov.color === "yellow" ? "selected" : ""}>Yellow</option>
            <option value="white" ${ov.color === "white" ? "selected" : ""}>White</option>
            <option value="cyan" ${ov.color === "cyan" ? "selected" : ""}>Cyan</option>
            <option value="red" ${ov.color === "red" ? "selected" : ""}>Red</option>
            <option value="green" ${ov.color === "green" ? "selected" : ""}>Green</option>
          </select>
          <select data-idx="${idx}" data-field="font_family" title="Hindi / English Font">
            <option value="Nirmala UI" ${!ov.font_family || ov.font_family === "Nirmala UI" ? "selected" : ""}>Nirmala UI (Hindi)</option>
            <option value="Nirmala Text" ${ov.font_family === "Nirmala Text" ? "selected" : ""}>Hindi Classic</option>
            <option value="Impact" ${ov.font_family === "Impact" ? "selected" : ""}>Impact</option>
            <option value="Arial Black" ${ov.font_family === "Arial Black" ? "selected" : ""}>Arial Black</option>
            <option value="Bahnschrift" ${ov.font_family === "Bahnschrift" ? "selected" : ""}>Bahnschrift</option>
            <option value="Georgia" ${ov.font_family === "Georgia" ? "selected" : ""}>Georgia</option>
            <option value="Segoe Script" ${ov.font_family === "Segoe Script" ? "selected" : ""}>Script</option>
            <option value="Consolas" ${ov.font_family === "Consolas" ? "selected" : ""}>Consolas</option>
            <option value="Arial" ${ov.font_family === "Arial" ? "selected" : ""}>Arial</option>
          </select>
          <select data-idx="${idx}" data-field="style">
            <option value="box" ${ov.style === "box" ? "selected" : ""}>Box</option>
            <option value="outline" ${ov.style === "outline" ? "selected" : ""}>Outline</option>
            <option value="yellow_banner" ${ov.style === "yellow_banner" ? "selected" : ""}>Yellow Banner</option>
            <option value="neon_glow" ${ov.style === "neon_glow" ? "selected" : ""}>Neon Glow</option>
            <option value="red_alert" ${ov.style === "red_alert" ? "selected" : ""}>Red Alert</option>
          </select>
          <select data-idx="${idx}" data-field="size">
            <option value="small" ${ov.size === "small" ? "selected" : ""}>Small</option>
            <option value="medium" ${ov.size === "medium" ? "selected" : ""}>Medium</option>
            <option value="large" ${ov.size === "large" ? "selected" : ""}>Large</option>
          </select>
        </div>
      `;
      list.appendChild(row);
    });

    list.querySelectorAll("input, select").forEach((ctrl) => {
      ctrl.addEventListener("input", (e) => {
        const i = Number(e.target.dataset.idx);
        const f = e.target.dataset.field;
        editor.overlays[i][f] = f === "start" || f === "end" ? parseFloat(e.target.value) || 0 : e.target.value;
        renderTimelineTrack();
        renderLiveOverlays();
      });
    });

    list.querySelectorAll(".seg-del").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        editor.overlays.splice(Number(e.target.dataset.del), 1);
        renderEditorOverlaysList();
      });
    });

    renderTimelineTrack();
    renderLiveOverlays();
  }

  function openClipEditor(clip) {
    editor.clip = clip;
    editor.origSpan = Math.max(0.5, (clip.orig_end ?? clip.end) - (clip.orig_start ?? clip.start));
    const params = clip.edit_params || {};

    editor.preset = params.filter_preset || "none";
    editor.overlays = Array.isArray(params.text_overlays)
      ? params.text_overlays.map((o) => ({ ...o }))
      : [];

    el("ed-modal-title").textContent = `Timeline Studio — ${clip.title} (${clip.filename})`;
    el("ed-trim-start").value = params.trim_start ?? 0;
    el("ed-trim-start").max = Math.max(0, editor.origSpan - 0.5).toFixed(1);
    el("ed-trim-end").value = params.trim_end ?? editor.origSpan.toFixed(1);
    el("ed-trim-end").max = editor.origSpan.toFixed(1);

    el("ed-brightness").value = params.brightness ?? 0;
    el("ed-contrast").value = params.contrast ?? 1.0;
    el("ed-saturation").value = params.saturation ?? 1.0;
    el("ed-speed").value = String(params.speed ?? 1);
    el("ed-volume").value = params.volume ?? 1.0;
    el("ed-fade").checked = Boolean(params.fade_in_out);
    el("ed-creator-template").value = params.creator_template || el("creator-template").value || "standard";
    el("ed-progress-bar").checked = params.add_progress_bar ?? el("add-progress-bar").checked;
    el("ed-audio-mode").value = params.audio_mode || el("audio-mode").value || "original";
    el("ed-watermark").value = params.watermark_text ?? el("watermark-text").value ?? "";
    el("ed-bgm-mode").value = params.bgm_mode || el("bgm-mode").value || "none";
    const bgmVol = params.bgm_volume ?? parseFloat(el("bgm-audio-vol").value);
    el("ed-bgm-vol").value = bgmVol;
    el("ed-bgm-vol-val").textContent = `${Math.round(bgmVol * 100)}%`;

    document.querySelectorAll("#ed-filter-presets .chip-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.preset === editor.preset);
    });

    hideEdBanner();
    el("ed-filmstrip-bg").style.backgroundImage = `url("/api/jobs/${state.jobId}/clips/${encodeURIComponent(clip.filename)}/filmstrip?count=10")`;
    edVideo.src = clip.url;
    edVideo.load();
    edVideo.addEventListener(
      "loadeddata",
      () => {
        if (edVideo.currentTime === 0) edVideo.currentTime = 0.05;
      },
      { once: true }
    );
    updateEditorPreviewCss();
    renderEditorOverlaysList();
    el("clip-editor-modal").classList.remove("hidden");
  }

  el("btn-ed-close").addEventListener("click", () => {
    edVideo.pause();
    el("clip-editor-modal").classList.add("hidden");
  });

  el("btn-ed-play").addEventListener("click", () => {
    if (edVideo.paused) edVideo.play();
    else edVideo.pause();
  });

  el("btn-ed-step-back").addEventListener("click", () => {
    edVideo.pause();
    edVideo.currentTime = Math.max(0, (edVideo.currentTime || 0) - 0.1);
  });

  el("btn-ed-step-fwd").addEventListener("click", () => {
    edVideo.pause();
    edVideo.currentTime = Math.min(edVideo.duration || editor.origSpan, (edVideo.currentTime || 0) + 0.1);
  });

  edVideo.addEventListener("timeupdate", () => {
    renderTimelineTrack();
    renderLiveOverlays();
  });
  edVideo.addEventListener("loadedmetadata", renderTimelineTrack);

  function scrubEdFromClientX(clientX) {
    const rect = el("ed-timeline-track").getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
    const total = edVideo.duration || editor.clip?.duration || editor.origSpan;
    edVideo.currentTime = ratio * total;
    renderTimelineTrack();
    renderLiveOverlays();
  }

  el("ed-timeline-track").addEventListener("mousedown", (e) => {
    if (e.target.classList.contains("ed-trim-handle")) return;
    scrubEdFromClientX(e.clientX);
    const onMove = (mv) => scrubEdFromClientX(mv.clientX);
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  });

  const bindEdHandle = (handleId, side) => {
    el(handleId).addEventListener("mousedown", (e) => {
      e.stopPropagation();
      e.preventDefault();
      const rect = el("ed-timeline-track").getBoundingClientRect();
      const onMove = (mv) => {
        const ratio = Math.min(1, Math.max(0, (mv.clientX - rect.left) / rect.width));
        const t = ratio * editor.origSpan;
        if (side === "left") {
          const maxS = Math.max(0, (parseFloat(el("ed-trim-end").value) || editor.origSpan) - 0.5);
          const v = Math.min(maxS, Math.max(0, t));
          el("ed-trim-start").value = v.toFixed(1);
          edVideo.currentTime = v;
        } else {
          const minE = (parseFloat(el("ed-trim-start").value) || 0) + 0.5;
          const v = Math.max(minE, Math.min(editor.origSpan, t));
          el("ed-trim-end").value = v.toFixed(1);
          edVideo.currentTime = v;
        }
        renderTimelineTrack();
      };
      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
      };
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
  };
  bindEdHandle("ed-handle-l", "left");
  bindEdHandle("ed-handle-r", "right");

  el("btn-ed-set-trim-start").addEventListener("click", () => {
    const cur = edVideo.currentTime || 0;
    el("ed-trim-start").value = Math.min(cur, Math.max(0, (parseFloat(el("ed-trim-end").value) || editor.origSpan) - 0.5)).toFixed(1);
    renderTimelineTrack();
  });

  el("btn-ed-set-trim-end").addEventListener("click", () => {
    const cur = edVideo.currentTime || editor.origSpan;
    el("ed-trim-end").value = Math.max(cur, (parseFloat(el("ed-trim-start").value) || 0) + 0.5).toFixed(1);
    renderTimelineTrack();
  });

  ["ed-trim-start", "ed-trim-end"].forEach((id) => {
    el(id).addEventListener("input", renderTimelineTrack);
  });

  document.querySelectorAll("#ed-filter-presets .chip-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#ed-filter-presets .chip-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      editor.preset = btn.dataset.preset;
      updateEditorPreviewCss();
    });
  });

  ["ed-brightness", "ed-contrast", "ed-saturation", "ed-speed", "ed-volume"].forEach((id) => {
    el(id).addEventListener("input", updateEditorPreviewCss);
  });

  el("btn-ed-add-text").addEventListener("click", () => {
    const cur = edVideo.currentTime || 0;
    const total = edVideo.duration || editor.clip?.duration || editor.origSpan;
    editor.overlays.push({
      text: "Wait for it! 🔥",
      start: Number(cur.toFixed(1)),
      end: Number(Math.min(total, cur + 4.0).toFixed(1)),
      position: "middle",
      color: "yellow",
      style: "box",
      size: "medium",
      font_family: el("global-text-font").value || "Nirmala UI",
    });
    renderEditorOverlaysList();
  });

  el("btn-ed-thumb").addEventListener("click", () => {
    if (!state.jobId || !editor.clip) return;
    const t = (edVideo.currentTime || 0.2).toFixed(2);
    const a = document.createElement("a");
    a.href = `/api/jobs/${state.jobId}/clips/${encodeURIComponent(editor.clip.filename)}/thumbnail?t=${t}`;
    a.download = `${editor.clip.filename}_cover.jpg`;
    document.body.appendChild(a);
    a.click();
    a.remove();
  });

  function updateCardAndZipInDom(updatedClip, zipSizeBytes) {
    editor.clip = updatedClip;
    const card = document.querySelector(`.clip-card[data-filename="${CSS.escape(updatedClip.filename)}"]`);
    if (card) renderClipCardContent(card, updatedClip);
    if (zipSizeBytes) {
      const count = document.querySelectorAll("#clips-grid .clip-card").length;
      el("btn-download-zip").textContent = `Download All (${count} Shorts ZIP • ${formatBytes(zipSizeBytes)})`;
    }
  }

  function collectEditorPayload() {
    const amode = el("ed-audio-mode").value;
    const customAudio = (amode === "mix_voiceover" || amode === "replace_audio")
      ? (el("custom-audio-path").value.trim() || null)
      : null;
    const bmode = el("ed-bgm-mode").value;
    const bgmPath = bmode === "custom" ? (el("bgm-audio-path").value.trim() || null) : null;
    return {
      trim_start: parseFloat(el("ed-trim-start").value) || 0,
      trim_end: parseFloat(el("ed-trim-end").value) || null,
      filter_preset: editor.preset,
      brightness: parseFloat(el("ed-brightness").value) || 0,
      contrast: parseFloat(el("ed-contrast").value) || 1.0,
      saturation: parseFloat(el("ed-saturation").value) || 1.0,
      speed: parseFloat(el("ed-speed").value) || 1.0,
      volume: parseFloat(el("ed-volume").value),
      fade_in_out: el("ed-fade").checked,
      text_overlays: editor.overlays.filter((o) => o.text.trim().length > 0),
      creator_template: el("ed-creator-template").value,
      add_progress_bar: el("ed-progress-bar").checked,
      watermark_text: el("ed-watermark").value.trim() || "",
      audio_mode: amode,
      custom_audio_path: customAudio,
      original_audio_volume: parseFloat(el("orig-audio-vol").value),
      bgm_mode: bmode,
      bgm_audio_path: bgmPath,
      bgm_volume: parseFloat(el("ed-bgm-vol").value),
      background_media_path: el("bg-media-path").value.trim() || null,
    };
  }

  el("btn-ed-apply").addEventListener("click", async () => {
    if (!state.jobId || !editor.clip) return;
    el("btn-ed-apply").disabled = true;
    el("btn-ed-apply-all").disabled = true;
    el("btn-ed-reset").disabled = true;
    showEdBanner("Re-rendering clip from source movie with your filters & text...", "");
    try {
      const payload = collectEditorPayload();
      const res = await fetch(`/api/jobs/${state.jobId}/clips/${encodeURIComponent(editor.clip.filename)}/edit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Clip edit failed");

      updateCardAndZipInDom(data.clip, data.zip_size_bytes);
      edVideo.src = data.clip.url;
      showEdBanner("Clip updated & ZIP bundle refreshed!", "ok");
    } catch (err) {
      showEdBanner(err.message, "err");
    } finally {
      el("btn-ed-apply").disabled = false;
      el("btn-ed-apply-all").disabled = false;
      el("btn-ed-reset").disabled = false;
    }
  });

  el("btn-ed-apply-all").addEventListener("click", async () => {
    if (!state.jobId || !editor.clip) return;
    el("btn-ed-apply").disabled = true;
    el("btn-ed-apply-all").disabled = true;
    el("btn-ed-reset").disabled = true;
    try {
      const payload = {
        ...collectEditorPayload(),
        include_trim: el("ed-apply-all-trim").checked,
        source_clip_duration: editor.origSpan,
      };
      await triggerBatchEditAll(payload);
      edVideo.pause();
      el("clip-editor-modal").classList.add("hidden");
    } catch (err) {
      showEdBanner(err.message, "err");
    } finally {
      el("btn-ed-apply").disabled = false;
      el("btn-ed-apply-all").disabled = false;
      el("btn-ed-reset").disabled = false;
    }
  });

  el("btn-ed-reset").addEventListener("click", async () => {
    if (!state.jobId || !editor.clip) return;
    el("btn-ed-apply").disabled = true;
    el("btn-ed-reset").disabled = true;
    showEdBanner("Resetting clip to original split...", "");
    try {
      const res = await fetch(`/api/jobs/${state.jobId}/clips/${encodeURIComponent(editor.clip.filename)}/reset`, {
        method: "POST",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Reset failed");
      updateCardAndZipInDom(data.clip, data.zip_size_bytes);
      openClipEditor(data.clip);
      showEdBanner("Restored original clip!", "ok");
    } catch (err) {
      showEdBanner(err.message, "err");
    } finally {
      el("btn-ed-apply").disabled = false;
      el("btn-ed-reset").disabled = false;
    }
  });

  document.addEventListener("keydown", (e) => {
    if (el("clip-editor-modal").classList.contains("hidden")) return;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
    if (e.code === "Space") {
      e.preventDefault();
      if (edVideo.paused) edVideo.play();
      else edVideo.pause();
    } else if (e.code === "ArrowLeft") {
      e.preventDefault();
      edVideo.currentTime = Math.max(0, (edVideo.currentTime || 0) - 1);
    } else if (e.code === "ArrowRight") {
      e.preventDefault();
      edVideo.currentTime = Math.min(edVideo.duration || 999, (edVideo.currentTime || 0) + 1);
    }
  });

  // Hook preset chips (fill Global Text or Batch Text inputs with 1 click)
  document.querySelectorAll(".hook-chips-row .hook-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const targetId = chip.closest(".hook-chips-row")?.dataset?.target;
      const input = targetId ? el(targetId) : null;
      if (input) {
        input.value = chip.dataset.text || "";
        input.focus();
      }
    });
  });

  // Further Break / Split Generated Clips
  let splitTargetClip = null;

  function showSplitBanner(msg, type = "") {
    const b = el("split-status-banner");
    b.textContent = msg;
    b.className = `fb-banner ${type}`.trim();
    b.classList.remove("hidden");
  }

  function openSplitModal(clip) {
    splitTargetClip = clip;
    el("split-modal-title").textContent = `Break Clip — ${clip.title} (${clip.duration}s)`;
    el("split-at-sec").value = Math.max(0.5, Number((clip.duration / 2).toFixed(1)));
    el("split-at-sec").max = Math.max(0.6, clip.duration - 0.5).toFixed(1);
    el("split-status-banner").classList.add("hidden");
    el("split-clip-modal").classList.remove("hidden");
  }

  const closeSplitModal = () => el("split-clip-modal").classList.add("hidden");
  el("btn-split-close").addEventListener("click", closeSplitModal);
  el("btn-split-cancel").addEventListener("click", closeSplitModal);

  el("split-mode").addEventListener("change", (e) => {
    const m = e.target.value;
    el("split-parts-wrap").classList.toggle("hidden", m !== "equal_parts");
    el("split-chunk-wrap").classList.toggle("hidden", m !== "chunk_seconds");
    el("split-at-wrap").classList.toggle("hidden", m !== "at_time");
  });

  el("btn-split-confirm").addEventListener("click", async () => {
    if (!state.jobId || !splitTargetClip) return;
    el("btn-split-confirm").disabled = true;
    showSplitBanner("Breaking clip into smaller shorts & refreshing ZIP...", "");
    try {
      const mode = el("split-mode").value;
      const res = await fetch(`/api/jobs/${state.jobId}/clips/${encodeURIComponent(splitTargetClip.filename)}/split`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          split_mode: mode,
          parts_count: parseInt(el("split-parts-count").value, 10) || 2,
          chunk_seconds: parseFloat(el("split-chunk-sec").value) || 15,
          split_at: parseFloat(el("split-at-sec").value) || null,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not break clip");
      replaceJobClipsInDom(data.clips, data.zip_size_bytes);
      closeSplitModal();
    } catch (err) {
      showSplitBanner(err.message, "err");
    } finally {
      el("btn-split-confirm").disabled = false;
    }
  });

  el("btn-ed-split-here").addEventListener("click", async () => {
    if (!state.jobId || !editor.clip) return;
    const at = Number((edVideo.currentTime || 0).toFixed(2));
    el("btn-ed-split-here").disabled = true;
    showEdBanner(`Splitting clip at ${at}s into 2 shorts...`, "");
    try {
      const res = await fetch(`/api/jobs/${state.jobId}/clips/${encodeURIComponent(editor.clip.filename)}/split`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ split_mode: "at_time", split_at: at }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Split failed");
      replaceJobClipsInDom(data.clips, data.zip_size_bytes);
      edVideo.pause();
      el("clip-editor-modal").classList.add("hidden");
    } catch (err) {
      showEdBanner(err.message, "err");
    } finally {
      el("btn-ed-split-here").disabled = false;
    }
  });

  // Persist Studio defaults in localStorage across app launches
  function initStudioPrefs() {
    try {
      const wm = localStorage.getItem("mss_watermark");
      const tpl = localStorage.getItem("mss_template");
      const pbar = localStorage.getItem("mss_pbar");
      const pfx = localStorage.getItem("mss_part_prefix");
      const gf = localStorage.getItem("mss_global_font");
      const bm = localStorage.getItem("mss_bgm_mode");
      if (wm !== null) el("watermark-text").value = wm;
      if (tpl) el("creator-template").value = tpl;
      if (pbar !== null) el("add-progress-bar").checked = pbar === "1";
      if (pfx) el("part-prefix").value = pfx;
      if (gf) el("global-text-font").value = gf;
      if (bm) {
        el("bgm-mode").value = bm;
        el("bgm-mode").dispatchEvent(new Event("change"));
      }
    } catch {}
    el("watermark-text").addEventListener("input", () => {
      try { localStorage.setItem("mss_watermark", el("watermark-text").value); } catch {}
    });
    el("creator-template").addEventListener("change", () => {
      try { localStorage.setItem("mss_template", el("creator-template").value); } catch {}
    });
    el("add-progress-bar").addEventListener("change", () => {
      try { localStorage.setItem("mss_pbar", el("add-progress-bar").checked ? "1" : "0"); } catch {}
    });
    el("part-prefix").addEventListener("input", () => {
      try { localStorage.setItem("mss_part_prefix", el("part-prefix").value); } catch {}
    });
    el("global-text-font").addEventListener("change", () => {
      try { localStorage.setItem("mss_global_font", el("global-text-font").value); } catch {}
    });
    el("bgm-mode").addEventListener("change", () => {
      try { localStorage.setItem("mss_bgm_mode", el("bgm-mode").value); } catch {}
    });
  }

  initFbDefaults();
  initStudioPrefs();
  renderCustomSegments();
})();
