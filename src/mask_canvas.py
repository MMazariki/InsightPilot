"""A canvas to paint a mask over a picture (Streamlit components v2, inline
HTML/JS, no build step).

``mask_canvas(image, key)`` shows ``image`` with tools: brush, eraser,
rectangle, brush size, whole image, invert, undo and clear. It returns the
mask as a black/white ``PIL.Image`` the size of ``image`` (white = change),
or None while nothing is painted. The painting survives reruns.
"""

import base64
import hashlib
import io

import streamlit as st
from PIL import Image

# The picture is sent to the browser at most this large; the mask comes back
# at this size and is scaled up to the original.
DISPLAY_MAX = 1024

_HTML = """
<div class="mc">
  <div class="mc-bar">
    <div class="mc-group" role="group" aria-label="Tool">
      <button data-tool="brush" class="on" title="Paint the area to change (B)">&#128396; Brush</button>
      <button data-tool="erase" title="Remove paint (E)">&#9003; Eraser</button>
      <button data-tool="rect" title="Drag a rectangle (R)">&#9634; Rectangle</button>
    </div>
    <label class="mc-size">Size <input type="range" min="4" max="200" value="40"><span>40</span></label>
    <div class="mc-group">
      <button data-act="all" title="Select the whole image">&#9635; Whole image</button>
      <button data-act="invert" title="Swap painted and unpainted">&#8646; Invert</button>
      <button data-act="undo" title="Undo (Ctrl+Z)">&#8630; Undo</button>
      <button data-act="clear" title="Remove all paint">&#10005; Clear</button>
    </div>
  </div>
  <div class="mc-stage">
    <img class="mc-img" alt="Picture to edit">
    <canvas class="mc-paint"></canvas>
    <canvas class="mc-cursor"></canvas>
  </div>
  <div class="mc-note">Paint over the part to change. The mask can cover the whole image.</div>
</div>
"""

_CSS = """
.mc { font: 13px var(--st-font, system-ui); color: var(--st-text-color); }
.mc-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 8px; }
.mc-group { display: inline-flex; gap: 4px; flex-wrap: wrap; }
.mc button {
  font: inherit; padding: 5px 10px; border-radius: 8px; cursor: pointer;
  border: 1px solid var(--st-border-color, #D0D5DD);
  background: var(--st-background-color); color: var(--st-text-color);
}
.mc button:hover { border-color: var(--st-primary-color); }
.mc button.on { background: var(--st-primary-color); border-color: var(--st-primary-color); color: #fff; }
.mc-size { display: inline-flex; align-items: center; gap: 6px; }
.mc-size input { width: 110px; accent-color: var(--st-primary-color); }
.mc-size span { min-width: 26px; text-align: right; font-variant-numeric: tabular-nums; }
.mc-stage { position: relative; display: inline-block; max-width: 100%; line-height: 0;
  border-radius: 10px; overflow: hidden; border: 1px solid var(--st-border-color, #D0D5DD); }
.mc-img { display: block; max-width: 100%; max-height: 70vh; user-select: none; -webkit-user-drag: none; }
.mc-stage canvas { position: absolute; inset: 0; width: 100%; height: 100%; touch-action: none; }
.mc-paint { opacity: .5; cursor: none; }
.mc-cursor { pointer-events: none; }
.mc-note { margin-top: 6px; opacity: .7; font-size: 12px; }
"""

