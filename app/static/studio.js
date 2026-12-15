(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  const state = {
    view: "start", // 'start' | 'studio'
    sid: null,
    doc: null,
    pageIndex: 0,
    pageData: null,
    zoom: 1.0,
    fitScale: 1.0,
    tool: "select",
    activeRail: "watermark",
    showBoxes: false,
    inspectorVisible: true,
    selected: null, // { kind, data }
    watermarks: [],
    inpaintStrokes: [],
    pendingImageFile: null,
    pendingHomeRail: null,
    dragState: null,
    projects: [],
    pageRevs: {},
    inlineEditorMode: null, // 'edit' | 'create'
  };

  const el = (id) => document.getElementById(id);

  function setBusy(busy) {
    el("topProgress").classList.toggle("hidden", !busy);
    const pill = el("saveStatusPill");
    if (pill) {
      pill.textContent = busy ? "Saving..." : "Saved";
    }
  }

  function showToast(msg, isError = false) {
    const t = el("toast");
    t.textContent = msg;
    t.className = "toast" + (isError ? " error" : "");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => t.classList.add("hidden"), 2900);
  }

  function setStatus(msg) {
    el("statusMessage").textContent = msg;
  }

  function safeRun(fn) {
    return Promise.resolve()
      .then(fn)
      .catch((err) => {
        showToast(err && err.message ? err.message : "Action failed", true);
        const pill = el("saveStatusPill");
        if (pill) pill.textContent = "Saved";
      });
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatBytes(bytes) {
    if (!bytes) return "0 KB";
    if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function formatRelativeTime(ts) {
    if (!ts) return "Just now";
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if (diff < 60) return "Just now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return new Date(ts * 1000).toLocaleDateString();
  }

  async function apiJson(url, opts = {}) {
    setBusy(true);
    try {
      const res = await fetch(url, opts);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.error || `Request failed (${res.status})`);
      }
      return data;
    } finally {
      setBusy(false);
    }
  }

  // =========================================================
  // IN-APP CANVA MODAL DIALOG (No browser prompt())
  // =========================================================
  function openDialogModal({ title, label, initialValue = "", multiline = false, confirmText = "Save", placeholder = "" }) {
    return new Promise((resolve) => {
      const backdrop = el("appModalBackdrop");
      const titleEl = el("appModalTitle");
      const labelEl = el("appModalLabel");
      const inputEl = el("appModalInput");
      const taEl = el("appModalTextarea");
      const btnConfirm = el("btnModalConfirm");
      const btnCancel = el("btnModalCancel");
      const btnClose = el("btnModalClose");

      titleEl.textContent = title;
      labelEl.textContent = label;
      btnConfirm.textContent = confirmText;

      const activeField = multiline ? taEl : inputEl;
      const hiddenField = multiline ? inputEl : taEl;
      hiddenField.classList.add("hidden");
      activeField.classList.remove("hidden");
      activeField.value = initialValue;
      activeField.placeholder = placeholder;
      backdrop.classList.remove("hidden");

      const cleanup = (val) => {
        backdrop.classList.add("hidden");
        btnConfirm.onclick = null;
        btnCancel.onclick = null;
        btnClose.onclick = null;
        backdrop.onclick = null;
        activeField.onkeydown = null;
        resolve(val);
      };

      btnConfirm.onclick = () => cleanup(activeField.value);
      btnCancel.onclick = () => cleanup(null);
      btnClose.onclick = () => cleanup(null);
      backdrop.onclick = (ev) => {
        if (ev.target === backdrop) cleanup(null);
      };
      activeField.onkeydown = (kev) => {
        if (kev.key === "Escape") {
          kev.preventDefault();
          cleanup(null);
        } else if (kev.key === "Enter" && (!multiline || kev.ctrlKey || kev.metaKey)) {
          kev.preventDefault();
          cleanup(activeField.value);
        }
      };

      setTimeout(() => {
        activeField.focus();
        activeField.select();
      }, 20);
    });
  }

  // =========================================================
  // VIEW SWITCHING & CANVA HOME (RECENT PROJECTS)
  // =========================================================
  function showStartScreen() {
    hideInlineTextEditor();
    state.view = "start";
    el("studioScreen").classList.add("hidden");
    el("startScreen").classList.remove("hidden");
    loadProjects();
  }

  function showStudioScreen() {
    state.view = "studio";
    el("startScreen").classList.add("hidden");
    el("studioScreen").classList.remove("hidden");
  }

  async function loadProjects() {
    try {
      const data = await apiJson("/api/projects");
      state.projects = data.projects || [];
      renderProjectsGrid();
    } catch (e) {
      showToast(e.message, true);
    }
  }

  function renderProjectsGrid() {
    const grid = el("recentProjectsGrid");
    const q = (el("recentSearchInput").value || "").trim().toLowerCase();
    const list = state.projects.filter((p) => !q || (p.filename || "").toLowerCase().includes(q));
    el("recentCountBadge").textContent = String(list.length);
    grid.innerHTML = "";

    if (!list.length) {
      grid.innerHTML = `
        <div class="empty-projects">
          ${state.projects.length ? "No matching PDF designs found." : "No recent PDF projects yet. Upload a PDF above or try a sample demo!"}
        </div>
      `;
      return;
    }

    list.forEach((p) => {
      const card = document.createElement("div");
      card.className = "project-card";
      card.innerHTML = `
        <div class="project-thumb-wrap">
          <img src="${escapeHtml(p.thumb_url)}" alt="${escapeHtml(p.filename)}" loading="lazy" />
          <span class="project-hover-pill">Edit PDF</span>
        </div>
        <div class="project-body">
          <div class="project-title-row">
            <span class="project-name" title="${escapeHtml(p.filename)}">${escapeHtml(p.filename)}</span>
            <div class="project-card-actions">
              <button class="tiny-btn" data-proj-act="rename" title="Rename">Rename</button>
              <button class="tiny-btn" data-proj-act="delete" title="Delete">Del</button>
            </div>
          </div>
          <div class="project-meta">
            <span>${p.page_count} pg${p.page_count !== 1 ? "s" : ""} · ${formatBytes(p.file_size)}</span>
            <span>${formatRelativeTime(p.updated_ts)}</span>
          </div>
          <div class="project-action-tag">${escapeHtml(p.last_action || "Saved")}</div>
        </div>
      `;

      card.addEventListener("click", (ev) => {
        const actBtn = ev.target.closest("[data-proj-act]");
        if (actBtn) {
          ev.stopPropagation();
          const act = actBtn.dataset.projAct;
          if (act === "rename") {
            safeRun(async () => {
              const next = await openDialogModal({
                title: "Rename Project",
                label: "Document filename",
                initialValue: p.filename,
                confirmText: "Rename",
              });
              if (!next || !next.trim() || next.trim() === p.filename) return;
              await apiJson(`/api/projects/${p.project_id}/rename`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ filename: next.trim() }),
              });
              await loadProjects();
              showToast("Renamed project");
            });
          } else if (act === "delete") {
            safeRun(async () => {
              await apiJson(`/api/projects/${p.project_id}`, { method: "DELETE" });
              await loadProjects();
              showToast("Removed from recent projects");
            });
          }
          return;
        }
        openExistingProject(p.project_id);
      });

      grid.appendChild(card);
    });
  }

  async function openExistingProject(pid) {
    try {
      const doc = await apiJson(`/api/projects/${pid}/open`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ page_index: 0 }),
      });
      await enterStudioWithDoc(doc, false);
      scanWatermarks().catch(() => {});
      showToast(`Opened ${doc.filename}`);
    } catch (e) {
      showToast(e.message, true);
    }
  }

  el("recentSearchInput").addEventListener("input", renderProjectsGrid);
  el("btnBackHome").onclick = () => showStartScreen();

  // Start screen actions
  el("btnStartUploadSide").onclick = () => el("openPdfInput").click();
  el("btnHeroUpload").onclick = () => el("openPdfInput").click();
  el("btnTopUpload").onclick = () => el("openPdfInput").click();
  const dropOrbit = el("startDropCard").querySelector(".drop-orbit");
  dropOrbit.onclick = () => el("openPdfInput").click();
  dropOrbit.onkeydown = (kev) => {
    if (kev.key === "Enter" || kev.key === " ") {
      kev.preventDefault();
      el("openPdfInput").click();
    }
  };

  el("btnStartBlankSide").onclick = () => safeRun(() => createBlankProject());
  el("btnHeroBlank").onclick = () => safeRun(() => createBlankProject());
  el("btnStartDemoVector").onclick = () => safeRun(() => loadDemo("vector"));
  el("btnHeroDemo").onclick = () => safeRun(() => loadDemo("vector"));
  el("btnStartDemoScanned").onclick = () => safeRun(() => loadDemo("scanned"));

  document.querySelectorAll(".quick-chip[data-home-rail]").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.pendingHomeRail = chip.dataset.homeRail;
      el("openPdfInput").click();
    });
  });

  // Drag & drop directly onto hero card
  const heroCard = el("startDropCard");
  heroCard.addEventListener("dragover", (ev) => {
    ev.preventDefault();
    heroCard.classList.add("drag-over");
  });
  heroCard.addEventListener("dragleave", () => heroCard.classList.remove("drag-over"));
  heroCard.addEventListener("drop", (ev) => {
    ev.preventDefault();
    heroCard.classList.remove("drag-over");
    const f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
    if (f && f.name.toLowerCase().endsWith(".pdf")) {
      safeRun(() => uploadPdfFile(f));
    }
  });

  // =========================================================
  // LEFT RAIL, COLLAPSE & PROPERTIES TOGGLE
  // =========================================================
  function activateRail(name, toggleCollapse = false) {
    const grid = el("studioMainGrid");
    if (toggleCollapse && state.activeRail === name) {
      grid.classList.toggle("drawer-collapsed");
      setTimeout(refitCanvas, 40);
      return;
    }
    grid.classList.remove("drawer-collapsed");
    state.activeRail = name;
    document.querySelectorAll("#iconRail .rail-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.rail === name);
    });
    document.querySelectorAll("#toolDrawer .drawer-pane").forEach((p) => {
      p.classList.toggle("active", p.dataset.drawer === name);
    });
    setTimeout(refitCanvas, 40);
  }

  document.querySelectorAll("#iconRail .rail-btn").forEach((btn) => {
    btn.addEventListener("click", () => activateRail(btn.dataset.rail, true));
  });

  el("btnCollapseDrawer").onclick = () => {
    el("studioMainGrid").classList.toggle("drawer-collapsed");
    setTimeout(refitCanvas, 40);
  };

  el("btnToggleInspector").onclick = () => {
    state.inspectorVisible = !state.inspectorVisible;
    el("studioMainGrid").classList.toggle("inspector-hidden", !state.inspectorVisible);
    el("btnToggleInspector").classList.toggle("active", state.inspectorVisible);
    setTimeout(refitCanvas, 40);
  };

  function setTool(tool) {
    state.tool = tool;
    document.querySelectorAll(".tool-tile").forEach((b) => {
      b.classList.toggle("active", b.dataset.tool === tool);
    });
    const svg = el("overlaySvg");
    svg.style.cursor = tool === "select" ? "default" : "crosshair";
    svg.classList.toggle("drawing-mode", tool !== "select");
    if (tool === "add_image" && !state.pendingImageFile) {
      el("addImageInput").click();
    }
    setStatus(
      tool === "select"
        ? "Click any element to edit · Double-click text to type"
        : `Active tool: ${tool.replace("_", " ")} — click or drag on the page`
    );
  }

  document.querySelectorAll(".tool-tile").forEach((btn) => {
    btn.addEventListener("click", () => setTool(btn.dataset.tool));
  });
  document.querySelectorAll("[data-tool-trigger]").forEach((btn) => {
    btn.addEventListener("click", () => setTool(btn.dataset.toolTrigger));
  });

  el("btnModeAddText").onclick = () => {
    setTool("add_text");
    showToast("Click anywhere on the page to place a text box");
  };

  el("btnAddImageTool").onclick = () => el("addImageInput").click();

  el("btnToggleBoxes").onclick = () => {
    state.showBoxes = !state.showBoxes;
    el("btnToggleBoxes").classList.toggle("active", state.showBoxes);
    el("overlaySvg").classList.toggle("show-boxes", state.showBoxes);
  };

  // =========================================================
  // SESSION LOADING, SINGLE-ROUNDTRIP SYNC & FAST RENDERING
  // =========================================================
  async function enterStudioWithDoc(docPayload, keepPage = true, refreshAllThumbs = true) {
    showStudioScreen();
    state.sid = docPayload.session_id;
    state.doc = docPayload;
    if (!keepPage || state.pageIndex >= docPayload.page_count) {
      state.pageIndex = Math.max(0, Math.min(state.pageIndex, docPayload.page_count - 1));
    }
    if (!keepPage) state.pageIndex = 0;

    if (refreshAllThumbs) {
      for (let i = 0; i < docPayload.page_count; i++) {
        state.pageRevs[i] = docPayload.revision || String(Date.now());
      }
    } else {
      state.pageRevs[state.pageIndex] = docPayload.revision || String(Date.now());
    }

    el("docTitleText").textContent = docPayload.filename;
    el("btnUndo").disabled = !docPayload.can_undo;
    el("btnRedo").disabled = !docPayload.can_redo;
    el("pageCounterLabel").textContent = `Page ${state.pageIndex + 1} / ${docPayload.page_count}`;

    const meta = docPayload.metadata || {};
    el("metaTitle").value = meta.title || "";
    el("metaAuthor").value = meta.author || "";
    el("metaSubject").value = meta.subject || "";
    el("metaKeywords").value = meta.keywords || "";

    if (docPayload.page_data && docPayload.page_data.page_index === state.pageIndex) {
      applyLoadedPageData(docPayload.page_data);
    } else {
      await fetchAndApplyPage(state.pageIndex);
    }
    renderTimeline(refreshAllThumbs);
    if (docPayload.sync_warning) {
      showToast(docPayload.sync_warning, true);
    }
  }

  function applyLoadedPageData(pdata) {
    hideInlineTextEditor();
    state.pageData = pdata;
    state.selected = null;
    el("btnClearSelection").classList.add("hidden");
    el("pageCounterLabel").textContent = `Page ${state.pageIndex + 1} / ${state.doc.page_count}`;

    const scrollW = Math.max(280, el("canvasScroll").clientWidth - 56);
    state.fitScale = scrollW / Math.max(100, pdata.width);

    updateStageDimensions();
    renderPageImage();
    renderOverlay();
    renderElementsTree();
    renderMediaList();
    renderContextToolbar();
    renderInspector();
    highlightActiveTimelineCard();
  }

  async function fetchAndApplyPage(pidx) {
    if (!state.sid) return;
    const pdata = await apiJson(`/api/sessions/${state.sid}/pages/${pidx}/inspect`);
    applyLoadedPageData(pdata);
  }

  async function applyMutatingEndpoint(url, bodyObj, statusLabel, refreshAllThumbs = false) {
    if (!state.sid) return;
    setStatus(statusLabel || "Applying edit...");
    const payload = { ...bodyObj, active_page: state.pageIndex };
    const resp = await apiJson(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const merged = { ...resp.doc, page_data: resp.page_data };
    const countChanged = !state.doc || state.doc.page_count !== merged.page_count;
    await enterStudioWithDoc(merged, true, refreshAllThumbs || countChanged);
    showToast(resp.sync_warning || statusLabel || "Saved", Boolean(resp.sync_warning));
    setStatus("Click any element to edit · Double-click text to type");
    return resp;
  }

  function effectiveScale() {
    return Math.max(0.25, Math.min(4.0, state.zoom * state.fitScale));
  }

  function updateStageDimensions() {
    if (!state.pageData) return;
    const s = effectiveScale();
    const stage = el("pageStage");
    stage.style.width = `${Math.round(state.pageData.width * s)}px`;
    stage.style.height = `${Math.round(state.pageData.height * s)}px`;
    el("zoomLabel").textContent = `${Math.round(state.zoom * 100)}%`;
  }

  function refitCanvas() {
    if (!state.pageData || state.view !== "studio") return;
    const scrollW = Math.max(260, el("canvasScroll").clientWidth - 56);
    state.fitScale = scrollW / Math.max(100, state.pageData.width);
    updateStageDimensions();
  }

  function renderPageImage() {
    if (!state.sid || !state.pageData) return;
    const dpr = Math.min(2.0, window.devicePixelRatio || 1);
    const renderZoom = Math.max(1.2, Math.min(3.0, effectiveScale() * dpr));
    const rev = encodeURIComponent(state.doc.revision || Date.now());
    el("pageImage").src = `/api/sessions/${state.sid}/pages/${state.pageIndex}/render?zoom=${renderZoom.toFixed(2)}&rev=${rev}`;
  }

  // =========================================================
  // CANVA TEXT PRESETS & IMMEDIATE INSERTION
  // =========================================================
  async function insertTextAndEdit({ text, fontsize, bold = false, color, x, y }) {
    if (!state.sid || !state.pageData) return;
    const w = state.pageData.width;
    const h = state.pageData.height;
    const posX = x !== undefined ? x : Math.max(36, Math.round(w * 0.18));
    const posY = y !== undefined ? y : Math.max(48, Math.round(h * 0.28));
    const resp = await applyMutatingEndpoint(
      `/api/sessions/${state.sid}/text/add`,
      {
        page_index: state.pageIndex,
        x: posX,
        y: posY,
        text,
        fontsize,
        bold,
        color: color || el("defaultTextColor").value || "#111827",
      },
      "Added text"
    );
    // Automatically select the newly inserted span and open inline editor
    const spans = (resp && resp.page_data && resp.page_data.text_spans) || [];
    const match = spans
      .filter((sp) => sp.text.trim() === text.trim())
      .sort((a, b) => (Math.abs(a.bbox[0] - posX) + Math.abs(a.bbox[1] - posY)) - (Math.abs(b.bbox[0] - posX) + Math.abs(b.bbox[1] - posY)))[0];
    if (match) {
      selectElement("text", match);
      openInlineTextEditor(match);
    }
  }

  el("btnAddTextImmediate").onclick = () =>
    safeRun(() =>
      insertTextAndEdit({
        text: "Your text here",
        fontsize: Number(el("defaultTextSize").value || 14),
        bold: false,
      })
    );

  document.querySelectorAll(".text-preset-card[data-preset]").forEach((card) => {
    card.addEventListener("click", () => {
      const preset = card.dataset.preset;
      if (preset === "heading") {
        safeRun(() => insertTextAndEdit({ text: "Add a heading", fontsize: 24, bold: true }));
      } else if (preset === "subheading") {
        safeRun(() => insertTextAndEdit({ text: "Add a subheading", fontsize: 16, bold: true }));
      } else {
        safeRun(() => insertTextAndEdit({ text: "Add a little bit of body text", fontsize: 11, bold: false }));
      }
    });
  });

  // =========================================================
  // BOTTOM CANVA PAGES STRIP
  // =========================================================
  function highlightActiveTimelineCard() {
    document.querySelectorAll(".tl-page-card").forEach((c) => {
      c.classList.toggle("active", Number(c.dataset.pidx) === state.pageIndex);
    });
  }

  function renderTimeline(rebuildAll = true) {
    const wrap = el("pageThumbs");
    if (!state.doc) return;

    if (!rebuildAll && wrap.children.length === state.doc.page_count + 1) {
      const activeCard = wrap.children[state.pageIndex];
      if (activeCard) {
        const img = activeCard.querySelector("img");
        const rev = encodeURIComponent(state.pageRevs[state.pageIndex] || state.doc.revision);
        if (img) img.src = `/api/sessions/${state.sid}/pages/${state.pageIndex}/render?zoom=0.28&rev=${rev}`;
      }
      highlightActiveTimelineCard();
      return;
    }

    wrap.innerHTML = "";
    state.doc.pages.forEach((_, idx) => {
      const rev = encodeURIComponent(state.pageRevs[idx] || state.doc.revision || Date.now());
      const card = document.createElement("div");
      card.className = "tl-page-card" + (idx === state.pageIndex ? " active" : "");
      card.dataset.pidx = String(idx);
      card.innerHTML = `
        <div class="tl-thumb-img">
          <img src="/api/sessions/${state.sid}/pages/${idx}/render?zoom=0.28&rev=${rev}" alt="Page ${idx + 1}" loading="lazy" />
        </div>
        <div class="tl-info">
          <div class="tl-pg-num">Page ${idx + 1}</div>
          <div class="tl-mini-btns">
            <button class="tiny-btn" data-act="rot" title="Rotate 90°">↻</button>
            <button class="tiny-btn" data-act="dup" title="Duplicate Page">+</button>
            <button class="tiny-btn" data-act="left" title="Move Left">&lt;</button>
            <button class="tiny-btn" data-act="right" title="Move Right">&gt;</button>
            <button class="tiny-btn" data-act="del" title="Delete Page">✕</button>
          </div>
        </div>
      `;
      card.addEventListener("click", (ev) => {
        const actBtn = ev.target.closest("[data-act]");
        if (actBtn) {
          ev.stopPropagation();
          handlePageAction(idx, actBtn.dataset.act);
          return;
        }
        if (state.pageIndex !== idx) {
          state.pageIndex = idx;
          safeRun(() => fetchAndApplyPage(idx));
        }
      });
      wrap.appendChild(card);
    });

    // Canva-style "+ Add page" card at the end of the strip
    const addTile = document.createElement("button");
    addTile.className = "tl-add-tile";
    addTile.title = "Add blank page";
    addTile.innerHTML = `<span style="font-size:16px;line-height:1;">+</span><span>Add page</span>`;
    addTile.onclick = () =>
      safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/insert_blank`, { insert_at: state.doc.page_count }, "Added blank page", true));
    wrap.appendChild(addTile);
  }

  async function handlePageAction(idx, act) {
    try {
      if (act === "rot") {
        await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/rotate`, { page_index: idx, delta_deg: 90 }, "Rotated page", true);
      } else if (act === "dup") {
        await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/duplicate`, { page_index: idx }, "Duplicated page", true);
      } else if (act === "del") {
        await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/delete`, { page_index: idx }, "Deleted page", true);
      } else if (act === "left" && idx > 0) {
        const order = state.doc.pages.map((_, i) => i);
        [order[idx - 1], order[idx]] = [order[idx], order[idx - 1]];
        const prevIdx = state.pageIndex;
        state.pageIndex = idx - 1;
        try {
          await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/reorder`, { order }, "Moved page", true);
        } catch (err) {
          state.pageIndex = prevIdx;
          throw err;
        }
      } else if (act === "right" && idx < state.doc.page_count - 1) {
        const order = state.doc.pages.map((_, i) => i);
        [order[idx + 1], order[idx]] = [order[idx], order[idx + 1]];
        const prevIdx = state.pageIndex;
        state.pageIndex = idx + 1;
        try {
          await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/reorder`, { order }, "Moved page", true);
        } catch (err) {
          state.pageIndex = prevIdx;
          throw err;
        }
      }
    } catch (e) {
      showToast(e.message, true);
    }
  }

  // =========================================================
  // SVG OVERLAY, DRAG, CIRCULAR CANVA HANDLES & DRAWING
  // =========================================================
  function svgEl(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      node.setAttribute(k, String(v));
    }
    return node;
  }

  function renderOverlay() {
    const svg = el("overlaySvg");
    svg.innerHTML = "";
    svg.classList.toggle("show-boxes", state.showBoxes);
    svg.classList.toggle("drawing-mode", state.tool !== "select");
    if (!state.pageData) return;

    const { width, height, text_spans, images, drawings, annotations, widgets } = state.pageData;
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);

    const addBox = (kind, item, bbox) => {
      if (!bbox) return;
      const [x0, y0, x1, y1] = bbox;
      const rect = svgEl("rect", {
        x: x0,
        y: y0,
        width: Math.max(4, x1 - x0),
        height: Math.max(4, y1 - y0),
        class: `el-box type-${kind}`,
        "data-kind": kind,
        "data-id": item.id,
      });
      rect.addEventListener("mousedown", (ev) => onElementMouseDown(ev, kind, item, bbox));
      rect.addEventListener("dblclick", (ev) => onElementDblClick(ev, kind, item));
      svg.appendChild(rect);
    };

    drawings.forEach((d) => addBox("vector", d, d.bbox));
    images.forEach((im) => addBox("image", im, im.bbox));
    annotations.forEach((an) => addBox("annot", an, an.bbox));
    widgets.forEach((w) => addBox("widget", w, w.bbox));
    text_spans.forEach((sp) => addBox("text", sp, sp.bbox));

    state.inpaintStrokes.forEach((stroke) => {
      if (!stroke.length) return;
      const pts = stroke.map((p) => `${(p[0] * width).toFixed(1)},${(p[1] * height).toFixed(1)}`).join(" ");
      svg.appendChild(
        svgEl("polyline", {
          points: pts,
          fill: "none",
          stroke: "rgba(225, 29, 72, 0.5)",
          "stroke-width": Math.max(8, Math.min(width, height) * 0.045),
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
          "pointer-events": "none",
        })
      );
    });

    syncSelectionOverlay();
  }

  function updateHandlePositions(bbox) {
    const svg = el("overlaySvg");
    const [x0, y0, x1, y1] = bbox;
    const coords = { nw: [x0, y0], ne: [x1, y0], sw: [x0, y1], se: [x1, y1] };
    svg.querySelectorAll(".resize-handle").forEach((h) => {
      const c = h.getAttribute("data-corner");
      if (coords[c]) {
        h.setAttribute("cx", coords[c][0]);
        h.setAttribute("cy", coords[c][1]);
      }
    });
  }

  function syncSelectionOverlay() {
    const svg = el("overlaySvg");
    svg.querySelectorAll(".resize-handle").forEach((n) => n.remove());
    svg.querySelectorAll(".el-box").forEach((box) => {
      const isSel =
        state.selected &&
        box.getAttribute("data-kind") === state.selected.kind &&
        box.getAttribute("data-id") === String(state.selected.data.id);
      box.classList.toggle("selected", Boolean(isSel));
    });
    if (state.selected && state.selected.data.bbox) {
      const [x0, y0, x1, y1] = state.selected.data.bbox;
      const corners = [
        ["nw", x0, y0],
        ["ne", x1, y0],
        ["sw", x0, y1],
        ["se", x1, y1],
      ];
      const radius = Math.max(3.5, 4.5 / effectiveScale());
      corners.forEach(([corner, cx, cy]) => {
        const handle = svgEl("circle", {
          cx,
          cy,
          r: radius,
          class: "resize-handle",
          "data-corner": corner,
          style: `cursor:${corner}-resize`,
        });
        handle.addEventListener("mousedown", (ev) => onResizeMouseDown(ev, corner, state.selected));
        svg.appendChild(handle);
      });
    }
  }

  function clientToPdfPoint(ev) {
    const svg = el("overlaySvg");
    const r = svg.getBoundingClientRect();
    const x = ((ev.clientX - r.left) / Math.max(1, r.width)) * state.pageData.width;
    const y = ((ev.clientY - r.top) / Math.max(1, r.height)) * state.pageData.height;
    return [Math.max(0, Math.min(state.pageData.width, x)), Math.max(0, Math.min(state.pageData.height, y))];
  }

  function selectElement(kind, item) {
    const already = state.selected && state.selected.kind === kind && state.selected.data.id === item.id;
    state.selected = { kind, data: item };
    syncSelectionOverlay();
    el("btnClearSelection").classList.remove("hidden");
    if (!already) {
      renderElementsTree();
      renderContextToolbar();
      renderInspector();
    }
  }

  el("btnClearSelection").onclick = () => {
    state.selected = null;
    el("btnClearSelection").classList.add("hidden");
    syncSelectionOverlay();
    renderElementsTree();
    renderContextToolbar();
    renderInspector();
  };

  function onElementMouseDown(ev, kind, item, bbox) {
    if (state.tool !== "select") return;
    ev.stopPropagation();
    selectElement(kind, item);
    const [sx, sy] = clientToPdfPoint(ev);
    state.dragState = {
      mode: "move",
      kind,
      item,
      origBbox: [...bbox],
      startX: sx,
      startY: sy,
      curDx: 0,
      curDy: 0,
    };
  }

  function onResizeMouseDown(ev, corner, sel) {
    if (state.tool !== "select") return;
    ev.stopPropagation();
    const [sx, sy] = clientToPdfPoint(ev);
    state.dragState = {
      mode: "resize",
      corner,
      kind: sel.kind,
      item: sel.data,
      origBbox: [...sel.data.bbox],
      startX: sx,
      startY: sy,
      newBbox: [...sel.data.bbox],
    };
  }

  function onElementDblClick(ev, kind, item) {
    if (state.tool !== "select" || kind !== "text") return;
    ev.stopPropagation();
    openInlineTextEditor(item);
  }

  function hideInlineTextEditor() {
    el("inlineTextBox").classList.add("hidden");
    state.inlineEditorMode = null;
  }

  function openInlineTextEditor(span) {
    const box = el("inlineTextBox");
    const ta = el("inlineTextArea");
    const s = effectiveScale();
    const maxLeft = Math.max(8, el("pageStage").clientWidth - 268);
    box.style.left = `${Math.min(maxLeft, Math.max(6, span.bbox[0] * s))}px`;
    box.style.top = `${Math.max(6, span.bbox[1] * s)}px`;
    ta.value = span.text;
    state.inlineEditorMode = "edit";
    box.classList.remove("hidden");
    ta.focus();
    ta.select();

    const saveHandler = async () => {
      const nextText = ta.value;
      hideInlineTextEditor();
      if (nextText === span.text) return;
      try {
        await applyMutatingEndpoint(
          `/api/sessions/${state.sid}/text/edit`,
          {
            page_index: state.pageIndex,
            old_bbox: span.bbox,
            new_text: nextText,
            font: span.font,
            fontsize: span.size,
            color: span.color,
            bold: span.bold,
            italic: span.italic,
            angle: span.angle,
            old_text: span.text,
            old_angle: span.angle,
          },
          "Updated text"
        );
      } catch (err) {
        showToast(err.message, true);
      }
    };

    ta.onkeydown = (kev) => {
      if ((kev.ctrlKey || kev.metaKey) && kev.key === "Enter") {
        kev.preventDefault();
        saveHandler();
      } else if (kev.key === "Escape") {
        hideInlineTextEditor();
      }
    };
    el("btnInlineSave").onclick = saveHandler;
    el("btnInlineCancel").onclick = hideInlineTextEditor;
  }

  function openInlineCreateTextEditor(px, py) {
    const box = el("inlineTextBox");
    const ta = el("inlineTextArea");
    const s = effectiveScale();
    const maxLeft = Math.max(8, el("pageStage").clientWidth - 268);
    box.style.left = `${Math.min(maxLeft, Math.max(6, px * s))}px`;
    box.style.top = `${Math.max(6, py * s)}px`;
    ta.value = "New Text";
    state.inlineEditorMode = "create";
    box.classList.remove("hidden");
    ta.focus();
    ta.select();

    const saveHandler = async () => {
      const txt = ta.value;
      hideInlineTextEditor();
      if (!txt || !txt.trim()) return;
      try {
        await applyMutatingEndpoint(
          `/api/sessions/${state.sid}/text/add`,
          {
            page_index: state.pageIndex,
            x: px,
            y: py,
            text: txt,
            fontsize: Number(el("defaultTextSize").value || 14),
            color: el("defaultTextColor").value || "#111827",
          },
          "Added text"
        );
        setTool("select");
      } catch (err) {
        showToast(err.message, true);
      }
    };

    ta.onkeydown = (kev) => {
      if ((kev.ctrlKey || kev.metaKey) && kev.key === "Enter") {
        kev.preventDefault();
        saveHandler();
      } else if (kev.key === "Escape") {
        hideInlineTextEditor();
      }
    };
    el("btnInlineSave").onclick = saveHandler;
    el("btnInlineCancel").onclick = hideInlineTextEditor;
  }

  el("overlaySvg").addEventListener("mousedown", (ev) => {
    if (!state.pageData) return;
    const [px, py] = clientToPdfPoint(ev);

    if (state.tool === "select") {
      if (ev.target === el("overlaySvg")) {
        hideInlineTextEditor();
        state.selected = null;
        el("btnClearSelection").classList.add("hidden");
        syncSelectionOverlay();
        renderElementsTree();
        renderContextToolbar();
        renderInspector();
      }
      return;
    }

    if (state.tool === "add_text") {
      openInlineCreateTextEditor(px, py);
      return;
    }

    if (state.tool === "inpaint") {
      const w = state.pageData.width;
      const h = state.pageData.height;
      const stroke = [[px / w, py / h]];
      state.inpaintStrokes.push(stroke);
      el("btnApplyInpaintMask").disabled = false;
      const preview = svgEl("polyline", {
        points: `${px.toFixed(1)},${py.toFixed(1)}`,
        fill: "none",
        stroke: "rgba(225, 29, 72, 0.5)",
        "stroke-width": Math.max(8, Math.min(w, h) * 0.045),
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
        "pointer-events": "none",
      });
      el("overlaySvg").appendChild(preview);
      state.dragState = { mode: "inpaint", stroke, preview, ptsStr: `${px.toFixed(1)},${py.toFixed(1)}` };
      return;
    }

    if (state.tool === "ink") {
      const pts = [[px, py]];
      const preview = svgEl("polyline", {
        points: `${px.toFixed(1)},${py.toFixed(1)}`,
        fill: "none",
        stroke: el("drawStrokeColor").value,
        "stroke-width": el("drawStrokeWidth").value || 2,
      });
      el("overlaySvg").appendChild(preview);
      state.dragState = { mode: "ink", points: pts, preview, ptsStr: `${px.toFixed(1)},${py.toFixed(1)}` };
      return;
    }

    const preview = svgEl(state.tool === "arrow" ? "line" : "rect", {
      x: px,
      y: py,
      width: 1,
      height: 1,
      x1: px,
      y1: py,
      x2: px,
      y2: py,
      fill:
        state.tool === "redact"
          ? "rgba(0,0,0,0.65)"
          : state.tool === "highlight"
          ? "rgba(253,224,71,0.45)"
          : "rgba(125,42,232,0.16)",
      stroke: state.tool === "crop" ? "#00c4cc" : el("drawStrokeColor").value,
      "stroke-width": 1.6,
      "stroke-dasharray": state.tool === "crop" ? "5 3" : "none",
    });
    el("overlaySvg").appendChild(preview);
    state.dragState = { mode: "draw", tool: state.tool, startX: px, startY: py, curX: px, curY: py, preview };
  });

  window.addEventListener("mousemove", (ev) => {
    if (!state.pageData || state.view !== "studio") return;
    const [px, py] = clientToPdfPoint(ev);
    el("statusCoords").textContent = `${px.toFixed(0)}, ${py.toFixed(0)} pt`;

    const d = state.dragState;
    if (!d) return;

    if (d.mode === "move") {
      d.curDx = px - d.startX;
      d.curDy = py - d.startY;
      const nb = [
        d.origBbox[0] + d.curDx,
        d.origBbox[1] + d.curDy,
        d.origBbox[2] + d.curDx,
        d.origBbox[3] + d.curDy,
      ];
      const box = el("overlaySvg").querySelector(".el-box.selected");
      if (box) {
        box.setAttribute("x", nb[0]);
        box.setAttribute("y", nb[1]);
      }
      updateHandlePositions(nb);
    } else if (d.mode === "resize") {
      const nb = [...d.origBbox];
      if (d.corner.includes("w")) nb[0] = Math.min(nb[2] - 8, px);
      if (d.corner.includes("e")) nb[2] = Math.max(nb[0] + 8, px);
      if (d.corner.includes("n")) nb[1] = Math.min(nb[3] - 8, py);
      if (d.corner.includes("s")) nb[3] = Math.max(nb[1] + 8, py);
      d.newBbox = nb;
      const box = el("overlaySvg").querySelector(".el-box.selected");
      if (box) {
        box.setAttribute("x", nb[0]);
        box.setAttribute("y", nb[1]);
        box.setAttribute("width", nb[2] - nb[0]);
        box.setAttribute("height", nb[3] - nb[1]);
      }
      updateHandlePositions(nb);
    } else if (d.mode === "inpaint") {
      d.stroke.push([px / state.pageData.width, py / state.pageData.height]);
      d.ptsStr += ` ${px.toFixed(1)},${py.toFixed(1)}`;
      d.preview.setAttribute("points", d.ptsStr);
    } else if (d.mode === "ink") {
      d.points.push([px, py]);
      d.ptsStr += ` ${px.toFixed(1)},${py.toFixed(1)}`;
      d.preview.setAttribute("points", d.ptsStr);
    } else if (d.mode === "draw") {
      d.curX = px;
      d.curY = py;
      if (d.tool === "arrow") {
        d.preview.setAttribute("x2", px);
        d.preview.setAttribute("y2", py);
      } else {
        d.preview.setAttribute("x", Math.min(d.startX, px));
        d.preview.setAttribute("y", Math.min(d.startY, py));
        d.preview.setAttribute("width", Math.max(1, Math.abs(px - d.startX)));
        d.preview.setAttribute("height", Math.max(1, Math.abs(py - d.startY)));
      }
    }
  });

  window.addEventListener("mouseup", async () => {
    const d = state.dragState;
    if (!d) return;
    state.dragState = null;

    try {
      if (d.mode === "move" && (Math.abs(d.curDx) > 2 || Math.abs(d.curDy) > 2)) {
        const nb = [d.origBbox[0] + d.curDx, d.origBbox[1] + d.curDy, d.origBbox[2] + d.curDx, d.origBbox[3] + d.curDy];
        await commitElementGeometryChange(d.kind, d.item, d.origBbox, nb);
      } else if (d.mode === "resize") {
        await commitElementGeometryChange(d.kind, d.item, d.origBbox, d.newBbox);
      } else if (d.mode === "ink" && d.points.length >= 2) {
        await applyMutatingEndpoint(
          `/api/sessions/${state.sid}/vectors/add`,
          {
            page_index: state.pageIndex,
            shape_type: "ink",
            points: d.points,
            stroke_color: el("drawStrokeColor").value,
            stroke_width: Number(el("drawStrokeWidth").value || 2),
          },
          "Added ink stroke"
        );
      } else if (d.mode === "draw") {
        const bbox = [Math.min(d.startX, d.curX), Math.min(d.startY, d.curY), Math.max(d.startX, d.curX), Math.max(d.startY, d.curY)];
        const w = bbox[2] - bbox[0];
        const h = bbox[3] - bbox[1];
        if (d.tool === "arrow" && Math.hypot(d.curX - d.startX, d.curY - d.startY) > 6) {
          await applyMutatingEndpoint(
            `/api/sessions/${state.sid}/vectors/add`,
            {
              page_index: state.pageIndex,
              shape_type: "arrow",
              points: [
                [d.startX, d.startY],
                [d.curX, d.curY],
              ],
              stroke_color: el("drawStrokeColor").value,
              stroke_width: Number(el("drawStrokeWidth").value || 2),
            },
            "Added arrow"
          );
        } else if (d.tool === "add_image") {
          const pw = state.pageData.width;
          const ph = state.pageData.height;
          let placeBox;
          if (w > 12 && h > 12) {
            placeBox = bbox;
          } else {
            const x0 = Math.min(d.startX, Math.max(0, pw - 160));
            const y0 = Math.min(d.startY, Math.max(0, ph - 95));
            placeBox = [x0, y0, Math.min(pw, x0 + 160), Math.min(ph, y0 + 95)];
          }
          if (!state.pendingImageFile) {
            el("addImageInput").click();
            renderOverlay();
            return;
          }
          await uploadImageAtBox(state.pendingImageFile, placeBox);
          state.pendingImageFile = null;
          setTool("select");
        } else if (w > 6 && h > 6) {
          if (d.tool === "redact") {
            await applyMutatingEndpoint(`/api/sessions/${state.sid}/redact`, { page_index: state.pageIndex, bbox, fill_color: "#000000" }, "Applied redaction");
          } else if (d.tool === "crop") {
            await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/crop`, { page_index: state.pageIndex, bbox }, "Cropped page");
            setTool("select");
          } else {
            const noFill = el("drawNoFill").checked;
            await applyMutatingEndpoint(
              `/api/sessions/${state.sid}/vectors/add`,
              {
                page_index: state.pageIndex,
                shape_type: d.tool,
                bbox,
                stroke_color: el("drawStrokeColor").value,
                fill_color: d.tool === "highlight" ? el("drawFillColor").value : noFill ? "none" : el("drawFillColor").value,
                stroke_width: Number(el("drawStrokeWidth").value || 2),
              },
              `Added ${d.tool}`
            );
          }
        } else {
          renderOverlay();
        }
      }
    } catch (e) {
      showToast(e.message, true);
      renderOverlay();
    }
  });

  async function commitElementGeometryChange(kind, item, oldBbox, newBbox) {
    if (kind === "text") {
      await applyMutatingEndpoint(
        `/api/sessions/${state.sid}/text/edit`,
        {
          page_index: state.pageIndex,
          old_bbox: oldBbox,
          new_bbox: newBbox,
          new_text: item.text,
          font: item.font,
          fontsize: item.size,
          color: item.color,
          bold: item.bold,
          italic: item.italic,
          angle: item.angle,
          old_text: item.text,
          old_angle: item.angle,
        },
        "Moved text"
      );
    } else if (kind === "image") {
      await applyMutatingEndpoint(
        `/api/sessions/${state.sid}/images/transform`,
        { page_index: state.pageIndex, xref: item.xref, old_bbox: oldBbox, new_bbox: newBbox },
        "Updated image"
      );
    } else if (kind === "vector") {
      await applyMutatingEndpoint(
        `/api/sessions/${state.sid}/vectors/edit`,
        { page_index: state.pageIndex, drawing_index: item.index, old_bbox: oldBbox, new_bbox: newBbox },
        "Updated shape"
      );
    } else if (kind === "annot") {
      await applyMutatingEndpoint(
        `/api/sessions/${state.sid}/annotations/update`,
        { page_index: state.pageIndex, xref: item.xref, bbox: newBbox },
        "Moved annotation"
      );
    }
  }

  async function uploadImageAtBox(file, bbox) {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("page_index", String(state.pageIndex));
    fd.append("x0", String(bbox[0]));
    fd.append("y0", String(bbox[1]));
    fd.append("x1", String(bbox[2]));
    fd.append("y1", String(bbox[3]));
    const resp = await apiJson(`/api/sessions/${state.sid}/images/add`, { method: "POST", body: fd });
    await enterStudioWithDoc({ ...resp.doc, page_data: resp.page_data }, true, false);
    showToast("Inserted image");
  }

  // =========================================================
  // MEDIA GALLERY & LAYERS TREE
  // =========================================================
  function renderMediaList() {
    const wrap = el("mediaList");
    wrap.innerHTML = "";
    if (!state.pageData) return;
    const imgs = state.pageData.images || [];
    if (!imgs.length) {
      wrap.innerHTML = `<div class="canva-hint" style="grid-column:1 / -1;">No images on this page yet.</div>`;
      return;
    }
    imgs.forEach((im) => {
      const tile = document.createElement("div");
      tile.className = "media-tile";
      tile.innerHTML = `
        <img src="/api/sessions/${state.sid}/images/${im.xref}" alt="Image ${im.xref}" />
        <div class="media-tile-label">${im.width}×${im.height}</div>
      `;
      tile.onclick = () => selectElement("image", im);
      wrap.appendChild(tile);
    });
  }

  el("elementFilterInput").addEventListener("input", renderElementsTree);

  function renderElementsTree() {
    const wrap = el("elementsTree");
    wrap.innerHTML = "";
    if (!state.pageData) return;
    const q = (el("elementFilterInput").value || "").trim().toLowerCase();
    const { ocgs, xobjects, text_spans, images, drawings, annotations, widgets } = state.pageData;

    if (ocgs && ocgs.length) {
      const grp = document.createElement("div");
      grp.className = "el-group";
      grp.innerHTML = `<div class="el-group-head"><span>Show or Hide Layers</span><span>${ocgs.length}</span></div>`;
      ocgs.forEach((o) => {
        if (q && !o.name.toLowerCase().includes(q)) return;
        const row = document.createElement("div");
        row.className = "el-item";
        row.innerHTML = `
          <span class="el-label">${escapeHtml(o.name)}</span>
          <button class="tiny-btn" data-t="1">${o.on ? "Hide" : "Show"}</button>
          <button class="tiny-btn" data-d="1">Del</button>
        `;
        row.querySelector("[data-t]").onclick = (ev) => {
          ev.stopPropagation();
          safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/ocg/toggle`, { xref: o.xref, visible: !o.on }, "Toggled layer", true));
        };
        row.querySelector("[data-d]").onclick = (ev) => {
          ev.stopPropagation();
          safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/watermarks/remove`, { ocg_xrefs: [o.xref] }, `Removed ${o.name}`, true));
        };
        grp.appendChild(row);
      });
      wrap.appendChild(grp);
    }

    const forms = (xobjects || []).filter((x) => x.subtype === "/Form");
    if (forms.length) {
      const grp = document.createElement("div");
      grp.className = "el-group";
      grp.innerHTML = `<div class="el-group-head"><span>Form Overlays</span><span>${forms.length}</span></div>`;
      forms.forEach((xo) => {
        const label = `${xo.name} ${xo.text_preview || ""}`;
        if (q && !label.toLowerCase().includes(q)) return;
        const row = document.createElement("div");
        row.className = "el-item";
        row.innerHTML = `<span class="el-label">${escapeHtml(label)}</span><button class="tiny-btn">Del</button>`;
        row.querySelector("button").onclick = () =>
          safeRun(() =>
            applyMutatingEndpoint(
              `/api/sessions/${state.sid}/watermarks/remove`,
              { xobject_objgens: [xo.objgen], xobject_names: [xo.name] },
              `Removed ${xo.name}`,
              true
            )
          );
        grp.appendChild(row);
      });
      wrap.appendChild(grp);
    }

    const addGroup = (title, items, kind, getLabel, getColor) => {
      const list = items.filter((it) => !q || getLabel(it).toLowerCase().includes(q));
      if (!list.length) return;
      const grp = document.createElement("div");
      grp.className = "el-group";
      grp.innerHTML = `<div class="el-group-head"><span>${title}</span><span>${list.length}</span></div>`;
      list.forEach((it) => {
        const isSel = state.selected && state.selected.kind === kind && state.selected.data.id === it.id;
        const row = document.createElement("div");
        row.className = "el-item" + (isSel ? " selected" : "");
        const col = getColor ? getColor(it) : null;
        row.innerHTML = `${col ? `<span class="swatch" style="background:${col}"></span>` : ""}<span class="el-label">${escapeHtml(getLabel(it))}</span>`;
        row.onclick = () => selectElement(kind, it);
        grp.appendChild(row);
      });
      wrap.appendChild(grp);
    };

    addGroup("Text", text_spans, "text", (s) => s.text, (s) => s.color);
    addGroup("Images", images, "image", (im) => `Image ${im.width}×${im.height}`);
    addGroup("Shapes & Vectors", drawings, "vector", (d) => `Shape #${d.index} (${d.type})`, (d) => d.fill || d.color);
    addGroup("Annotations", annotations, "annot", (a) => `${a.type_name}: ${a.content || "Note"}`, (a) => a.stroke_color || a.fill_color);
    addGroup("Forms", widgets, "widget", (w) => `${w.field_name}: ${w.field_value ?? ""}`);
  }

  // =========================================================
  // CANVA CONTEXTUAL FORMATTING TOOLBAR (Above Canvas)
  // =========================================================
  function renderContextToolbar() {
    const bar = el("contextToolbar");
    if (!state.pageData) {
      bar.innerHTML = "";
      return;
    }

    if (!state.selected) {
      bar.innerHTML = `
        <div class="ctx-group">
          <button id="ctxAddText" class="ctx-btn">+ Add Text</button>
          <button id="ctxAutoWm" class="ctx-btn">Auto-Remove Watermarks</button>
          <div class="ctx-sep"></div>
          <button id="ctxRotate" class="ctx-btn">Rotate 90°</button>
          <button id="ctxCrop" class="ctx-btn">Crop</button>
          <button id="ctxFlatten" class="ctx-btn">Flatten Forms</button>
        </div>
        <span class="ctx-label" style="margin-left:auto;">${Math.round(state.pageData.width)} × ${Math.round(state.pageData.height)} pt</span>
      `;
      el("ctxAddText").onclick = () => el("btnAddTextImmediate").click();
      el("ctxAutoWm").onclick = () => el("btnQuickStripWm").click();
      el("ctxRotate").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/rotate`, { page_index: state.pageIndex, delta_deg: 90 }, "Rotated page", true));
      el("ctxCrop").onclick = () => setTool("crop");
      el("ctxFlatten").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/flatten`, {}, "Flattened forms & annotations"));
      return;
    }

    const { kind, data } = state.selected;

    if (kind === "text") {
      bar.innerHTML = `
        <div class="ctx-group">
          <select id="ctxTextFont" class="ctx-select" title="Font family">
            <option value="helv">Sans (Helvetica)</option>
            <option value="tiro">Serif (Times)</option>
            <option value="cour">Mono (Courier)</option>
          </select>
          <button id="ctxSizeDown" class="ctx-btn" title="Decrease font size">−</button>
          <input id="ctxTextSize" type="number" step="0.5" min="4" class="ctx-num" value="${data.size}" title="Font size" />
          <button id="ctxSizeUp" class="ctx-btn" title="Increase font size">+</button>
          <input id="ctxTextColor" type="color" class="ctx-color" value="${data.color}" title="Text color" />
          <button id="ctxTextBold" class="ctx-btn ${data.bold ? "active" : ""}" title="Bold"><strong>B</strong></button>
          <button id="ctxTextItalic" class="ctx-btn ${data.italic ? "active" : ""}" title="Italic"><em>I</em></button>
        </div>
        <div class="ctx-sep"></div>
        <div class="ctx-group">
          <button id="ctxInlineEdit" class="ctx-btn">Edit Text</button>
          <button id="ctxDelText" class="ctx-btn danger">Delete</button>
        </div>
      `;
      const fLow = (data.font || "").toLowerCase();
      el("ctxTextFont").value = fLow.includes("times") || fLow.includes("ti") ? "tiro" : fLow.includes("cour") || fLow.includes("co") ? "cour" : "helv";

      const commitTextStyle = (overrides = {}) =>
        safeRun(() =>
          applyMutatingEndpoint(
            `/api/sessions/${state.sid}/text/edit`,
            {
              page_index: state.pageIndex,
              old_bbox: data.bbox,
              new_text: data.text,
              font: overrides.font ?? el("ctxTextFont").value,
              fontsize: overrides.fontsize ?? Number(el("ctxTextSize").value || data.size),
              color: overrides.color ?? el("ctxTextColor").value,
              bold: overrides.bold ?? data.bold,
              italic: overrides.italic ?? data.italic,
              angle: data.angle,
              old_text: data.text,
              old_angle: data.angle,
            },
            "Updated text style"
          )
        );

      el("ctxTextFont").onchange = () => commitTextStyle();
      el("ctxTextSize").onchange = () => commitTextStyle();
      el("ctxSizeDown").onclick = () => commitTextStyle({ fontsize: Math.max(5, Number(data.size) - 1) });
      el("ctxSizeUp").onclick = () => commitTextStyle({ fontsize: Number(data.size) + 1 });
      el("ctxTextColor").onchange = () => commitTextStyle();
      el("ctxTextBold").onclick = () => commitTextStyle({ bold: !data.bold });
      el("ctxTextItalic").onclick = () => commitTextStyle({ italic: !data.italic });
      el("ctxInlineEdit").onclick = () => openInlineTextEditor(data);
      el("ctxDelText").onclick = () =>
        safeRun(() =>
          applyMutatingEndpoint(
            `/api/sessions/${state.sid}/text/delete`,
            { page_index: state.pageIndex, bbox: data.bbox, exact_text: data.text, angle: data.angle },
            "Deleted text"
          )
        );
    } else if (kind === "image") {
      bar.innerHTML = `
        <div class="ctx-group">
          <button id="ctxImgReplace" class="ctx-btn">Replace Image</button>
          <button id="ctxImgFlip" class="ctx-btn">Flip Horizontal</button>
          <button id="ctxImgGray" class="ctx-btn">Grayscale</button>
          <a class="ctx-btn" href="/api/sessions/${state.sid}/images/${data.xref}?download=1" style="text-decoration:none;">Download</a>
        </div>
        <div class="ctx-sep"></div>
        <button id="ctxImgDel" class="ctx-btn danger">Delete</button>
      `;
      el("ctxImgReplace").onclick = () => el("replaceImageInput").click();
      el("ctxImgFlip").onclick = () =>
        safeRun(() =>
          applyMutatingEndpoint(
            `/api/sessions/${state.sid}/images/transform`,
            { page_index: state.pageIndex, xref: data.xref, old_bbox: data.bbox, new_bbox: data.bbox, flip_h: true },
            "Flipped image"
          )
        );
      el("ctxImgGray").onclick = () =>
        safeRun(() =>
          applyMutatingEndpoint(
            `/api/sessions/${state.sid}/images/transform`,
            { page_index: state.pageIndex, xref: data.xref, old_bbox: data.bbox, new_bbox: data.bbox, grayscale: true },
            "Converted to grayscale"
          )
        );
      el("ctxImgDel").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/images/delete`, { page_index: state.pageIndex, bbox: data.bbox, xref: data.xref }, "Deleted image"));
    } else if (kind === "vector") {
      bar.innerHTML = `
        <div class="ctx-group">
          <span class="ctx-label">Stroke</span>
          <input id="ctxVecStroke" type="color" class="ctx-color" value="${data.color || "#000000"}" />
          <span class="ctx-label">Fill</span>
          <input id="ctxVecFill" type="color" class="ctx-color" value="${data.fill || "#ffffff"}" />
          <label class="canva-check"><input id="ctxVecNoFill" type="checkbox" ${!data.fill ? "checked" : ""} /> No Fill</label>
          <span class="ctx-label">Width</span>
          <input id="ctxVecW" type="number" step="0.5" min="0.2" class="ctx-num" value="${data.width}" />
        </div>
        <div class="ctx-sep"></div>
        <button id="ctxVecDel" class="ctx-btn danger">Delete</button>
      `;
      const commitVec = () =>
        safeRun(() =>
          applyMutatingEndpoint(
            `/api/sessions/${state.sid}/vectors/edit`,
            {
              page_index: state.pageIndex,
              drawing_index: data.index,
              old_bbox: data.bbox,
              new_bbox: data.bbox,
              stroke_color: el("ctxVecStroke").value,
              fill_color: el("ctxVecNoFill").checked ? "none" : el("ctxVecFill").value,
              stroke_width: Number(el("ctxVecW").value),
            },
            "Updated shape"
          )
        );
      el("ctxVecStroke").onchange = commitVec;
      el("ctxVecFill").onchange = () => {
        el("ctxVecNoFill").checked = false;
        commitVec();
      };
      el("ctxVecNoFill").onchange = commitVec;
      el("ctxVecW").onchange = commitVec;
      el("ctxVecDel").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/vectors/delete`, { page_index: state.pageIndex, bbox: data.bbox }, "Deleted shape"));
    } else if (kind === "annot") {
      bar.innerHTML = `
        <div class="ctx-group">
          <span class="ctx-label">${escapeHtml(data.type_name)} Annotation</span>
          <input id="ctxAnnColor" type="color" class="ctx-color" value="${data.stroke_color || "#fef08a"}" />
        </div>
        <div class="ctx-sep"></div>
        <button id="ctxAnnDel" class="ctx-btn danger">Delete</button>
      `;
      el("ctxAnnColor").onchange = () =>
        safeRun(() =>
          applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/update`, { page_index: state.pageIndex, xref: data.xref, color: el("ctxAnnColor").value }, "Updated annotation")
        );
      el("ctxAnnDel").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/delete`, { page_index: state.pageIndex, xref: data.xref }, "Deleted annotation"));
    } else if (kind === "widget") {
      bar.innerHTML = `
        <div class="ctx-group">
          <span class="ctx-label">Form Field: ${escapeHtml(data.field_name)}</span>
          <button id="ctxWidFlat" class="ctx-btn">Flatten Forms</button>
        </div>
      `;
      el("ctxWidFlat").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/flatten`, { annots: false, widgets: true }, "Flattened form fields"));
    }
  }

  // =========================================================
  // RIGHT PROPERTIES PANEL (Detailed Controls)
  // =========================================================
  function renderInspector() {
    const panel = el("inspectorContent");
    if (!state.pageData) return;

    if (!state.selected) {
      panel.innerHTML = `
        <div class="canva-card">
          <div class="canva-card-title">Page Summary</div>
          <p class="canva-hint">Page ${state.pageIndex + 1} · ${Math.round(state.pageData.width)} × ${Math.round(state.pageData.height)} pt</p>
          <button id="inspAutoWm" class="btn-canva-primary full-w">Auto-Remove Watermarks</button>
          <div class="canva-btn-pair">
            <button id="inspAddText" class="btn-canva-subtle">+ Text Box</button>
            <button id="inspAddNote" class="btn-canva-subtle">+ Sticky Note</button>
          </div>
          <div class="canva-btn-pair">
            <button id="inspRotate" class="btn-canva-subtle">Rotate 90°</button>
            <button id="inspFlatten" class="btn-canva-subtle">Flatten</button>
          </div>
        </div>
        <div class="canva-card">
          <div class="canva-card-title">Quick Tips</div>
          <p class="canva-hint">
            • <strong>Double-click</strong> any text to edit inline.<br>
            • <strong>Click</strong> any image, shape, or form field to format in the top toolbar.<br>
            • <strong>Drag corners</strong> to resize, or press <strong>Delete</strong> to remove.
          </p>
        </div>
      `;
      el("inspAutoWm").onclick = () => el("btnQuickStripWm").click();
      el("inspAddText").onclick = () => el("btnAddTextImmediate").click();
      el("inspAddNote").onclick = () => el("btnQuickAddNote").click();
      el("inspRotate").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/rotate`, { page_index: state.pageIndex, delta_deg: 90 }, "Rotated page", true));
      el("inspFlatten").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/flatten`, {}, "Flattened forms & annotations"));
      return;
    }

    const { kind, data } = state.selected;

    if (kind === "text") {
      panel.innerHTML = `
        <div class="canva-card">
          <div class="canva-card-title">Text Properties</div>
          <textarea id="edTextVal" class="canva-input" rows="3">${escapeHtml(data.text)}</textarea>
          <div class="canva-row-2">
            <label class="canva-label">Font
              <select id="edTextFont" class="canva-input">
                <option value="helv">Sans (Helvetica)</option>
                <option value="tiro">Serif (Times)</option>
                <option value="cour">Mono (Courier)</option>
              </select>
            </label>
            <label class="canva-label">Size <input id="edTextSize" type="number" step="0.5" min="4" class="canva-input" value="${data.size}" /></label>
          </div>
          <div class="canva-row-2">
            <label class="canva-label">Color <input id="edTextColor" type="color" value="${data.color}" /></label>
            <label class="canva-label">Angle (°) <input id="edTextAngle" type="number" step="1" class="canva-input" value="${data.angle}" /></label>
          </div>
          <div class="canva-row-2">
            <label class="canva-check"><input id="edTextBold" type="checkbox" ${data.bold ? "checked" : ""} /> Bold</label>
            <label class="canva-check"><input id="edTextItalic" type="checkbox" ${data.italic ? "checked" : ""} /> Italic</label>
          </div>
          <div class="canva-row-2">
            <label class="canva-label">X <input id="edTextX" type="number" class="canva-input" value="${data.bbox[0]}" /></label>
            <label class="canva-label">Y <input id="edTextY" type="number" class="canva-input" value="${data.bbox[1]}" /></label>
          </div>
          <div class="canva-btn-pair">
            <button id="btnApplyTextEdit" class="btn-canva-primary">Apply</button>
            <button id="btnDeleteText" class="btn-canva-danger">Delete</button>
          </div>
        </div>
      `;
      const fLow = (data.font || "").toLowerCase();
      el("edTextFont").value = fLow.includes("times") || fLow.includes("ti") ? "tiro" : fLow.includes("cour") || fLow.includes("co") ? "cour" : "helv";
      el("btnApplyTextEdit").onclick = () =>
        safeRun(() => {
          const xVal = el("edTextX").value === "" ? data.bbox[0] : Number(el("edTextX").value);
          const yVal = el("edTextY").value === "" ? data.bbox[1] : Number(el("edTextY").value);
          const dx = xVal - data.bbox[0];
          const dy = yVal - data.bbox[1];
          return applyMutatingEndpoint(
            `/api/sessions/${state.sid}/text/edit`,
            {
              page_index: state.pageIndex,
              old_bbox: data.bbox,
              new_bbox: [data.bbox[0] + dx, data.bbox[1] + dy, data.bbox[2] + dx, data.bbox[3] + dy],
              new_text: el("edTextVal").value,
              font: el("edTextFont").value,
              fontsize: Math.max(4, Number(el("edTextSize").value || data.size)),
              color: el("edTextColor").value,
              bold: el("edTextBold").checked,
              italic: el("edTextItalic").checked,
              angle: Number(el("edTextAngle").value || 0),
              old_text: data.text,
              old_angle: data.angle,
            },
            "Updated text"
          );
        });
      el("btnDeleteText").onclick = () =>
        safeRun(() =>
          applyMutatingEndpoint(
            `/api/sessions/${state.sid}/text/delete`,
            { page_index: state.pageIndex, bbox: data.bbox, exact_text: data.text, angle: data.angle },
            "Deleted text"
          )
        );
    } else if (kind === "image") {
      const w = Math.round(data.bbox[2] - data.bbox[0]);
      const h = Math.round(data.bbox[3] - data.bbox[1]);
      panel.innerHTML = `
        <div class="canva-card">
          <div class="canva-card-title">Image Properties</div>
          <div style="background:#ffffff;padding:8px;border-radius:8px;border:1px solid var(--border);text-align:center;">
            <img src="/api/sessions/${state.sid}/images/${data.xref}" style="max-width:100%;max-height:110px;object-fit:contain;" />
          </div>
          <div class="canva-row-2">
            <label class="canva-label">X <input id="edImgX" type="number" class="canva-input" value="${data.bbox[0]}" /></label>
            <label class="canva-label">Y <input id="edImgY" type="number" class="canva-input" value="${data.bbox[1]}" /></label>
            <label class="canva-label">W <input id="edImgW" type="number" class="canva-input" value="${w}" /></label>
            <label class="canva-label">H <input id="edImgH" type="number" class="canva-input" value="${h}" /></label>
          </div>
          <div class="canva-row-2">
            <label class="canva-label">Opacity <input id="edImgOpacity" type="number" min="0.05" max="1" step="0.05" class="canva-input" value="1" /></label>
            <label class="canva-label">Rotate (°) <input id="edImgAngle" type="number" step="15" class="canva-input" value="0" /></label>
            <label class="canva-label">Bright <input id="edImgBright" type="number" min="0.2" max="2" step="0.1" class="canva-input" value="1" /></label>
            <label class="canva-label">Contrast <input id="edImgContrast" type="number" min="0.2" max="2" step="0.1" class="canva-input" value="1" /></label>
          </div>
          <div class="canva-row-2">
            <label class="canva-check"><input id="edImgFlipH" type="checkbox" /> Flip Horiz</label>
            <label class="canva-check"><input id="edImgFlipV" type="checkbox" /> Flip Vert</label>
          </div>
          <label class="canva-check"><input id="edImgGray" type="checkbox" /> Grayscale</label>
          <div class="canva-btn-pair">
            <button id="btnApplyImgEdit" class="btn-canva-primary">Apply</button>
            <button id="btnReplaceImg" class="btn-canva-subtle">Replace</button>
          </div>
          <div class="canva-btn-pair">
            <a class="btn-canva-subtle" href="/api/sessions/${state.sid}/images/${data.xref}?download=1" style="text-decoration:none;justify-content:center;">Save Image</a>
            <button id="btnDeleteImg" class="btn-canva-danger">Delete</button>
          </div>
        </div>
      `;
      el("btnApplyImgEdit").onclick = () =>
        safeRun(() => {
          const nx = el("edImgX").value === "" ? data.bbox[0] : Number(el("edImgX").value);
          const ny = el("edImgY").value === "" ? data.bbox[1] : Number(el("edImgY").value);
          const nw = Math.max(8, Number(el("edImgW").value || w));
          const nh = Math.max(8, Number(el("edImgH").value || h));
          return applyMutatingEndpoint(
            `/api/sessions/${state.sid}/images/transform`,
            {
              page_index: state.pageIndex,
              xref: data.xref,
              old_bbox: data.bbox,
              new_bbox: [nx, ny, nx + nw, ny + nh],
              angle: Number(el("edImgAngle").value || 0),
              opacity: Number(el("edImgOpacity").value || 1),
              brightness: Number(el("edImgBright").value || 1),
              contrast: Number(el("edImgContrast").value || 1),
              flip_h: el("edImgFlipH").checked,
              flip_v: el("edImgFlipV").checked,
              grayscale: el("edImgGray").checked,
            },
            "Updated image"
          );
        });
      el("btnReplaceImg").onclick = () => el("replaceImageInput").click();
      el("btnDeleteImg").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/images/delete`, { page_index: state.pageIndex, bbox: data.bbox, xref: data.xref }, "Deleted image"));
    } else if (kind === "vector") {
      const w = Math.round(data.bbox[2] - data.bbox[0]);
      const h = Math.round(data.bbox[3] - data.bbox[1]);
      panel.innerHTML = `
        <div class="canva-card">
          <div class="canva-card-title">Shape #${data.index}</div>
          <div class="canva-row-2">
            <label class="canva-label">Stroke <input id="edVecStroke" type="color" value="${data.color || "#000000"}" /></label>
            <label class="canva-label">Fill <input id="edVecFill" type="color" value="${data.fill || "#ffffff"}" /></label>
          </div>
          <div class="canva-row-2">
            <label class="canva-check"><input id="edVecNoStroke" type="checkbox" ${!data.color ? "checked" : ""} /> No Stroke</label>
            <label class="canva-check"><input id="edVecNoFill" type="checkbox" ${!data.fill ? "checked" : ""} /> No Fill</label>
          </div>
          <div class="canva-row-2">
            <label class="canva-label">Width <input id="edVecWidth" type="number" step="0.5" min="0.2" class="canva-input" value="${data.width}" /></label>
            <label class="canva-label">Opacity <input id="edVecOpacity" type="number" step="0.05" min="0.05" max="1" class="canva-input" value="${data.fill_opacity}" /></label>
          </div>
          <div class="canva-row-2">
            <label class="canva-label">X <input id="edVecX" type="number" class="canva-input" value="${data.bbox[0]}" /></label>
            <label class="canva-label">Y <input id="edVecY" type="number" class="canva-input" value="${data.bbox[1]}" /></label>
            <label class="canva-label">W <input id="edVecW" type="number" class="canva-input" value="${w}" /></label>
            <label class="canva-label">H <input id="edVecH" type="number" class="canva-input" value="${h}" /></label>
          </div>
          <div class="canva-btn-pair">
            <button id="btnApplyVecEdit" class="btn-canva-primary">Apply</button>
            <button id="btnDeleteVec" class="btn-canva-danger">Delete</button>
          </div>
        </div>
      `;
      el("btnApplyVecEdit").onclick = () =>
        safeRun(() => {
          const nx = el("edVecX").value === "" ? data.bbox[0] : Number(el("edVecX").value);
          const ny = el("edVecY").value === "" ? data.bbox[1] : Number(el("edVecY").value);
          const nw = Math.max(2, Number(el("edVecW").value || w));
          const nh = Math.max(2, Number(el("edVecH").value || h));
          return applyMutatingEndpoint(
            `/api/sessions/${state.sid}/vectors/edit`,
            {
              page_index: state.pageIndex,
              drawing_index: data.index,
              old_bbox: data.bbox,
              new_bbox: [nx, ny, nx + nw, ny + nh],
              stroke_color: el("edVecNoStroke").checked ? "none" : el("edVecStroke").value,
              fill_color: el("edVecNoFill").checked ? "none" : el("edVecFill").value,
              stroke_width: Number(el("edVecWidth").value || data.width),
              opacity: Number(el("edVecOpacity").value || 1),
            },
            "Updated shape"
          );
        });
      el("btnDeleteVec").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/vectors/delete`, { page_index: state.pageIndex, bbox: data.bbox }, "Deleted shape"));
    } else if (kind === "annot") {
      panel.innerHTML = `
        <div class="canva-card">
          <div class="canva-card-title">Annotation (${escapeHtml(data.type_name)})</div>
          <textarea id="edAnnContent" class="canva-input" rows="3">${escapeHtml(data.content)}</textarea>
          <div class="canva-row-2">
            <label class="canva-label">Color <input id="edAnnColor" type="color" value="${data.stroke_color || "#fef08a"}" /></label>
            <label class="canva-label">Opacity <input id="edAnnOpacity" type="number" min="0.1" max="1" step="0.05" class="canva-input" value="${data.opacity}" /></label>
          </div>
          <div class="canva-btn-pair">
            <button id="btnApplyAnn" class="btn-canva-primary">Apply</button>
            <button id="btnDeleteAnn" class="btn-canva-danger">Delete</button>
          </div>
        </div>
      `;
      el("btnApplyAnn").onclick = () =>
        safeRun(() =>
          applyMutatingEndpoint(
            `/api/sessions/${state.sid}/annotations/update`,
            {
              page_index: state.pageIndex,
              xref: data.xref,
              content: el("edAnnContent").value,
              color: el("edAnnColor").value,
              opacity: Number(el("edAnnOpacity").value || 1),
            },
            "Updated annotation"
          )
        );
      el("btnDeleteAnn").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/delete`, { page_index: state.pageIndex, xref: data.xref }, "Deleted annotation"));
    } else if (kind === "widget") {
      const isBool = data.field_type_string === "CheckBox" || typeof data.field_value === "boolean";
      panel.innerHTML = `
        <div class="canva-card">
          <div class="canva-card-title">Form Field: ${escapeHtml(data.field_name)}</div>
          ${
            isBool
              ? `<label class="canva-check"><input id="edWidCheck" type="checkbox" ${data.field_value ? "checked" : ""} /> Checked</label>`
              : `<input id="edWidText" class="canva-input" value="${escapeHtml(data.field_value ?? "")}" />`
          }
          <div class="canva-btn-pair">
            <button id="btnSaveWid" class="btn-canva-primary">Save</button>
            <button id="btnFlattenWid" class="btn-canva-subtle">Flatten</button>
          </div>
        </div>
      `;
      el("btnSaveWid").onclick = () =>
        safeRun(() => {
          const val = isBool ? el("edWidCheck").checked : el("edWidText").value;
          return applyMutatingEndpoint(`/api/sessions/${state.sid}/widgets/update`, { page_index: state.pageIndex, xref: data.xref, value: val }, "Updated form field");
        });
      el("btnFlattenWid").onclick = () =>
        safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/flatten`, { annots: false, widgets: true }, "Flattened form fields"));
    }
  }

  // =========================================================
  // WATERMARK SCANNER & REMOVER
  // =========================================================
  el("btnScanWatermarks").onclick = () => safeRun(() => scanWatermarks());

  async function scanWatermarks() {
    if (!state.sid) return;
    const data = await apiJson(`/api/sessions/${state.sid}/watermarks`);
    state.watermarks = data.candidates || [];
    const list = el("watermarkList");
    list.innerHTML = "";
    if (!state.watermarks.length) {
      list.innerHTML = `<div class="canva-hint">No obvious structural watermarks detected.</div>`;
      el("btnRemoveSelectedWm").disabled = true;
      return;
    }

    state.watermarks.forEach((c) => {
      const item = document.createElement("label");
      item.className = "wm-item";
      const pct = Math.round((c.confidence || 0) * 100);
      item.innerHTML = `
        <input type="checkbox" class="wm-check" data-wmid="${escapeHtml(c.id)}" ${c.recommended ? "checked" : ""} />
        <div style="flex:1;min-width:0;">
          <div class="wm-item-title"><span class="badge ${pct >= 70 ? "badge-high" : ""}">${c.category.toUpperCase()} ${pct}%</span>${escapeHtml(c.title)}</div>
          <div class="wm-item-detail">${escapeHtml(c.detail)}</div>
        </div>
      `;
      list.appendChild(item);
    });
    el("btnRemoveSelectedWm").disabled = false;
  }

  el("btnRemoveSelectedWm").onclick = () =>
    safeRun(async () => {
      if (!state.sid) return;
      const checkedIds = new Set(Array.from(document.querySelectorAll(".wm-check:checked")).map((cb) => cb.dataset.wmid));
      const chosen = state.watermarks.filter((w) => checkedIds.has(w.id));
      if (!chosen.length) {
        showToast("Check at least one watermark item", true);
        return;
      }
      const plan = { annot_xrefs: [], ocg_xrefs: [], xobject_objgens: [], xobject_names: [], image_xrefs: [], text_exact: [] };
      let wantsTint = false;
      chosen.forEach((c) => {
        const p = c.payload || {};
        if (c.category === "annotation" && p.xref) plan.annot_xrefs.push(p.xref);
        else if (c.category === "ocg" && p.ocg_xref) plan.ocg_xrefs.push(p.ocg_xref);
        else if (c.category === "xobject") {
          if (p.objgen) plan.xobject_objgens.push(p.objgen);
          (p.names || []).forEach((n) => plan.xobject_names.push(n));
        } else if (c.category === "image" && p.image_xref) plan.image_xrefs.push(p.image_xref);
        else if ((c.category === "text" || c.category === "repeated_text") && p.text) plan.text_exact.push(p.text);
        else if (c.category === "scanned_raster") wantsTint = true;
      });
      if (wantsTint) {
        plan.raster_cleanup = { enabled: true, mode: "tint", tint_strength: Number(el("tintStrengthSlider").value) };
      }
      await applyMutatingEndpoint(`/api/sessions/${state.sid}/watermarks/remove`, plan, "Removed selected watermarks", true);
      await scanWatermarks();
    });

  el("btnQuickStripWm").onclick = () =>
    safeRun(async () => {
      if (!state.sid) return;
      const data = await apiJson(`/api/sessions/${state.sid}/watermarks`);
      const cands = data.candidates || [];
      const plan = {
        annot_xrefs: [],
        ocg_xrefs: [],
        xobject_objgens: [],
        image_xrefs: [],
        text_exact: [],
        remove_watermark_annots: true,
        remove_all_faint_or_diag: true,
      };
      cands.forEach((c) => {
        if (!c.recommended) return;
        const p = c.payload || {};
        if (c.category === "ocg" && p.ocg_xref) plan.ocg_xrefs.push(p.ocg_xref);
        if (c.category === "xobject" && p.objgen) plan.xobject_objgens.push(p.objgen);
        if (c.category === "image" && p.image_xref) plan.image_xrefs.push(p.image_xref);
        if (c.category === "annotation" && p.xref) plan.annot_xrefs.push(p.xref);
        if ((c.category === "text" || c.category === "repeated_text") && p.text) plan.text_exact.push(p.text);
      });
      await applyMutatingEndpoint(`/api/sessions/${state.sid}/watermarks/remove`, plan, "Auto-removed watermarks", true);
      await scanWatermarks();
    });

  el("btnApplyCustomWm").onclick = () =>
    safeRun(async () => {
      if (!state.sid) return;
      const scope = el("wmScopeSelect").value;
      await applyMutatingEndpoint(
        `/api/sessions/${state.sid}/watermarks/remove`,
        {
          pages: scope === "current" ? [state.pageIndex] : null,
          text_regex: el("wmCustomRegex").value.trim() || null,
          remove_diagonal_text: el("wmRuleDiag").checked,
          remove_watermark_annots: el("wmRuleAnnots").checked,
          max_text_opacity: el("wmRuleOpacityCheck").checked ? Number(el("wmRuleOpacityVal").value) : null,
          min_text_luminance: el("wmRuleLumaCheck").checked ? 0.62 : null,
        },
        "Applied watermark filter",
        scope !== "current"
      );
      await scanWatermarks();
    });

  el("tintStrengthSlider").oninput = () => {
    el("tintStrengthVal").textContent = el("tintStrengthSlider").value;
  };
  el("btnCleanScannedTint").onclick = () =>
    state.sid &&
    safeRun(() =>
      applyMutatingEndpoint(
        `/api/sessions/${state.sid}/watermarks/remove`,
        { pages: [state.pageIndex], raster_cleanup: { enabled: true, mode: "tint", tint_strength: Number(el("tintStrengthSlider").value), pages: [state.pageIndex] } },
        "Cleaned scanned watermark"
      )
    );
  el("btnCleanScannedAll").onclick = () =>
    state.sid &&
    safeRun(() =>
      applyMutatingEndpoint(
        `/api/sessions/${state.sid}/watermarks/remove`,
        { raster_cleanup: { enabled: true, mode: "tint", tint_strength: Number(el("tintStrengthSlider").value) } },
        "Cleaned all scanned pages",
        true
      )
    );

  el("btnToggleInpaintTool").onclick = () => setTool("inpaint");
  el("btnClearInpaintMask").onclick = () => {
    state.inpaintStrokes = [];
    el("btnApplyInpaintMask").disabled = true;
    renderOverlay();
  };
  el("btnApplyInpaintMask").onclick = () =>
    safeRun(async () => {
      if (!state.sid || !state.inpaintStrokes.length) return;
      const strokes = state.inpaintStrokes;
      state.inpaintStrokes = [];
      el("btnApplyInpaintMask").disabled = true;
      await applyMutatingEndpoint(
        `/api/sessions/${state.sid}/watermarks/remove`,
        { pages: [state.pageIndex], raster_cleanup: { enabled: true, mode: "inpaint", inpaint_strokes_norm: strokes, pages: [state.pageIndex] } },
        "Applied brush eraser"
      );
      setTool("select");
    });

  // Sticky Note Modal Trigger
  el("btnQuickAddNote").onclick = () =>
    safeRun(async () => {
      if (!state.sid) return;
      const note = await openDialogModal({
        title: "Add Sticky Note",
        label: "Note content",
        initialValue: "Review this section",
        multiline: true,
        confirmText: "Add Note",
      });
      if (!note || !note.trim()) return;
      await applyMutatingEndpoint(
        `/api/sessions/${state.sid}/annotations/add`,
        { page_index: state.pageIndex, annot_type: "note", bbox: [48, 48, 72, 72], content: note.trim() },
        "Added sticky note"
      );
    });

  // =========================================================
  // PRO TOOLS, UPLOAD, INLINE RENAME, UNDO/REDO, ZOOM, EXPORT
  // =========================================================
  el("btnToolRotate90").onclick = () =>
    state.sid && safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/rotate`, { page_index: state.pageIndex, delta_deg: 90 }, "Rotated page", true));
  el("btnExtractCurrentPage").onclick = () =>
    state.sid &&
    safeRun(async () => {
      setBusy(true);
      try {
        const res = await fetch(`/api/sessions/${state.sid}/pages/extract`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pages: [state.pageIndex] }),
        });
        if (!res.ok) throw new Error("Could not extract page");
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `page_${state.pageIndex + 1}_${state.doc?.filename || "document.pdf"}`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        showToast(`Exported page ${state.pageIndex + 1}`);
      } finally {
        setBusy(false);
      }
    });
  el("btnOcrSearchable").onclick = () =>
    state.sid && safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/ocr`, { page_index: state.pageIndex, mode: "searchable" }, "Made page searchable"));
  el("btnOcrEditable").onclick = () =>
    state.sid && safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/ocr`, { page_index: state.pageIndex, mode: "editable" }, "Converted to editable text"));
  el("btnSaveMetadata").onclick = () =>
    state.sid &&
    safeRun(() =>
      applyMutatingEndpoint(
        `/api/sessions/${state.sid}/metadata`,
        {
          title: el("metaTitle").value,
          author: el("metaAuthor").value,
          subject: el("metaSubject").value,
          keywords: el("metaKeywords").value,
        },
        "Saved metadata"
      )
    );

  el("btnLoadRawStream").onclick = () =>
    safeRun(async () => {
      if (!state.sid) return;
      const data = await apiJson(`/api/sessions/${state.sid}/pages/${state.pageIndex}/stream`);
      el("rawStreamEditor").value = data.stream || "";
      showToast("Loaded PDF stream");
    });
  el("btnSaveRawStream").onclick = () =>
    state.sid && safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/${state.pageIndex}/stream`, { stream: el("rawStreamEditor").value }, "Updated raw stream"));

  async function uploadPdfFile(file) {
    const fd = new FormData();
    fd.append("file", file);
    const doc = await apiJson("/api/sessions/upload", { method: "POST", body: fd });
    await enterStudioWithDoc(doc, false, true);
    if (state.pendingHomeRail) {
      activateRail(state.pendingHomeRail, false);
      state.pendingHomeRail = null;
    }
    await scanWatermarks();
    showToast(`Opened ${file.name}`);
  }

  async function createBlankProject() {
    const doc = await apiJson("/api/sessions/blank", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    await enterStudioWithDoc(doc, false, true);
    activateRail("text", false);
    showToast("Created blank PDF");
  }

  async function loadDemo(kind) {
    const doc = await apiJson("/api/sessions/demo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind }),
    });
    await enterStudioWithDoc(doc, false, true);
    await scanWatermarks();
    showToast(kind === "scanned" ? "Loaded scanned demo" : "Loaded watermarked demo");
  }

  el("openPdfInput").onchange = (ev) => {
    if (ev.target.files[0]) safeRun(() => uploadPdfFile(ev.target.files[0]));
    ev.target.value = "";
  };

  // Inline Header Rename (Zero prompt())
  el("docNamePill").onclick = () => {
    if (!state.sid || !state.doc) return;
    const titleSpan = el("docTitleText");
    const input = el("docTitleInlineInput");
    if (!input.classList.contains("hidden")) return;
    input.value = state.doc.filename;
    titleSpan.classList.add("hidden");
    input.classList.remove("hidden");
    input.focus();
    input.select();

    const finishRename = async (commit) => {
      const next = input.value.trim();
      input.classList.add("hidden");
      titleSpan.classList.remove("hidden");
      input.onblur = null;
      input.onkeydown = null;
      if (!commit || !next || next === state.doc.filename) return;
      await safeRun(async () => {
        const res = await apiJson(`/api/projects/${state.sid}/rename`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: next }),
        });
        state.doc.filename = res.project.filename;
        titleSpan.textContent = res.project.filename;
        showToast("Renamed document");
      });
    };

    input.onblur = () => finishRename(true);
    input.onkeydown = (kev) => {
      if (kev.key === "Enter") {
        kev.preventDefault();
        finishRename(true);
      } else if (kev.key === "Escape") {
        kev.preventDefault();
        finishRename(false);
      }
    };
  };

  el("btnExportPdf").onclick = () => {
    if (state.sid) window.location.href = `/api/sessions/${state.sid}/download`;
  };

  el("btnUndo").onclick = () =>
    safeRun(async () => {
      if (!state.sid) return;
      const doc = await apiJson(`/api/sessions/${state.sid}/undo`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ page_index: state.pageIndex }),
      });
      await enterStudioWithDoc(doc, true, true);
      showToast("Undid last action");
    });

  el("btnRedo").onclick = () =>
    safeRun(async () => {
      if (!state.sid) return;
      const doc = await apiJson(`/api/sessions/${state.sid}/redo`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ page_index: state.pageIndex }),
      });
      await enterStudioWithDoc(doc, true, true);
      showToast("Redid action");
    });

  el("btnInsertBlankPage").onclick = () =>
    state.sid && safeRun(() => applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/insert_blank`, { insert_at: state.pageIndex + 1 }, "Added blank page", true));

  el("mergePdfSideInput").onchange = (ev) => {
    const file = ev.target.files[0];
    ev.target.value = "";
    if (!state.sid || !file) return;
    safeRun(async () => {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("active_page", String(state.pageIndex));
      const resp = await apiJson(`/api/sessions/${state.sid}/pages/merge`, { method: "POST", body: fd });
      await enterStudioWithDoc({ ...resp.doc, page_data: resp.page_data }, true, true);
      showToast("Merged PDF");
    });
  };

  el("addImageInput").onchange = (ev) => {
    if (!ev.target.files[0]) return;
    state.pendingImageFile = ev.target.files[0];
    ev.target.value = "";
    setTool("add_image");
    showToast("Click or drag on the page to place your image");
  };

  el("replaceImageInput").onchange = (ev) => {
    const file = ev.target.files[0];
    ev.target.value = "";
    if (!state.sid || !state.selected || state.selected.kind !== "image" || !file) return;
    safeRun(async () => {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("page_index", String(state.pageIndex));
      fd.append("active_page", String(state.pageIndex));
      fd.append("xref", String(state.selected.data.xref));
      const b = state.selected.data.bbox;
      fd.append("x0", String(b[0]));
      fd.append("y0", String(b[1]));
      fd.append("x1", String(b[2]));
      fd.append("y1", String(b[3]));
      const resp = await apiJson(`/api/sessions/${state.sid}/images/replace`, { method: "POST", body: fd });
      await enterStudioWithDoc({ ...resp.doc, page_data: resp.page_data }, true, false);
      showToast("Replaced image");
    });
  };

  // Zoom controls
  el("btnZoomIn").onclick = () => {
    state.zoom = Math.min(3.0, +(state.zoom + 0.15).toFixed(2));
    updateStageDimensions();
    renderPageImage();
  };
  el("btnZoomOut").onclick = () => {
    state.zoom = Math.max(0.35, +(state.zoom - 0.15).toFixed(2));
    updateStageDimensions();
    renderPageImage();
  };
  el("btnZoomFit").onclick = () => {
    state.zoom = 1.0;
    refitCanvas();
    renderPageImage();
  };

  // Global drag & drop PDF onto window
  window.addEventListener("dragover", (ev) => ev.preventDefault());
  window.addEventListener("drop", (ev) => {
    ev.preventDefault();
    if (ev.target.closest("#startDropCard")) return;
    const f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
    if (f && f.name.toLowerCase().endsWith(".pdf")) {
      safeRun(() => uploadPdfFile(f));
    }
  });

  window.addEventListener("resize", () => refitCanvas());

  window.addEventListener("keydown", async (ev) => {
    if (!el("appModalBackdrop").classList.contains("hidden")) return;
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    const editingField = ["INPUT", "TEXTAREA", "SELECT"].includes(tag);
    if (state.view !== "studio") return;

    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z" && !editingField) {
      ev.preventDefault();
      if (!el("btnUndo").disabled) el("btnUndo").click();
      return;
    }
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "y" && !editingField) {
      ev.preventDefault();
      if (!el("btnRedo").disabled) el("btnRedo").click();
      return;
    }
    if ((ev.key === "Delete" || ev.key === "Backspace") && !editingField && state.selected && state.sid) {
      ev.preventDefault();
      const { kind, data } = state.selected;
      safeRun(async () => {
        if (kind === "text") {
          await applyMutatingEndpoint(`/api/sessions/${state.sid}/text/delete`, { page_index: state.pageIndex, bbox: data.bbox, exact_text: data.text, angle: data.angle }, "Deleted text");
        } else if (kind === "image") {
          await applyMutatingEndpoint(`/api/sessions/${state.sid}/images/delete`, { page_index: state.pageIndex, bbox: data.bbox, xref: data.xref }, "Deleted image");
        } else if (kind === "vector") {
          await applyMutatingEndpoint(`/api/sessions/${state.sid}/vectors/delete`, { page_index: state.pageIndex, bbox: data.bbox }, "Deleted shape");
        } else if (kind === "annot") {
          await applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/delete`, { page_index: state.pageIndex, xref: data.xref }, "Deleted annotation");
        }
      });
    }
  });

  // Boot
  const initSid = document.body.dataset.initialSession;
  if (initSid) {
    apiJson(`/api/sessions/${initSid}/info?include_page=1`)
      .then((doc) => enterStudioWithDoc(doc, false, true))
      .then(() => scanWatermarks())
      .catch((e) => {
        showToast(e.message, true);
        showStartScreen();
      });
  } else {
    showStartScreen();
  }
})();
