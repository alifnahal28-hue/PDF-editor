(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  const state = {
    sid: null,
    doc: null,
    pageIndex: 0,
    pageData: null,
    zoom: 1.0,
    fitScale: 1.0,
    tool: "select",
    overlayFilter: "all",
    selected: null, // { kind: 'text'|'image'|'vector'|'annot'|'widget', data: ... }
    watermarks: [],
    inpaintStrokes: [], // array of [[nx, ny], ...]
    pendingImageFile: null,
    dragState: null,
  };

  const el = (id) => document.getElementById(id);

  function showToast(msg, isError = false) {
    const t = el("toast");
    t.textContent = msg;
    t.className = "toast" + (isError ? " error" : "");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => t.classList.add("hidden"), 3200);
  }

  function setStatus(msg) {
    el("statusMessage").textContent = msg;
  }

  async function apiJson(url, opts = {}) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // --- Tabs & Tool Switching ---
  document.querySelectorAll("[data-left-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-left-tab]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const target = btn.dataset.leftTab;
      el("leftTabPages").classList.toggle("active", target === "pages");
      el("leftTabElements").classList.toggle("active", target === "elements");
    });
  });

  document.querySelectorAll("[data-right-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchRightTab(btn.dataset.rightTab));
  });

  function switchRightTab(name) {
    document.querySelectorAll("[data-right-tab]").forEach((b) => {
      b.classList.toggle("active", b.dataset.rightTab === name);
    });
    el("rightTabWatermarks").classList.toggle("active", name === "watermarks");
    el("rightTabInspector").classList.toggle("active", name === "inspector");
    el("rightTabPower").classList.toggle("active", name === "power");
  }

  function setTool(tool) {
    state.tool = tool;
    document.querySelectorAll("#toolModes .tool-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tool === tool);
    });
    const svg = el("overlaySvg");
    svg.style.cursor = tool === "select" ? "default" : "crosshair";
    if (tool === "add_image" && !state.pendingImageFile) {
      el("addImageInput").click();
    }
    setStatus(`Tool: ${tool.replace("_", " ")}`);
  }

  document.querySelectorAll("#toolModes .tool-btn").forEach((btn) => {
    btn.addEventListener("click", () => setTool(btn.dataset.tool));
  });

  document.querySelectorAll("#overlayFilters .pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.overlayFilter = btn.dataset.overlay;
      document.querySelectorAll("#overlayFilters .pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      renderOverlay();
    });
  });

  // --- Session Loading & Sync ---
  async function loadSessionData(docData, keepPage = true) {
    state.sid = docData.session_id;
    state.doc = docData;
    if (!keepPage || state.pageIndex >= docData.page_count) {
      state.pageIndex = Math.max(0, Math.min(state.pageIndex, docData.page_count - 1));
    }
    if (!keepPage) state.pageIndex = 0;

    el("emptyDropzone").classList.add("hidden");
    el("pageStage").classList.remove("hidden");
    el("btnExportPdf").disabled = false;
    el("btnUndo").disabled = !docData.can_undo;
    el("btnRedo").disabled = !docData.can_redo;
    el("docSubtitle").textContent = `${docData.filename} (${docData.page_count} pg${docData.page_count !== 1 ? "s" : ""})`;

    // Populate metadata fields
    const meta = docData.metadata || {};
    el("metaTitle").value = meta.title || "";
    el("metaAuthor").value = meta.author || "";
    el("metaSubject").value = meta.subject || "";
    el("metaKeywords").value = meta.keywords || "";

    renderThumbnails();
    await loadCurrentPage();
  }

  async function applyMutatingEndpoint(url, bodyObj, statusLabel) {
    if (!state.sid) return;
    setStatus(statusLabel || "Applying edit...");
    const resp = await apiJson(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyObj),
    });
    state.selected = null;
    await loadSessionData(resp.doc, true);
    showToast(statusLabel || "Updated");
    setStatus("Ready");
    return resp;
  }

  async function loadCurrentPage() {
    if (!state.sid) return;
    const pidx = state.pageIndex;
    const pdata = await apiJson(`/api/sessions/${state.sid}/pages/${pidx}/inspect`);
    state.pageData = pdata;
    state.selected = null;

    // Fit width calculation
    const scrollW = Math.max(320, el("canvasScroll").clientWidth - 64);
    state.fitScale = scrollW / Math.max(100, pdata.width);

    updateStageDimensions();
    renderPageImage();
    renderOverlay();
    renderElementsTree();
    renderInspector();
    highlightActiveThumb();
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

  function renderPageImage() {
    if (!state.sid || !state.pageData) return;
    const dpr = Math.min(2.5, window.devicePixelRatio || 1);
    const renderZoom = Math.max(1.2, Math.min(3.5, effectiveScale() * dpr));
    const bust = Date.now();
    el("pageImage").src = `/api/sessions/${state.sid}/pages/${state.pageIndex}/render?zoom=${renderZoom.toFixed(2)}&t=${bust}`;
  }

  function highlightActiveThumb() {
    document.querySelectorAll(".thumb-card").forEach((c) => {
      c.classList.toggle("active", Number(c.dataset.pidx) === state.pageIndex);
    });
  }

  function renderThumbnails() {
    const wrap = el("pageThumbs");
    wrap.innerHTML = "";
    if (!state.doc) return;
    const bust = Date.now();
    state.doc.pages.forEach((p, idx) => {
      const card = document.createElement("div");
      card.className = "thumb-card" + (idx === state.pageIndex ? " active" : "");
      card.dataset.pidx = String(idx);
      card.innerHTML = `
        <div class="thumb-img-wrap">
          <img src="/api/sessions/${state.sid}/pages/${idx}/render?zoom=0.35&t=${bust}" alt="Page ${idx + 1}" />
        </div>
        <div class="thumb-footer">
          <span>Page ${idx + 1}</span>
          <div class="thumb-btns">
            <button class="tiny-btn" data-act="rot" title="Rotate 90">R</button>
            <button class="tiny-btn" data-act="up" title="Move Up">U</button>
            <button class="tiny-btn" data-act="dn" title="Move Down">D</button>
            <button class="tiny-btn" data-act="dup" title="Duplicate">+</button>
            <button class="tiny-btn" data-act="del" title="Delete Page">x</button>
          </div>
        </div>
      `;
      card.addEventListener("click", (ev) => {
        const actBtn = ev.target.closest("[data-act]");
        if (actBtn) {
          ev.stopPropagation();
          handlePageThumbAction(idx, actBtn.dataset.act);
          return;
        }
        state.pageIndex = idx;
        loadCurrentPage();
      });
      wrap.appendChild(card);
    });
  }

  async function handlePageThumbAction(idx, act) {
    try {
      if (act === "rot") {
        await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/rotate`, { page_index: idx, delta_deg: 90 }, "Rotated page");
      } else if (act === "dup") {
        await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/duplicate`, { page_index: idx }, "Duplicated page");
      } else if (act === "del") {
        await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/delete`, { page_index: idx }, "Deleted page");
      } else if (act === "up" && idx > 0) {
        const order = state.doc.pages.map((_, i) => i);
        [order[idx - 1], order[idx]] = [order[idx], order[idx - 1]];
        state.pageIndex = idx - 1;
        await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/reorder`, { order }, "Reordered pages");
      } else if (act === "dn" && idx < state.doc.page_count - 1) {
        const order = state.doc.pages.map((_, i) => i);
        [order[idx + 1], order[idx]] = [order[idx], order[idx + 1]];
        state.pageIndex = idx + 1;
        await applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/reorder`, { order }, "Reordered pages");
      }
    } catch (e) {
      showToast(e.message, true);
    }
  }

  // --- SVG Overlay Rendering & Interactive Selection/Dragging ---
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
    if (!state.pageData) return;

    const { width, height, text_spans, images, drawings, annotations, widgets } = state.pageData;
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);

    const f = state.overlayFilter;
    const addBox = (kind, item, bbox, label) => {
      if (!bbox) return;
      const [x0, y0, x1, y1] = bbox;
      const w = Math.max(2, x1 - x0);
      const h = Math.max(2, y1 - y0);
      const isSel = state.selected && state.selected.kind === kind && state.selected.data.id === item.id;
      const rect = svgEl("rect", {
        x: x0,
        y: y0,
        width: w,
        height: h,
        class: `el-box type-${kind}` + (isSel ? " selected" : ""),
        "data-kind": kind,
        "data-id": item.id,
      });
      rect.addEventListener("mousedown", (ev) => onElementMouseDown(ev, kind, item, bbox));
      rect.addEventListener("dblclick", (ev) => onElementDblClick(ev, kind, item));
      const title = svgEl("title");
      title.textContent = label;
      rect.appendChild(title);
      svg.appendChild(rect);
    };

    if (f === "all" || f === "vector") {
      drawings.forEach((d) => addBox("vector", d, d.bbox, `Vector (${d.type})`));
    }
    if (f === "all" || f === "image") {
      images.forEach((im) => addBox("image", im, im.bbox, `Image ${im.width}x${im.height} (xref ${im.xref})`));
    }
    if (f === "all" || f === "text") {
      text_spans.forEach((sp) => addBox("text", sp, sp.bbox, sp.text));
    }
    if (f === "all" || f === "annot") {
      annotations.forEach((an) => addBox("annot", an, an.bbox, `${an.type_name}: ${an.content || ""}`));
      widgets.forEach((w) => addBox("widget", w, w.bbox, `Form Field: ${w.field_name}`));
    }

    // Selected element resize handles
    if (state.selected && state.selected.data.bbox) {
      const [x0, y0, x1, y1] = state.selected.data.bbox;
      const corners = [
        ["nw", x0, y0],
        ["ne", x1, y0],
        ["sw", x0, y1],
        ["se", x1, y1],
      ];
      corners.forEach(([corner, cx, cy]) => {
        const hSize = Math.max(5, 6 / effectiveScale());
        const handle = svgEl("rect", {
          x: cx - hSize / 2,
          y: cy - hSize / 2,
          width: hSize,
          height: hSize,
          class: "resize-handle",
          style: `cursor:${corner}-resize`,
        });
        handle.addEventListener("mousedown", (ev) => onResizeMouseDown(ev, corner, state.selected));
        svg.appendChild(handle);
      });
    }

    // Render active inpaint brush strokes
    if (state.inpaintStrokes.length > 0) {
      state.inpaintStrokes.forEach((stroke) => {
        if (!stroke.length) return;
        const pts = stroke.map((p) => `${(p[0] * width).toFixed(1)},${(p[1] * height).toFixed(1)}`).join(" ");
        svg.appendChild(
          svgEl("polyline", {
            points: pts,
            fill: "none",
            stroke: "rgba(239, 68, 68, 0.55)",
            "stroke-width": Math.max(8, Math.min(width, height) * 0.045),
            "stroke-linecap": "round",
            "stroke-linejoin": "round",
            "pointer-events": "none",
          })
        );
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
      corners.forEach(([corner, cx, cy]) => {
        const hSize = Math.max(5, 6 / effectiveScale());
        const handle = svgEl("rect", {
          x: cx - hSize / 2,
          y: cy - hSize / 2,
          width: hSize,
          height: hSize,
          class: "resize-handle",
          style: `cursor:${corner}-resize`,
        });
        handle.addEventListener("mousedown", (ev) => onResizeMouseDown(ev, corner, state.selected));
        svg.appendChild(handle);
      });
    }
  }

  function selectElement(kind, item) {
    const alreadySelected =
      state.selected && state.selected.kind === kind && state.selected.data.id === item.id;
    state.selected = { kind, data: item };
    syncSelectionOverlay();
    if (!alreadySelected) {
      renderElementsTree();
      renderInspector();
      switchRightTab("inspector");
    }
  }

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

  function openInlineTextEditor(span) {
    const box = el("inlineTextBox");
    const ta = el("inlineTextArea");
    const s = effectiveScale();
    box.style.left = `${Math.max(4, span.bbox[0] * s)}px`;
    box.style.top = `${Math.max(4, span.bbox[1] * s)}px`;
    ta.value = span.text;
    box.classList.remove("hidden");
    ta.focus();
    ta.select();

    const saveHandler = async () => {
      box.classList.add("hidden");
      if (ta.value === span.text) return;
      try {
        await applyMutatingEndpoint(
          `/api/sessions/${state.sid}/text/edit`,
          {
            page_index: state.pageIndex,
            old_bbox: span.bbox,
            new_text: ta.value,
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
        box.classList.add("hidden");
      }
    };
    el("btnInlineSave").onclick = saveHandler;
    el("btnInlineCancel").onclick = () => box.classList.add("hidden");
  }

  // Canvas background mousedown for Drawing, Add Text, Add Image, Inpaint, Crop, Redact
  el("overlaySvg").addEventListener("mousedown", async (ev) => {
    if (!state.pageData) return;
    const [px, py] = clientToPdfPoint(ev);

    if (state.tool === "select") {
      if (ev.target === el("overlaySvg")) {
        state.selected = null;
        renderOverlay();
        renderElementsTree();
        renderInspector();
      }
      return;
    }

    if (state.tool === "add_text") {
      const txt = prompt("Enter text to insert:", "New Text");
      if (!txt) return;
      try {
        await applyMutatingEndpoint(
          `/api/sessions/${state.sid}/text/add`,
          {
            page_index: state.pageIndex,
            x: px,
            y: py,
            text: txt,
            fontsize: 14,
            color: el("drawStrokeColor").value || "#000000",
          },
          "Added text"
        );
        setTool("select");
      } catch (e) {
        showToast(e.message, true);
      }
      return;
    }

    if (state.tool === "inpaint") {
      const w = state.pageData.width;
      const h = state.pageData.height;
      const stroke = [[px / w, py / h]];
      state.inpaintStrokes.push(stroke);
      el("btnApplyInpaintMask").disabled = false;
      state.dragState = { mode: "inpaint", stroke };
      renderOverlay();
      return;
    }

    if (state.tool === "ink") {
      const pts = [[px, py]];
      const preview = svgEl("polyline", {
        points: `${px},${py}`,
        fill: "none",
        stroke: el("drawStrokeColor").value,
        "stroke-width": el("drawStrokeWidth").value || 2,
      });
      el("overlaySvg").appendChild(preview);
      state.dragState = { mode: "ink", points: pts, preview };
      return;
    }

    // Drag rectangle/line tools: add_image, rect, circle, arrow, highlight, redact, crop
    const preview = svgEl(state.tool === "arrow" ? "line" : "rect", {
      x: px,
      y: py,
      width: 1,
      height: 1,
      x1: px,
      y1: py,
      x2: px,
      y2: py,
      fill: state.tool === "redact" ? "rgba(0,0,0,0.65)" : state.tool === "highlight" ? "rgba(253,224,71,0.45)" : "rgba(59,130,246,0.18)",
      stroke: state.tool === "crop" ? "#10b981" : el("drawStrokeColor").value,
      "stroke-width": 1.5,
      "stroke-dasharray": state.tool === "crop" ? "5 3" : "none",
    });
    el("overlaySvg").appendChild(preview);
    state.dragState = { mode: "draw", tool: state.tool, startX: px, startY: py, curX: px, curY: py, preview };
  });

  window.addEventListener("mousemove", (ev) => {
    if (!state.pageData) return;
    const [px, py] = clientToPdfPoint(ev);
    el("statusCoords").textContent = `X: ${px.toFixed(1)} pt, Y: ${py.toFixed(1)} pt`;

    const d = state.dragState;
    if (!d) return;

    if (d.mode === "move") {
      d.curDx = px - d.startX;
      d.curDy = py - d.startY;
      const box = el("overlaySvg").querySelector(`.el-box.selected`);
      if (box) {
        box.setAttribute("x", d.origBbox[0] + d.curDx);
        box.setAttribute("y", d.origBbox[1] + d.curDy);
      }
    } else if (d.mode === "resize") {
      const nb = [...d.origBbox];
      if (d.corner.includes("w")) nb[0] = Math.min(nb[2] - 8, px);
      if (d.corner.includes("e")) nb[2] = Math.max(nb[0] + 8, px);
      if (d.corner.includes("n")) nb[1] = Math.min(nb[3] - 8, py);
      if (d.corner.includes("s")) nb[3] = Math.max(nb[1] + 8, py);
      d.newBbox = nb;
      const box = el("overlaySvg").querySelector(`.el-box.selected`);
      if (box) {
        box.setAttribute("x", nb[0]);
        box.setAttribute("y", nb[1]);
        box.setAttribute("width", nb[2] - nb[0]);
        box.setAttribute("height", nb[3] - nb[1]);
      }
    } else if (d.mode === "inpaint") {
      d.stroke.push([px / state.pageData.width, py / state.pageData.height]);
      renderOverlay();
    } else if (d.mode === "ink") {
      d.points.push([px, py]);
      d.preview.setAttribute("points", d.points.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" "));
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
        const nb = [
          d.origBbox[0] + d.curDx,
          d.origBbox[1] + d.curDy,
          d.origBbox[2] + d.curDx,
          d.origBbox[3] + d.curDy,
        ];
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
        const bbox = [
          Math.min(d.startX, d.curX),
          Math.min(d.startY, d.curY),
          Math.max(d.startX, d.curX),
          Math.max(d.startY, d.curY),
        ];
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
          const placeBox = w > 12 && h > 12 ? bbox : [d.startX, d.startY, d.startX + 160, d.startY + 95];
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
            await applyMutatingEndpoint(
              `/api/sessions/${state.sid}/redact`,
              { page_index: state.pageIndex, bbox, fill_color: "#000000" },
              "Applied redaction"
            );
          } else if (d.tool === "crop") {
            await applyMutatingEndpoint(
              `/api/sessions/${state.sid}/pages/crop`,
              { page_index: state.pageIndex, bbox },
              "Cropped page"
            );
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
        {
          page_index: state.pageIndex,
          xref: item.xref,
          old_bbox: oldBbox,
          new_bbox: newBbox,
        },
        "Moved/Resized image"
      );
    } else if (kind === "vector") {
      await applyMutatingEndpoint(
        `/api/sessions/${state.sid}/vectors/edit`,
        {
          page_index: state.pageIndex,
          drawing_index: item.index,
          old_bbox: oldBbox,
          new_bbox: newBbox,
        },
        "Moved/Resized vector"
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
    await loadSessionData(resp.doc, true);
    showToast("Inserted image");
  }

  // --- Left Elements & Layers Tree ---
  el("elementFilterInput").addEventListener("input", renderElementsTree);

  function renderElementsTree() {
    const wrap = el("elementsTree");
    wrap.innerHTML = "";
    if (!state.pageData) return;

    const q = (el("elementFilterInput").value || "").trim().toLowerCase();
    const { ocgs, xobjects, text_spans, images, drawings, annotations, widgets } = state.pageData;

    // 1. OCG Layers
    if (ocgs && ocgs.length) {
      const grp = document.createElement("div");
      grp.className = "el-group";
      grp.innerHTML = `<div class="el-group-head"><span>Layers (OCG)</span><span>${ocgs.length}</span></div>`;
      ocgs.forEach((o) => {
        if (q && !o.name.toLowerCase().includes(q)) return;
        const row = document.createElement("div");
        row.className = "el-item";
        row.innerHTML = `
          <span class="el-label">${escapeHtml(o.name)}</span>
          <button class="tiny-btn" data-ocg-toggle="${o.xref}">${o.on ? "Hide" : "Show"}</button>
          <button class="tiny-btn" data-ocg-strip="${o.xref}" title="Permanently delete layer">Del</button>
        `;
        row.querySelector("[data-ocg-toggle]").onclick = async (ev) => {
          ev.stopPropagation();
          await applyMutatingEndpoint(`/api/sessions/${state.sid}/ocg/toggle`, { xref: o.xref, visible: !o.on }, "Toggled layer");
        };
        row.querySelector("[data-ocg-strip]").onclick = async (ev) => {
          ev.stopPropagation();
          await applyMutatingEndpoint(`/api/sessions/${state.sid}/watermarks/remove`, { ocg_xrefs: [o.xref] }, `Removed layer ${o.name}`);
        };
        grp.appendChild(row);
      });
      wrap.appendChild(grp);
    }

    // 2. Form XObjects
    const formXobjs = (xobjects || []).filter((x) => x.subtype === "/Form");
    if (formXobjs.length) {
      const grp = document.createElement("div");
      grp.className = "el-group";
      grp.innerHTML = `<div class="el-group-head"><span>Form XObjects</span><span>${formXobjs.length}</span></div>`;
      formXobjs.forEach((xo) => {
        const label = `${xo.name} ${xo.text_preview || ""}`;
        if (q && !label.toLowerCase().includes(q)) return;
        const row = document.createElement("div");
        row.className = "el-item";
        row.innerHTML = `
          <span class="el-label">${escapeHtml(xo.name)} ${xo.text_preview ? "(" + escapeHtml(xo.text_preview) + ")" : ""}</span>
          <button class="tiny-btn" title="Remove XObject from all pages">Del</button>
        `;
        row.querySelector("button").onclick = async () => {
          await applyMutatingEndpoint(
            `/api/sessions/${state.sid}/watermarks/remove`,
            { xobject_objgens: [xo.objgen], xobject_names: [xo.name] },
            `Removed XObject ${xo.name}`
          );
        };
        grp.appendChild(row);
      });
      wrap.appendChild(grp);
    }

    // Helper for selectable element groups
    const addSelectableGroup = (title, items, kind, getLabel, getColor) => {
      const filtered = items.filter((it) => !q || getLabel(it).toLowerCase().includes(q));
      if (!filtered.length) return;
      const grp = document.createElement("div");
      grp.className = "el-group";
      grp.innerHTML = `<div class="el-group-head"><span>${title}</span><span>${filtered.length}</span></div>`;
      filtered.forEach((it) => {
        const isSel = state.selected && state.selected.kind === kind && state.selected.data.id === it.id;
        const row = document.createElement("div");
        row.className = "el-item" + (isSel ? " selected" : "");
        const col = getColor ? getColor(it) : null;
        row.innerHTML = `
          ${col ? `<span class="swatch" style="background:${col}"></span>` : ""}
          <span class="el-label">${escapeHtml(getLabel(it))}</span>
        `;
        row.onclick = () => selectElement(kind, it);
        grp.appendChild(row);
      });
      wrap.appendChild(grp);
    };

    addSelectableGroup("Text Spans", text_spans, "text", (s) => s.text, (s) => s.color);
    addSelectableGroup("Images", images, "image", (im) => `Image ${im.width}x${im.height} (xref ${im.xref})`);
    addSelectableGroup("Vector Graphics", drawings, "vector", (d) => `Path #${d.index} (${d.type}, ${d.item_count} ops)`, (d) => d.fill || d.color);
    addSelectableGroup("Annotations", annotations, "annot", (a) => `${a.type_name}: ${a.content || a.title || "Note"}`, (a) => a.stroke_color || a.fill_color);
    addSelectableGroup("Form Fields", widgets, "widget", (w) => `${w.field_name}: ${w.field_value ?? ""}`);
  }

  // --- Right Inspector Tab ---
  function renderInspector() {
    const panel = el("inspectorContent");
    if (!state.pageData) {
      panel.innerHTML = `<div class="hint">Load a PDF to inspect and edit elements.</div>`;
      return;
    }

    if (!state.selected) {
      panel.innerHTML = `
        <div class="section-card">
          <strong>Page ${state.pageIndex + 1} Quick Tools</strong>
          <div class="hint">${state.pageData.width} x ${state.pageData.height} pt (Rot ${state.pageData.rotation}°)</div>
          <div class="btn-row">
            <button id="inspAddStickyNote" class="btn btn-sm">+ Sticky Note</button>
            <button id="inspFlattenAll" class="btn btn-sm">Flatten Forms/Annots</button>
          </div>
          <div class="btn-row">
            <button id="inspRotatePage" class="btn btn-sm">Rotate 90°</button>
            <button id="inspExtractPage" class="btn btn-sm">Export This Page</button>
          </div>
        </div>
        <div class="hint">Click any element on the page (or double-click text) to inspect and edit every property.</div>
      `;
      el("inspAddStickyNote").onclick = async () => {
        const note = prompt("Sticky note text:", "Review this section");
        if (!note) return;
        await applyMutatingEndpoint(
          `/api/sessions/${state.sid}/annotations/add`,
          { page_index: state.pageIndex, annot_type: "note", bbox: [40, 40, 64, 64], content: note },
          "Added sticky note"
        );
      };
      el("inspFlattenAll").onclick = () =>
        applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/flatten`, {}, "Flattened forms & annotations");
      el("inspRotatePage").onclick = () =>
        applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/rotate`, { page_index: state.pageIndex, delta_deg: 90 }, "Rotated page");
      el("inspExtractPage").onclick = async () => {
        const res = await fetch(`/api/sessions/${state.sid}/pages/extract`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pages: [state.pageIndex] }),
        });
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `page_${state.pageIndex + 1}.pdf`;
        a.click();
        URL.revokeObjectURL(url);
      };
      return;
    }

    const { kind, data } = state.selected;

    if (kind === "text") {
      panel.innerHTML = `
        <div class="section-card">
          <strong>Text Element</strong>
          <div class="form-grid">
            <label>Text Content <textarea id="edTextVal" class="input" rows="3">${escapeHtml(data.text)}</textarea></label>
            <div class="form-grid-2">
              <label>Font
                <select id="edTextFont" class="input input-sm">
                  <option value="helv">Helvetica / Arial</option>
                  <option value="tiro">Times New Roman</option>
                  <option value="cour">Courier Mono</option>
                </select>
              </label>
              <label>Size (pt) <input id="edTextSize" type="number" step="0.5" class="input input-sm" value="${data.size}" /></label>
            </div>
            <div class="form-grid-2">
              <label>Color <input id="edTextColor" type="color" value="${data.color}" /></label>
              <label>Angle (°) <input id="edTextAngle" type="number" step="1" class="input input-sm" value="${data.angle}" /></label>
            </div>
            <div class="form-grid-2">
              <label class="inline-check"><input id="edTextBold" type="checkbox" ${data.bold ? "checked" : ""} /> Bold</label>
              <label class="inline-check"><input id="edTextItalic" type="checkbox" ${data.italic ? "checked" : ""} /> Italic</label>
            </div>
            <div class="form-grid-2">
              <label>X (pt) <input id="edTextX" type="number" step="1" class="input input-sm" value="${data.bbox[0]}" /></label>
              <label>Y (pt) <input id="edTextY" type="number" step="1" class="input input-sm" value="${data.bbox[1]}" /></label>
            </div>
          </div>
          <div class="btn-row">
            <button id="btnApplyTextEdit" class="btn btn-primary btn-sm">Apply Changes</button>
            <button id="btnDeleteText" class="btn btn-danger btn-sm">Delete</button>
          </div>
        </div>
      `;
      const fLower = (data.font || "").toLowerCase();
      el("edTextFont").value = fLower.includes("times") || fLower.includes("ti") ? "tiro" : fLower.includes("cour") || fLower.includes("co") ? "cour" : "helv";

      el("btnApplyTextEdit").onclick = () => {
        const dx = Number(el("edTextX").value) - data.bbox[0];
        const dy = Number(el("edTextY").value) - data.bbox[1];
        const newBbox = [data.bbox[0] + dx, data.bbox[1] + dy, data.bbox[2] + dx, data.bbox[3] + dy];
        applyMutatingEndpoint(
          `/api/sessions/${state.sid}/text/edit`,
          {
            page_index: state.pageIndex,
            old_bbox: data.bbox,
            new_bbox: newBbox,
            new_text: el("edTextVal").value,
            font: el("edTextFont").value,
            fontsize: Number(el("edTextSize").value),
            color: el("edTextColor").value,
            bold: el("edTextBold").checked,
            italic: el("edTextItalic").checked,
            angle: Number(el("edTextAngle").value),
            old_text: data.text,
            old_angle: data.angle,
          },
          "Updated text"
        );
      };
      el("btnDeleteText").onclick = () =>
        applyMutatingEndpoint(
          `/api/sessions/${state.sid}/text/delete`,
          { page_index: state.pageIndex, bbox: data.bbox, exact_text: data.text, angle: data.angle },
          "Deleted text"
        );
    } else if (kind === "image") {
      const w = Math.round(data.bbox[2] - data.bbox[0]);
      const h = Math.round(data.bbox[3] - data.bbox[1]);
      panel.innerHTML = `
        <div class="section-card">
          <strong>Image Element (xref ${data.xref})</strong>
          <div style="background:#0e1218;padding:6px;border-radius:6px;text-align:center;">
            <img src="/api/sessions/${state.sid}/images/${data.xref}" style="max-width:100%;max-height:110px;object-fit:contain;" />
          </div>
          <div class="hint">${data.width}x${data.height} px • ${data.colorspace} • Pages: ${(data.repeated_on_pages || []).map((p) => p + 1).join(", ")}</div>
          <div class="form-grid-2">
            <label>X <input id="edImgX" type="number" class="input input-sm" value="${data.bbox[0]}" /></label>
            <label>Y <input id="edImgY" type="number" class="input input-sm" value="${data.bbox[1]}" /></label>
            <label>Width <input id="edImgW" type="number" class="input input-sm" value="${w}" /></label>
            <label>Height <input id="edImgH" type="number" class="input input-sm" value="${h}" /></label>
          </div>
          <div class="form-grid-2">
            <label>Opacity <input id="edImgOpacity" type="number" min="0.05" max="1" step="0.05" class="input input-sm" value="1" /></label>
            <label>Rotate (°) <input id="edImgAngle" type="number" step="15" class="input input-sm" value="0" /></label>
            <label>Brightness <input id="edImgBright" type="number" min="0.2" max="2" step="0.1" class="input input-sm" value="1" /></label>
            <label>Contrast <input id="edImgContrast" type="number" min="0.2" max="2" step="0.1" class="input input-sm" value="1" /></label>
          </div>
          <div class="form-grid-2">
            <label class="inline-check"><input id="edImgFlipH" type="checkbox" /> Flip Horiz</label>
            <label class="inline-check"><input id="edImgGray" type="checkbox" /> Grayscale</label>
          </div>
          <div class="btn-row">
            <button id="btnApplyImgEdit" class="btn btn-primary btn-sm">Apply</button>
            <button id="btnReplaceImg" class="btn btn-sm">Replace...</button>
          </div>
          <div class="btn-row">
            <a class="btn btn-sm" href="/api/sessions/${state.sid}/images/${data.xref}?download=1">Extract</a>
            <button id="btnDeleteImg" class="btn btn-danger btn-sm">Delete</button>
          </div>
        </div>
      `;
      el("btnApplyImgEdit").onclick = () => {
        const nx = Number(el("edImgX").value);
        const ny = Number(el("edImgY").value);
        const nw = Math.max(8, Number(el("edImgW").value));
        const nh = Math.max(8, Number(el("edImgH").value));
        applyMutatingEndpoint(
          `/api/sessions/${state.sid}/images/transform`,
          {
            page_index: state.pageIndex,
            xref: data.xref,
            old_bbox: data.bbox,
            new_bbox: [nx, ny, nx + nw, ny + nh],
            angle: Number(el("edImgAngle").value),
            opacity: Number(el("edImgOpacity").value),
            brightness: Number(el("edImgBright").value),
            contrast: Number(el("edImgContrast").value),
            flip_h: el("edImgFlipH").checked,
            grayscale: el("edImgGray").checked,
          },
          "Updated image"
        );
      };
      el("btnReplaceImg").onclick = () => el("replaceImageInput").click();
      el("btnDeleteImg").onclick = () =>
        applyMutatingEndpoint(
          `/api/sessions/${state.sid}/images/delete`,
          { page_index: state.pageIndex, bbox: data.bbox, xref: data.xref },
          "Deleted image"
        );
    } else if (kind === "vector") {
      const w = Math.round(data.bbox[2] - data.bbox[0]);
      const h = Math.round(data.bbox[3] - data.bbox[1]);
      panel.innerHTML = `
        <div class="section-card">
          <strong>Vector Path #${data.index}</strong>
          <div class="hint">Type: ${data.type} • Ops: ${data.item_count}</div>
          <div class="form-grid-2">
            <label>Stroke <input id="edVecStroke" type="color" value="${data.color || "#000000"}" /></label>
            <label>Fill <input id="edVecFill" type="color" value="${data.fill || "#ffffff"}" /></label>
          </div>
          <div class="form-grid-2">
            <label class="inline-check"><input id="edVecNoStroke" type="checkbox" ${!data.color ? "checked" : ""} /> No Stroke</label>
            <label class="inline-check"><input id="edVecNoFill" type="checkbox" ${!data.fill ? "checked" : ""} /> No Fill</label>
          </div>
          <div class="form-grid-2">
            <label>Width <input id="edVecWidth" type="number" step="0.5" min="0.2" class="input input-sm" value="${data.width}" /></label>
            <label>Opacity <input id="edVecOpacity" type="number" step="0.05" min="0.05" max="1" class="input input-sm" value="${data.fill_opacity}" /></label>
          </div>
          <div class="form-grid-2">
            <label>X <input id="edVecX" type="number" class="input input-sm" value="${data.bbox[0]}" /></label>
            <label>Y <input id="edVecY" type="number" class="input input-sm" value="${data.bbox[1]}" /></label>
            <label>W <input id="edVecW" type="number" class="input input-sm" value="${w}" /></label>
            <label>H <input id="edVecH" type="number" class="input input-sm" value="${h}" /></label>
          </div>
          <div class="btn-row">
            <button id="btnApplyVecEdit" class="btn btn-primary btn-sm">Update Vector</button>
            <button id="btnDeleteVec" class="btn btn-danger btn-sm">Delete</button>
          </div>
        </div>
      `;
      el("btnApplyVecEdit").onclick = () => {
        const nx = Number(el("edVecX").value);
        const ny = Number(el("edVecY").value);
        const nw = Math.max(2, Number(el("edVecW").value));
        const nh = Math.max(2, Number(el("edVecH").value));
        applyMutatingEndpoint(
          `/api/sessions/${state.sid}/vectors/edit`,
          {
            page_index: state.pageIndex,
            drawing_index: data.index,
            old_bbox: data.bbox,
            new_bbox: [nx, ny, nx + nw, ny + nh],
            stroke_color: el("edVecNoStroke").checked ? "none" : el("edVecStroke").value,
            fill_color: el("edVecNoFill").checked ? "none" : el("edVecFill").value,
            stroke_width: Number(el("edVecWidth").value),
            opacity: Number(el("edVecOpacity").value),
          },
          "Updated vector graphic"
        );
      };
      el("btnDeleteVec").onclick = () =>
        applyMutatingEndpoint(
          `/api/sessions/${state.sid}/vectors/delete`,
          { page_index: state.pageIndex, bbox: data.bbox },
          "Deleted vector graphic"
        );
    } else if (kind === "annot") {
      panel.innerHTML = `
        <div class="section-card">
          <strong>Annotation (${escapeHtml(data.type_name)})</strong>
          <div class="form-grid">
            <label>Content <textarea id="edAnnContent" class="input" rows="3">${escapeHtml(data.content)}</textarea></label>
            <div class="form-grid-2">
              <label>Color <input id="edAnnColor" type="color" value="${data.stroke_color || "#fef08a"}" /></label>
              <label>Opacity <input id="edAnnOpacity" type="number" min="0.1" max="1" step="0.05" class="input input-sm" value="${data.opacity}" /></label>
            </div>
          </div>
          <div class="btn-row">
            <button id="btnApplyAnn" class="btn btn-primary btn-sm">Update</button>
            <button id="btnDeleteAnn" class="btn btn-danger btn-sm">Delete</button>
          </div>
        </div>
      `;
      el("btnApplyAnn").onclick = () =>
        applyMutatingEndpoint(
          `/api/sessions/${state.sid}/annotations/update`,
          {
            page_index: state.pageIndex,
            xref: data.xref,
            content: el("edAnnContent").value,
            color: el("edAnnColor").value,
            opacity: Number(el("edAnnOpacity").value),
          },
          "Updated annotation"
        );
      el("btnDeleteAnn").onclick = () =>
        applyMutatingEndpoint(
          `/api/sessions/${state.sid}/annotations/delete`,
          { page_index: state.pageIndex, xref: data.xref },
          "Deleted annotation"
        );
    } else if (kind === "widget") {
      const isBool = data.field_type_string === "CheckBox" || typeof data.field_value === "boolean";
      panel.innerHTML = `
        <div class="section-card">
          <strong>Form Field: ${escapeHtml(data.field_name)}</strong>
          <div class="hint">Type: ${escapeHtml(data.field_type_string)}</div>
          <div class="form-grid">
            ${
              isBool
                ? `<label class="inline-check"><input id="edWidCheck" type="checkbox" ${data.field_value ? "checked" : ""} /> Checked</label>`
                : `<label>Value <input id="edWidText" class="input input-sm" value="${escapeHtml(data.field_value ?? "")}" /></label>`
            }
          </div>
          <div class="btn-row">
            <button id="btnSaveWid" class="btn btn-primary btn-sm">Save Field</button>
            <button id="btnFlattenWid" class="btn btn-sm">Flatten Form</button>
          </div>
        </div>
      `;
      el("btnSaveWid").onclick = () => {
        const val = isBool ? el("edWidCheck").checked : el("edWidText").value;
        applyMutatingEndpoint(
          `/api/sessions/${state.sid}/widgets/update`,
          { page_index: state.pageIndex, xref: data.xref, value: val },
          "Updated form field"
        );
      };
      el("btnFlattenWid").onclick = () =>
        applyMutatingEndpoint(`/api/sessions/${state.sid}/annotations/flatten`, { annots: false, widgets: true }, "Flattened form fields");
    }
  }

  // --- Watermark Studio Logic ---
  el("btnScanWatermarks").onclick = scanWatermarks;

  async function scanWatermarks() {
    if (!state.sid) return;
    setStatus("Scanning entire PDF for watermarks...");
    const data = await apiJson(`/api/sessions/${state.sid}/watermarks`);
    state.watermarks = data.candidates || [];
    const list = el("watermarkList");
    list.innerHTML = "";
    if (!state.watermarks.length) {
      list.innerHTML = `<div class="hint">No obvious structural watermarks detected. You can still use Custom Rules or Scanned Cleaner below.</div>`;
      el("btnRemoveSelectedWm").disabled = true;
      setStatus("Scan complete");
      return;
    }

    state.watermarks.forEach((c) => {
      const item = document.createElement("label");
      item.className = "wm-item";
      const pct = Math.round((c.confidence || 0) * 100);
      item.innerHTML = `
        <input type="checkbox" class="wm-check" data-wmid="${escapeHtml(c.id)}" ${c.recommended ? "checked" : ""} />
        <div class="wm-item-body">
          <div class="wm-item-title">
            <span class="badge ${pct >= 70 ? "badge-high" : ""}">${c.category.toUpperCase()} ${pct}%</span>
            ${escapeHtml(c.title)}
          </div>
          <div class="wm-item-detail">${escapeHtml(c.detail)}</div>
        </div>
      `;
      list.appendChild(item);
    });
    el("btnRemoveSelectedWm").disabled = false;
    setStatus(`Found ${state.watermarks.length} watermark candidate(s)`);
  }

  el("btnRemoveSelectedWm").onclick = async () => {
    if (!state.sid) return;
    const checkedIds = new Set(Array.from(document.querySelectorAll(".wm-check:checked")).map((cb) => cb.dataset.wmid));
    const chosen = state.watermarks.filter((w) => checkedIds.has(w.id));
    if (!chosen.length) {
      showToast("Check at least one watermark candidate", true);
      return;
    }
    const plan = {
      annot_xrefs: [],
      ocg_xrefs: [],
      xobject_objgens: [],
      xobject_names: [],
      image_xrefs: [],
      text_exact: [],
    };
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
      plan.raster_cleanup = {
        enabled: true,
        mode: "tint",
        tint_strength: Number(el("tintStrengthSlider").value),
      };
    }
    await applyMutatingEndpoint(`/api/sessions/${state.sid}/watermarks/remove`, plan, "Removed selected watermarks");
    await scanWatermarks();
  };

  el("btnQuickStripWm").onclick = async () => {
    if (!state.sid) return;
    // First scan to grab OCGs / Form XObjects / repeated images with watermark clues, plus global faint/diag sweep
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
    await applyMutatingEndpoint(`/api/sessions/${state.sid}/watermarks/remove`, plan, "Auto-stripped watermarks");
    await scanWatermarks();
  };

  el("btnApplyCustomWm").onclick = async () => {
    if (!state.sid) return;
    const scope = el("wmScopeSelect").value;
    const plan = {
      pages: scope === "current" ? [state.pageIndex] : null,
      text_regex: el("wmCustomRegex").value.trim() || null,
      remove_diagonal_text: el("wmRuleDiag").checked,
      remove_watermark_annots: el("wmRuleAnnots").checked,
      max_text_opacity: el("wmRuleOpacityCheck").checked ? Number(el("wmRuleOpacityVal").value) : null,
      min_text_luminance: el("wmRuleLumaCheck").checked ? 0.62 : null,
    };
    await applyMutatingEndpoint(`/api/sessions/${state.sid}/watermarks/remove`, plan, "Applied custom watermark rule");
    await scanWatermarks();
  };

  el("tintStrengthSlider").oninput = () => {
    el("tintStrengthVal").textContent = el("tintStrengthSlider").value;
  };

  el("btnCleanScannedTint").onclick = () => {
    if (!state.sid) return;
    applyMutatingEndpoint(
      `/api/sessions/${state.sid}/watermarks/remove`,
      {
        pages: [state.pageIndex],
        raster_cleanup: {
          enabled: true,
          mode: "tint",
          tint_strength: Number(el("tintStrengthSlider").value),
          pages: [state.pageIndex],
        },
      },
      `Cleaned scanned tint (p.${state.pageIndex + 1})`
    );
  };

  el("btnCleanScannedAll").onclick = () => {
    if (!state.sid) return;
    applyMutatingEndpoint(
      `/api/sessions/${state.sid}/watermarks/remove`,
      {
        raster_cleanup: {
          enabled: true,
          mode: "tint",
          tint_strength: Number(el("tintStrengthSlider").value),
        },
      },
      "Cleaned scanned tint (all pages)"
    );
  };

  el("btnToggleInpaintTool").onclick = () => setTool("inpaint");
  el("btnClearInpaintMask").onclick = () => {
    state.inpaintStrokes = [];
    el("btnApplyInpaintMask").disabled = true;
    renderOverlay();
  };
  el("btnApplyInpaintMask").onclick = async () => {
    if (!state.sid || !state.inpaintStrokes.length) return;
    const strokes = state.inpaintStrokes;
    state.inpaintStrokes = [];
    el("btnApplyInpaintMask").disabled = true;
    await applyMutatingEndpoint(
      `/api/sessions/${state.sid}/watermarks/remove`,
      {
        pages: [state.pageIndex],
        raster_cleanup: {
          enabled: true,
          mode: "inpaint",
          inpaint_strokes_norm: strokes,
          pages: [state.pageIndex],
        },
      },
      "Applied OpenCV brush inpaint"
    );
    setTool("select");
  };

  // --- Power Tools: OCR, Metadata, Raw Content Stream ---
  el("btnOcrSearchable").onclick = () =>
    state.sid &&
    applyMutatingEndpoint(
      `/api/sessions/${state.sid}/ocr`,
      { page_index: state.pageIndex, mode: "searchable" },
      "Embedded searchable OCR text"
    );

  el("btnOcrEditable").onclick = () =>
    state.sid &&
    applyMutatingEndpoint(
      `/api/sessions/${state.sid}/ocr`,
      { page_index: state.pageIndex, mode: "editable" },
      "Converted scanned page to editable text"
    );

  el("btnSaveMetadata").onclick = () =>
    state.sid &&
    applyMutatingEndpoint(
      `/api/sessions/${state.sid}/metadata`,
      {
        title: el("metaTitle").value,
        author: el("metaAuthor").value,
        subject: el("metaSubject").value,
        keywords: el("metaKeywords").value,
      },
      "Updated metadata"
    );

  el("btnLoadRawStream").onclick = async () => {
    if (!state.sid) return;
    const data = await apiJson(`/api/sessions/${state.sid}/pages/${state.pageIndex}/stream`);
    el("rawStreamEditor").value = data.stream || "";
    showToast("Loaded content stream");
  };

  el("btnSaveRawStream").onclick = () =>
    state.sid &&
    applyMutatingEndpoint(
      `/api/sessions/${state.sid}/pages/${state.pageIndex}/stream`,
      { stream: el("rawStreamEditor").value },
      "Updated raw PDF content stream"
    );

  // --- File Open / Demo / Blank / Export / Undo / Redo / Zoom / Merge ---
  async function uploadPdfFile(file) {
    const fd = new FormData();
    fd.append("file", file);
    setStatus(`Opening ${file.name}...`);
    const doc = await apiJson("/api/sessions/upload", { method: "POST", body: fd });
    await loadSessionData(doc, false);
    await scanWatermarks();
    showToast(`Opened ${file.name}`);
  }

  async function loadDemo(kind) {
    setStatus("Generating demo PDF...");
    const doc = await apiJson("/api/sessions/demo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind }),
    });
    await loadSessionData(doc, false);
    await scanWatermarks();
    showToast(kind === "scanned" ? "Loaded scanned watermarked demo" : "Loaded 5-layer watermarked demo");
  }

  el("openPdfInput").onchange = (ev) => {
    if (ev.target.files[0]) uploadPdfFile(ev.target.files[0]);
    ev.target.value = "";
  };
  el("btnEmptyOpen").onclick = () => el("openPdfInput").click();
  el("btnDemoVector").onclick = () => loadDemo("vector");
  el("btnEmptyDemo").onclick = () => loadDemo("vector");
  el("btnDemoScanned").onclick = () => loadDemo("scanned");
  el("btnEmptyScanned").onclick = () => loadDemo("scanned");
  el("btnBlankPdf").onclick = async () => {
    const doc = await apiJson("/api/sessions/blank", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    await loadSessionData(doc, false);
    showToast("Created blank A4 PDF");
  };

  el("btnExportPdf").onclick = () => {
    if (state.sid) window.location.href = `/api/sessions/${state.sid}/download`;
  };

  el("btnUndo").onclick = async () => {
    if (!state.sid) return;
    const doc = await apiJson(`/api/sessions/${state.sid}/undo`, { method: "POST" });
    await loadSessionData(doc, true);
    showToast("Undid last action");
  };

  el("btnRedo").onclick = async () => {
    if (!state.sid) return;
    const doc = await apiJson(`/api/sessions/${state.sid}/redo`, { method: "POST" });
    await loadSessionData(doc, true);
    showToast("Redid action");
  };

  el("btnInsertBlankPage").onclick = () =>
    state.sid &&
    applyMutatingEndpoint(`/api/sessions/${state.sid}/pages/insert_blank`, { insert_at: state.pageIndex + 1 }, "Inserted blank page");

  el("mergePdfSideInput").onchange = async (ev) => {
    if (!state.sid || !ev.target.files[0]) return;
    const fd = new FormData();
    fd.append("file", ev.target.files[0]);
    ev.target.value = "";
    const resp = await apiJson(`/api/sessions/${state.sid}/pages/merge`, { method: "POST", body: fd });
    await loadSessionData(resp.doc, true);
    showToast("Merged PDF");
  };

  el("addImageInput").onchange = (ev) => {
    if (!ev.target.files[0]) return;
    state.pendingImageFile = ev.target.files[0];
    ev.target.value = "";
    setTool("add_image");
    showToast("Drag or click on page to place image");
  };

  el("replaceImageInput").onchange = async (ev) => {
    if (!state.sid || !state.selected || state.selected.kind !== "image" || !ev.target.files[0]) return;
    const fd = new FormData();
    fd.append("file", ev.target.files[0]);
    ev.target.value = "";
    fd.append("page_index", String(state.pageIndex));
    fd.append("xref", String(state.selected.data.xref));
    const b = state.selected.data.bbox;
    fd.append("x0", String(b[0]));
    fd.append("y0", String(b[1]));
    fd.append("x1", String(b[2]));
    fd.append("y1", String(b[3]));
    const resp = await apiJson(`/api/sessions/${state.sid}/images/replace`, { method: "POST", body: fd });
    await loadSessionData(resp.doc, true);
    showToast("Replaced image");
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
    updateStageDimensions();
    renderPageImage();
  };

  // Drag & Drop PDF onto window
  window.addEventListener("dragover", (ev) => ev.preventDefault());
  window.addEventListener("drop", (ev) => {
    ev.preventDefault();
    const f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
    if (f && f.name.toLowerCase().endsWith(".pdf")) {
      uploadPdfFile(f).catch((e) => showToast(e.message, true));
    }
  });

  // Global keyboard shortcuts (Ctrl+Z, Ctrl+Y, Delete)
  window.addEventListener("keydown", async (ev) => {
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    const editingField = ["INPUT", "TEXTAREA", "SELECT"].includes(tag);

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
      try {
        if (kind === "text") {
          await applyMutatingEndpoint(
            `/api/sessions/${state.sid}/text/delete`,
            { page_index: state.pageIndex, bbox: data.bbox, exact_text: data.text, angle: data.angle },
            "Deleted text"
          );
        } else if (kind === "image") {
          await applyMutatingEndpoint(
            `/api/sessions/${state.sid}/images/delete`,
            { page_index: state.pageIndex, bbox: data.bbox, xref: data.xref },
            "Deleted image"
          );
        } else if (kind === "vector") {
          await applyMutatingEndpoint(
            `/api/sessions/${state.sid}/vectors/delete`,
            { page_index: state.pageIndex, bbox: data.bbox },
            "Deleted vector graphic"
          );
        } else if (kind === "annot") {
          await applyMutatingEndpoint(
            `/api/sessions/${state.sid}/annotations/delete`,
            { page_index: state.pageIndex, xref: data.xref },
            "Deleted annotation"
          );
        }
      } catch (e) {
        showToast(e.message, true);
      }
    }
  });

  // Boot with pre-loaded CLI session if provided
  const initSid = document.body.dataset.initialSession;
  if (initSid) {
    apiJson(`/api/sessions/${initSid}/info`)
      .then((doc) => loadSessionData(doc, false))
      .then(() => scanWatermarks())
      .catch((e) => showToast(e.message, true));
  }
})();
