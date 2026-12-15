/**
 * Interactive New Year Card & Collage Studio (HTML5 Canvas)
 * Supports: backgrounds, freehand brush/eraser, draggable/resizable/rotatable
 * images (upload, drag-drop, Ctrl+V paste), text blocks, and festive stickers.
 */
(function () {
  const W = 900;
  const H = 560;

  const BG_PRESETS = [
    { id: "cream", label: "Кремовый", type: "solid", color: "#fffdf7", dark: false },
    { id: "mint", label: "Мятный", type: "gradient", from: "#e6f7f4", to: "#cffafe", dark: false },
    { id: "night", label: "Ночь", type: "gradient", from: "#0f172a", to: "#1e1b4b", dark: true },
    { id: "bordeaux", label: "Бордо", type: "gradient", from: "#4c0519", to: "#881337", dark: true },
    { id: "pink", label: "Розовый", type: "gradient", from: "#ffd6e7", to: "#fbcfe8", dark: false },
    { id: "white", label: "Белый", type: "solid", color: "#ffffff", dark: false },
  ];

  const STICKERS = ["🎄", "🎁", "❄️", "🥂", "⭐", "🎅", "☃️", "✨", "🔥", "❤️", "🐱", "2027"];

  window.initCollageStudio = function initCollageStudio(rootEl) {
    if (!rootEl) return null;

    const canvas = rootEl.querySelector("#collage-canvas");
    const ctx = canvas.getContext("2d");
    canvas.width = W;
    canvas.height = H;

    // Offscreen canvas for freehand drawing
    const drawCanvas = document.createElement("canvas");
    drawCanvas.width = W;
    drawCanvas.height = H;
    const drawCtx = drawCanvas.getContext("2d");

    let currentBg = BG_PRESETS[0];
    let showDots = true;
    let tool = "select"; // 'select' | 'brush' | 'eraser'
    let brushColor = "#e11d6b";
    let brushSize = 6;
    let items = []; // { id, type: 'image'|'text'|'sticker', x, y, w, h, rot, ... }
    let selectedId = null;
    let drawDirty = false;
    let undoStack = [];

    // Interaction state
    let dragging = false;
    let dragMode = null; // 'move' | 'resize' | 'draw'
    let dragOffsetX = 0;
    let dragOffsetY = 0;
    let startDist = 0;
    let startScale = 1;
    let lastDrawPt = null;

    // DOM refs
    const toolBtns = rootEl.querySelectorAll("[data-tool]");
    const brushControls = rootEl.querySelector("#brush-controls");
    const colorInput = rootEl.querySelector("#brush-color");
    const sizeInput = rootEl.querySelector("#brush-size");
    const sizeVal = rootEl.querySelector("#brush-size-val");
    const bgRow = rootEl.querySelector("#bg-presets");
    const stickerRow = rootEl.querySelector("#sticker-presets");
    const selectedControls = rootEl.querySelector("#selected-controls");
    const imgInput = rootEl.querySelector("#collage-img-input");

    // Populate backgrounds
    BG_PRESETS.forEach((bg) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "studio-swatch" + (bg.id === currentBg.id ? " active" : "");
      btn.title = bg.label;
      btn.style.background =
        bg.type === "gradient" ? `linear-gradient(135deg, ${bg.from}, ${bg.to})` : bg.color;
      btn.addEventListener("click", () => {
        currentBg = bg;
        bgRow.querySelectorAll(".studio-swatch").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        render();
      });
      bgRow.appendChild(btn);
    });

    // Populate stickers
    STICKERS.forEach((sym) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "studio-sticker-btn";
      btn.textContent = sym;
      btn.title = `Добавить ${sym}`;
      btn.addEventListener("click", () => {
        pushUndo();
        const isYear = sym === "2027";
        const item = {
          id: cryptoId(),
          type: isYear ? "text" : "sticker",
          text: sym,
          x: W / 2 + (Math.random() * 80 - 40),
          y: H / 2 + (Math.random() * 80 - 40),
          size: isYear ? 64 : 78,
          rot: (Math.random() * 16 - 8) * (Math.PI / 180),
          color: "#e11d6b",
          bgStyle: isYear ? "pink" : "none",
          font: "JetBrains Mono",
        };
        items.push(item);
        selectedId = item.id;
        setTool("select");
        render();
      });
      stickerRow.appendChild(btn);
    });

    function cryptoId() {
      return Math.random().toString(36).slice(2, 10);
    }

    function pushUndo() {
      if (undoStack.length >= 20) undoStack.shift();
      undoStack.push({
        drawData: drawCtx.getImageData(0, 0, W, H),
        drawDirty,
        items: items.map((it) => ({ ...it })),
      });
    }

    function undo() {
      if (!undoStack.length) return;
      const snap = undoStack.pop();
      drawCtx.putImageData(snap.drawData, 0, 0);
      drawDirty = snap.drawDirty;
      items = snap.items;
      if (selectedId && !items.some((i) => i.id === selectedId)) {
        selectedId = null;
      }
      updateSelectedUI();
      render();
    }

    function setTool(nextTool) {
      tool = nextTool;
      toolBtns.forEach((b) => b.classList.toggle("active", b.dataset.tool === tool));
      if (brushControls) {
        brushControls.style.display = tool === "brush" || tool === "eraser" ? "flex" : "none";
      }
      canvas.style.cursor = tool === "select" ? "default" : "crosshair";
      if (tool !== "select") {
        selectedId = null;
        updateSelectedUI();
        render();
      }
    }

    toolBtns.forEach((btn) => {
      btn.addEventListener("click", () => setTool(btn.dataset.tool));
    });

    if (colorInput) {
      colorInput.addEventListener("input", (e) => {
        brushColor = e.target.value;
        if (tool === "eraser") setTool("brush");
      });
    }
    rootEl.querySelectorAll("[data-color]").forEach((btn) => {
      btn.addEventListener("click", () => {
        brushColor = btn.dataset.color;
        if (colorInput) colorInput.value = brushColor;
        setTool("brush");
      });
    });
    if (sizeInput) {
      sizeInput.addEventListener("input", (e) => {
        brushSize = parseInt(e.target.value, 10) || 6;
        if (sizeVal) sizeVal.textContent = `${brushSize}px`;
      });
    }

    // Undo & Clear
    rootEl.querySelector("#btn-undo")?.addEventListener("click", undo);
    rootEl.querySelector("#btn-clear")?.addEventListener("click", () => {
      if (!drawDirty && items.length === 0) return;
      pushUndo();
      drawCtx.clearRect(0, 0, W, H);
      drawDirty = false;
      items = [];
      selectedId = null;
      updateSelectedUI();
      render();
    });

    // Dots toggle
    rootEl.querySelector("#btn-dots")?.addEventListener("click", (e) => {
      showDots = !showDots;
      e.currentTarget.classList.toggle("active", showDots);
      render();
    });

    // Add text modal/prompt
    rootEl.querySelector("#btn-add-text")?.addEventListener("click", () => openTextEditor(null));

    function openTextEditor(existingItem) {
      const text = window.prompt(
        "Введи текст для открытки (можно в несколько строк через \\n):",
        existingItem ? existingItem.text.replace(/\n/g, "\\n") : "С Новым 2027 годом!"
      );
      if (text === null) return;
      const clean = text.replace(/\\n/g, "\n").trim();
      if (!clean) return;

      pushUndo();
      if (existingItem) {
        existingItem.text = clean;
        selectedId = existingItem.id;
      } else {
        const item = {
          id: cryptoId(),
          type: "text",
          text: clean,
          x: W / 2,
          y: H / 2,
          size: 36,
          rot: 0,
          color: currentBg.dark ? "#ffffff" : "#111827",
          bgStyle: currentBg.dark ? "dark" : "white",
          font: "Rubik",
        };
        items.push(item);
        selectedId = item.id;
      }
      setTool("select");
      updateSelectedUI();
      render();
    }

    // Add image(s)
    function addImageFromFile(file) {
      if (!file || !file.type.startsWith("image/")) return;
      const reader = new FileReader();
      reader.onload = (ev) => {
        const img = new Image();
        img.onload = () => {
          pushUndo();
          const maxDim = 300;
          const scale = Math.min(1, maxDim / Math.max(img.width, img.height));
          const w = Math.max(48, Math.round(img.width * scale));
          const h = Math.max(48, Math.round(img.height * scale));
          const item = {
            id: cryptoId(),
            type: "image",
            img,
            x: W / 2 + (Math.random() * 60 - 30),
            y: H / 2 + (Math.random() * 60 - 30),
            w,
            h,
            rot: 0,
          };
          items.push(item);
          selectedId = item.id;
          setTool("select");
          updateSelectedUI();
          render();
        };
        img.src = ev.target.result;
      };
      reader.readAsDataURL(file);
    }

    rootEl.querySelector("#btn-add-img")?.addEventListener("click", () => imgInput?.click());
    imgInput?.addEventListener("change", (e) => {
      Array.from(e.target.files || []).forEach(addImageFromFile);
      e.target.value = "";
    });

    // Drag & drop onto canvas
    canvas.addEventListener("dragover", (e) => {
      e.preventDefault();
      canvas.classList.add("drag-over");
    });
    canvas.addEventListener("dragleave", () => canvas.classList.remove("drag-over"));
    canvas.addEventListener("drop", (e) => {
      e.preventDefault();
      canvas.classList.remove("drag-over");
      Array.from(e.dataTransfer?.files || []).forEach(addImageFromFile);
    });

    // Paste image from clipboard (Ctrl+V)
    document.addEventListener("paste", (e) => {
      if (!rootEl.offsetParent) return;
      const clipItems = e.clipboardData?.items || [];
      for (const ci of clipItems) {
        if (ci.type.startsWith("image/")) {
          const file = ci.getAsFile();
          if (file) addImageFromFile(file);
        }
      }
    });

    // Selected item controls
    function getSelected() {
      return items.find((i) => i.id === selectedId) || null;
    }

    function updateSelectedUI() {
      const sel = getSelected();
      if (!selectedControls) return;
      selectedControls.style.display = sel ? "flex" : "none";
      const textOnly = rootEl.querySelectorAll(".text-only-ctrl");
      textOnly.forEach((el) => {
        el.style.display = sel && sel.type === "text" ? "inline-flex" : "none";
      });
    }

    rootEl.querySelector("#sel-smaller")?.addEventListener("click", () => {
      const sel = getSelected();
      if (!sel) return;
      pushUndo();
      if (sel.type === "image") {
        sel.w = Math.max(36, Math.round(sel.w * 0.85));
        sel.h = Math.max(36, Math.round(sel.h * 0.85));
      } else {
        sel.size = Math.max(16, Math.round(sel.size * 0.85));
      }
      render();
    });

    rootEl.querySelector("#sel-bigger")?.addEventListener("click", () => {
      const sel = getSelected();
      if (!sel) return;
      pushUndo();
      if (sel.type === "image") {
        sel.w = Math.min(820, Math.round(sel.w * 1.18));
        sel.h = Math.min(520, Math.round(sel.h * 1.18));
      } else {
        sel.size = Math.min(180, Math.round(sel.size * 1.18));
      }
      render();
    });

    rootEl.querySelector("#sel-rot-l")?.addEventListener("click", () => {
      const sel = getSelected();
      if (!sel) return;
      pushUndo();
      sel.rot -= (12 * Math.PI) / 180;
      render();
    });

    rootEl.querySelector("#sel-rot-r")?.addEventListener("click", () => {
      const sel = getSelected();
      if (!sel) return;
      pushUndo();
      sel.rot += (12 * Math.PI) / 180;
      render();
    });

    rootEl.querySelector("#sel-front")?.addEventListener("click", () => {
      const idx = items.findIndex((i) => i.id === selectedId);
      if (idx < 0 || idx === items.length - 1) return;
      pushUndo();
      const [it] = items.splice(idx, 1);
      items.push(it);
      render();
    });

    rootEl.querySelector("#sel-edit-text")?.addEventListener("click", () => {
      const sel = getSelected();
      if (sel && sel.type === "text") openTextEditor(sel);
    });

    rootEl.querySelector("#sel-text-style")?.addEventListener("click", () => {
      const sel = getSelected();
      if (!sel || sel.type !== "text") return;
      pushUndo();
      const styles = ["white", "dark", "pink", "none"];
      const next = styles[(styles.indexOf(sel.bgStyle) + 1) % styles.length];
      sel.bgStyle = next;
      if (next === "white") sel.color = "#111827";
      else if (next === "dark" || next === "pink") sel.color = "#ffffff";
      render();
    });

    rootEl.querySelector("#sel-delete")?.addEventListener("click", () => {
      const idx = items.findIndex((i) => i.id === selectedId);
      if (idx < 0) return;
      pushUndo();
      items.splice(idx, 1);
      selectedId = null;
      updateSelectedUI();
      render();
    });

    // Coordinate conversion
    function getCanvasPt(e) {
      const rect = canvas.getBoundingClientRect();
      const clientX = e.touches ? e.touches[0].clientX : e.clientX;
      const clientY = e.touches ? e.touches[0].clientY : e.clientY;
      return {
        x: ((clientX - rect.left) / rect.width) * W,
        y: ((clientY - rect.top) / rect.height) * H,
      };
    }

    function measureItemBox(item) {
      if (item.type === "image") {
        return { w: item.w, h: item.h };
      }
      if (item.type === "sticker") {
        return { w: item.size * 1.15, h: item.size * 1.15 };
      }
      ctx.save();
      ctx.font = `700 ${item.size}px "${item.font || "Rubik"}", sans-serif`;
      const lines = item.text.split("\n");
      let maxW = 0;
      for (const line of lines) {
        maxW = Math.max(maxW, ctx.measureText(line).width);
      }
      ctx.restore();
      const padX = item.bgStyle !== "none" ? 28 : 10;
      const padY = item.bgStyle !== "none" ? 16 : 8;
      return {
        w: maxW + padX * 2,
        h: lines.length * item.size * 1.2 + padY * 2,
      };
    }

    function hitTest(pt) {
      // Check resize handle of selected item first
      const sel = getSelected();
      if (sel) {
        const box = measureItemBox(sel);
        const cos = Math.cos(-sel.rot);
        const sin = Math.sin(-sel.rot);
        const dx = pt.x - sel.x;
        const dy = pt.y - sel.y;
        const lx = dx * cos - dy * sin;
        const ly = dx * sin + dy * cos;
        if (Math.hypot(lx - box.w / 2, ly - box.h / 2) <= 20) {
          return { item: sel, mode: "resize" };
        }
      }

      for (let i = items.length - 1; i >= 0; i--) {
        const it = items[i];
        const box = measureItemBox(it);
        const cos = Math.cos(-it.rot);
        const sin = Math.sin(-it.rot);
        const dx = pt.x - it.x;
        const dy = pt.y - it.y;
        const lx = dx * cos - dy * sin;
        const ly = dx * sin + dy * cos;
        if (Math.abs(lx) <= box.w / 2 + 6 && Math.abs(ly) <= box.h / 2 + 6) {
          return { item: it, mode: "move" };
        }
      }
      return null;
    }

    function onPointerDown(e) {
      if (e.button && e.button !== 0) return;
      const pt = getCanvasPt(e);

      if (tool === "brush" || tool === "eraser") {
        e.preventDefault();
        pushUndo();
        dragging = true;
        dragMode = "draw";
        lastDrawPt = pt;
        drawSegment(pt, pt);
        render();
        return;
      }

      const hit = hitTest(pt);
      if (hit) {
        e.preventDefault();
        pushUndo();
        selectedId = hit.item.id;
        dragging = true;
        dragMode = hit.mode;
        if (dragMode === "move") {
          dragOffsetX = pt.x - hit.item.x;
          dragOffsetY = pt.y - hit.item.y;
        } else if (dragMode === "resize") {
          startDist = Math.max(10, Math.hypot(pt.x - hit.item.x, pt.y - hit.item.y));
          startScale = hit.item.type === "image" ? hit.item.w : hit.item.size;
          hit.item._startH = hit.item.h;
        }
        updateSelectedUI();
        render();
      } else {
        if (selectedId !== null) {
          selectedId = null;
          updateSelectedUI();
          render();
        }
      }
    }

    function onPointerMove(e) {
      if (!dragging) return;
      e.preventDefault();
      const pt = getCanvasPt(e);

      if (dragMode === "draw") {
        drawSegment(lastDrawPt, pt);
        lastDrawPt = pt;
        render();
        return;
      }

      const sel = getSelected();
      if (!sel) return;

      if (dragMode === "move") {
        sel.x = pt.x - dragOffsetX;
        sel.y = pt.y - dragOffsetY;
      } else if (dragMode === "resize") {
        const dist = Math.max(10, Math.hypot(pt.x - sel.x, pt.y - sel.y));
        const ratio = dist / startDist;
        if (sel.type === "image") {
          sel.w = Math.max(36, Math.min(840, Math.round(startScale * ratio)));
          sel.h = Math.max(36, Math.min(540, Math.round((sel._startH || sel.h) * ratio)));
        } else {
          sel.size = Math.max(16, Math.min(180, Math.round(startScale * ratio)));
        }
      }
      render();
    }

    function onPointerUp() {
      dragging = false;
      dragMode = null;
      lastDrawPt = null;
    }

    function drawSegment(p1, p2) {
      drawCtx.save();
      drawCtx.lineCap = "round";
      drawCtx.lineJoin = "round";
      drawCtx.lineWidth = brushSize;
      if (tool === "eraser") {
        drawCtx.globalCompositeOperation = "destination-out";
        drawCtx.strokeStyle = "rgba(0,0,0,1)";
      } else {
        drawCtx.globalCompositeOperation = "source-over";
        drawCtx.strokeStyle = brushColor;
        drawDirty = true;
      }
      drawCtx.beginPath();
      drawCtx.moveTo(p1.x, p1.y);
      drawCtx.lineTo(p2.x, p2.y);
      drawCtx.stroke();
      drawCtx.restore();
    }

    canvas.addEventListener("mousedown", onPointerDown);
    window.addEventListener("mousemove", onPointerMove);
    window.addEventListener("mouseup", onPointerUp);

    canvas.addEventListener("touchstart", onPointerDown, { passive: false });
    window.addEventListener("touchmove", onPointerMove, { passive: false });
    window.addEventListener("touchend", onPointerUp);

    canvas.addEventListener("dblclick", (e) => {
      const pt = getCanvasPt(e);
      const hit = hitTest(pt);
      if (hit && hit.item.type === "text") {
        openTextEditor(hit.item);
      }
    });

    function render(forExport = false) {
      // 1. Background
      if (currentBg.type === "gradient") {
        const g = ctx.createLinearGradient(0, 0, W, H);
        g.addColorStop(0, currentBg.from);
        g.addColorStop(1, currentBg.to);
        ctx.fillStyle = g;
      } else {
        ctx.fillStyle = currentBg.color;
      }
      ctx.fillRect(0, 0, W, H);

      // Optional subtle snow dots
      if (showDots) {
        ctx.fillStyle = currentBg.dark ? "rgba(255,255,255,0.12)" : "rgba(17,24,39,0.06)";
        for (let gx = 24; gx < W; gx += 32) {
          for (let gy = 24; gy < H; gy += 32) {
            ctx.beginPath();
            ctx.arc(gx, gy, 1.5, 0, Math.PI * 2);
            ctx.fill();
          }
        }
      }

      // 2. Freehand drawing layer
      ctx.drawImage(drawCanvas, 0, 0);

      // 3. Items
      for (const it of items) {
        ctx.save();
        ctx.translate(it.x, it.y);
        ctx.rotate(it.rot || 0);

        if (it.type === "image") {
          ctx.drawImage(it.img, -it.w / 2, -it.h / 2, it.w, it.h);
        } else if (it.type === "sticker") {
          ctx.font = `${it.size}px "Segoe UI Emoji", "Apple Color Emoji", sans-serif`;
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(it.text, 0, 4);
        } else if (it.type === "text") {
          const box = measureItemBox(it);
          if (it.bgStyle !== "none") {
            ctx.fillStyle =
              it.bgStyle === "pink"
                ? "#e11d6b"
                : it.bgStyle === "dark"
                ? "#111827"
                : "#ffffff";
            roundRect(ctx, -box.w / 2, -box.h / 2, box.w, box.h, 12);
            ctx.fill();
            ctx.lineWidth = 2.5;
            ctx.strokeStyle = it.bgStyle === "dark" ? "#38c2f6" : "#111827";
            ctx.stroke();
          }
          ctx.font = `700 ${it.size}px "${it.font || "Rubik"}", sans-serif`;
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillStyle = it.color || "#111827";
          const lines = it.text.split("\n");
          const lineH = it.size * 1.2;
          const startY = -((lines.length - 1) * lineH) / 2;
          lines.forEach((line, idx) => {
            ctx.fillText(line, 0, startY + idx * lineH);
          });
        }

        // Selection outline
        if (!forExport && it.id === selectedId) {
          const box = measureItemBox(it);
          ctx.strokeStyle = "#e11d6b";
          ctx.lineWidth = 2;
          ctx.setLineDash([6, 4]);
          ctx.strokeRect(-box.w / 2 - 4, -box.h / 2 - 4, box.w + 8, box.h + 8);
          ctx.setLineDash([]);

          // Resize handle
          ctx.fillStyle = "#e11d6b";
          ctx.strokeStyle = "#ffffff";
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.arc(box.w / 2 + 4, box.h / 2 + 4, 8, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
        }
        ctx.restore();
      }
    }

    function roundRect(c, x, y, w, h, r) {
      c.beginPath();
      c.moveTo(x + r, y);
      c.arcTo(x + w, y, x + w, y + h, r);
      c.arcTo(x + w, y + h, x, y + h, r);
      c.arcTo(x, y + h, x, y, r);
      c.arcTo(x, y, x + w, y, r);
      c.closePath();
    }

    render();

    return {
      hasContent() {
        return drawDirty || items.length > 0;
      },
      exportBlob() {
        return new Promise((resolve) => {
          render(true);
          canvas.toBlob(
            (blob) => {
              render(false);
              resolve(blob);
            },
            "image/png",
            0.92
          );
        });
      },
    };
  };
})();