_JS = r"""
const STATES = new WeakMap();

export default function (component) {
  const { data, parentElement, setStateValue } = component;
  const root = parentElement.querySelector(".mc");
  const img = root.querySelector(".mc-img");
  const paint = root.querySelector(".mc-paint");
  const cursor = root.querySelector(".mc-cursor");
  const ctx = paint.getContext("2d");
  const cctx = cursor.getContext("2d");
  const range = root.querySelector(".mc-size input");
  const sizeLabel = root.querySelector(".mc-size span");
  const COLOR = "rgb(255,40,80)";

  let st = STATES.get(parentElement);
  if (!st) {
    st = { id: null, tool: "brush", size: 40, undo: [], drawing: false, last: null, start: null, snap: null };
    STATES.set(parentElement, st);
  }

  function sendMask() {
    // White where painted, black elsewhere, at the picture's size.
    const out = document.createElement("canvas");
    out.width = paint.width; out.height = paint.height;
    const o = out.getContext("2d");
    o.fillStyle = "#000"; o.fillRect(0, 0, out.width, out.height);
    const src = ctx.getImageData(0, 0, paint.width, paint.height);
    const dst = o.getImageData(0, 0, out.width, out.height);
    let any = false;
    for (let i = 3; i < src.data.length; i += 4) {
      if (src.data[i] > 0) { dst.data[i - 3] = dst.data[i - 2] = dst.data[i - 1] = 255; any = true; }
    }
    o.putImageData(dst, 0, 0);
    setStateValue("mask", any ? out.toDataURL("image/png") : null);
  }
  function pushUndo() {
    st.undo.push(ctx.getImageData(0, 0, paint.width, paint.height));
    if (st.undo.length > 30) st.undo.shift();
  }
  function scale() { return paint.width / paint.getBoundingClientRect().width; }
  function point(e) {
    const r = paint.getBoundingClientRect();
    return { x: (e.clientX - r.left) * scale(), y: (e.clientY - r.top) * scale() };
  }
  function stroke(a, b) {
    ctx.globalCompositeOperation = st.tool === "erase" ? "destination-out" : "source-over";
    ctx.strokeStyle = COLOR; ctx.fillStyle = COLOR;
    ctx.lineWidth = st.size * scale(); ctx.lineCap = "round"; ctx.lineJoin = "round";
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
  }
  function drawCursor(p) {
    cctx.clearRect(0, 0, cursor.width, cursor.height);
    if (!p || st.tool === "rect") return;
    cctx.lineWidth = 2 * scale(); cctx.strokeStyle = "#fff";
    cctx.beginPath(); cctx.arc(p.x, p.y, st.size * scale() / 2, 0, Math.PI * 2); cctx.stroke();
    cctx.lineWidth = 1 * scale(); cctx.strokeStyle = "#000"; cctx.stroke();
  }

  function setup() {
    if (st.id !== data.id) {
      // A new picture: fresh, empty mask.
      st.id = data.id; st.undo = [];
      paint.width = cursor.width = data.width;
      paint.height = cursor.height = data.height;
      ctx.clearRect(0, 0, paint.width, paint.height);
      setStateValue("mask", null);
    }
  }
  if (img.getAttribute("src") !== data.src) img.setAttribute("src", data.src);
  setup();
  range.value = st.size; sizeLabel.textContent = st.size;
  root.querySelectorAll("[data-tool]").forEach(b => b.classList.toggle("on", b.dataset.tool === st.tool));

  root.querySelectorAll("[data-tool]").forEach(b => b.onclick = () => {
    st.tool = b.dataset.tool;
    root.querySelectorAll("[data-tool]").forEach(x => x.classList.toggle("on", x === b));
    paint.style.cursor = st.tool === "rect" ? "crosshair" : "none";
  });
  range.oninput = () => { st.size = +range.value; sizeLabel.textContent = range.value; };
  root.querySelectorAll("[data-act]").forEach(b => b.onclick = () => {
    const act = b.dataset.act;
    if (act === "undo") {
      const prev = st.undo.pop(); if (!prev) return;
      ctx.putImageData(prev, 0, 0);
    } else {
      pushUndo();
      ctx.globalCompositeOperation = "source-over";
      if (act === "clear") ctx.clearRect(0, 0, paint.width, paint.height);
      if (act === "all") { ctx.fillStyle = COLOR; ctx.fillRect(0, 0, paint.width, paint.height); }
      if (act === "invert") {
        const d = ctx.getImageData(0, 0, paint.width, paint.height);
        for (let i = 0; i < d.data.length; i += 4) {
          const on = d.data[i + 3] > 0;
          d.data[i] = 255; d.data[i + 1] = 40; d.data[i + 2] = 80; d.data[i + 3] = on ? 0 : 255;
        }
        ctx.putImageData(d, 0, 0);
      }
    }
    sendMask();
  });

  paint.onpointerdown = (e) => {
    paint.setPointerCapture(e.pointerId);
    pushUndo(); st.drawing = true;
    const p = point(e); st.last = p; st.start = p;
    if (st.tool === "rect") st.snap = ctx.getImageData(0, 0, paint.width, paint.height);
    else stroke(p, p);
  };
  paint.onpointermove = (e) => {
    const p = point(e);
    drawCursor(p);
    if (!st.drawing) return;
    if (st.tool === "rect") {
      ctx.putImageData(st.snap, 0, 0);
      ctx.globalCompositeOperation = "source-over"; ctx.fillStyle = COLOR;
      ctx.fillRect(Math.min(st.start.x, p.x), Math.min(st.start.y, p.y),
                   Math.abs(p.x - st.start.x), Math.abs(p.y - st.start.y));
    } else { stroke(st.last, p); st.last = p; }
  };
  const end = () => { if (!st.drawing) return; st.drawing = false; st.snap = null; sendMask(); };
  paint.onpointerup = end; paint.onpointercancel = end;
  paint.onpointerleave = () => drawCursor(null);
  root.onkeydown = (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "z") { root.querySelector('[data-act="undo"]').click(); e.preventDefault(); }
  };
  root.tabIndex = 0;
}
"""

_component = st.components.v2.component("insightpilot.mask_canvas", html=_HTML, css=_CSS,
                                        js=_JS)


def display_copy(image):
    """``(data_url, size)`` of the picture as sent to the browser."""

    shown = image.convert("RGB")
    shown.thumbnail((DISPLAY_MAX, DISPLAY_MAX), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    shown.save(buffer, format="JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode(), shown.size


def decode_mask(data_url, size):
    """The browser's PNG data URL as a black/white mask of ``size``."""

    if not data_url or "," not in data_url:
        return None
    raw = base64.b64decode(data_url.split(",", 1)[1])
    mask = Image.open(io.BytesIO(raw)).convert("L").resize(size, Image.Resampling.NEAREST)
    mask = mask.point(lambda v: 255 if v >= 128 else 0)
    return mask if mask.getbbox() else None


def mask_canvas(image, key, image_id=None):
    src, (width, height) = display_copy(image)
    image_id = image_id or hashlib.sha1(src.encode()).hexdigest()[:16]
    result = _component(key=key, data={"src": src, "width": width, "height": height,
                                       "id": image_id},
                        default={"mask": None}, on_mask_change=lambda: None)
    return decode_mask(getattr(result, "mask", None), image.size)
