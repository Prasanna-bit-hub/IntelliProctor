// Question text as pictures. Each paragraph, code block and option is drawn on its own canvas,
// where the words would have been, in the font and colour the stylesheet gives that place. The
// words themselves are never in the page: not as text, a label or an attribute, so there's
// nothing to select, copy, or read out of the page with an extension. (They do reach this browser,
// and a picture of the screen shows them; this makes copying harder, not impossible.)
//
// Drawn at the screen's own resolution, and again when the width, the zoom or a font changes.
import { h } from "../lib/dom.js";
import { parseInline, parseRich } from "../lib/richtext.js";
import { graphemes, layoutCode, layoutRuns } from "../lib/text-layout.js";

const CODE_SIZE = 0.92; // inline code, as in base.css
const MAX_SIDE = 8192;  // browsers refuse much larger canvases

const drawings = new WeakMap(); // canvas -> how to draw it

const scale = () => Math.max(1, window.devicePixelRatio || 1);

/** Size a canvas in whole screen pixels, so nothing is stretched, and return its context. */
function prepare(canvas, width, height) {
  const ratio = Math.min(scale(), MAX_SIDE / Math.max(width, height, 1));
  canvas.width = Math.max(1, Math.ceil(width * ratio));
  canvas.height = Math.max(1, Math.ceil(height * ratio));
  canvas.style.width = `${canvas.width / ratio}px`;
  canvas.style.height = `${canvas.height / ratio}px`;
  const g = canvas.getContext("2d");
  g.scale(ratio, ratio);
  g.textBaseline = "alphabetic";
  return g;
}

function styleOf(box) {
  const style = getComputedStyle(box);
  const size = parseFloat(style.fontSize);
  const mono = style.getPropertyValue("--font-mono");
  return {
    size,
    lineHeight: parseFloat(style.lineHeight) || size * 1.4,
    color: style.color,
    shade: style.getPropertyValue("--surface-2"),
    width: box.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
    font: `${style.fontWeight} ${size}px ${style.fontFamily}`,
    code: `${style.fontWeight} ${size * CODE_SIZE}px ${mono}`,
  };
}

/** Where a line's text sits: centred in the line's height, as the browser places it. */
function baseline(g, lineHeight, size) {
  const m = g.measureText("Hg");
  const up = m.fontBoundingBoxAscent || size * 0.95;
  const down = m.fontBoundingBoxDescent || size * 0.25;
  return (lineHeight - up - down) / 2 + up;
}

// Code is drawn a character at a time: drawn whole, the font would join => into an arrow.
function codeWidth(g, text) {
  return graphemes(text).reduce((sum, char) => sum + g.measureText(char).width, 0);
}

function drawCode(g, chars, x, y) {
  for (const char of chars) {
    g.fillText(char, x, y);
    x += g.measureText(char).width;
  }
}

function paragraph(runs) {
  return (canvas, box) => {
    const s = styleOf(box);
    if (s.width <= 0) return;
    // Measured on the canvas it's drawn on: in the page, a canvas takes on the letter spacing there.
    const pen = canvas.getContext("2d");
    const measure = (type, text) => {
      pen.font = type === "code" ? s.code : s.font;
      return type === "code" ? codeWidth(pen, text) : pen.measureText(text).width;
    };
    const pad = s.size * CODE_SIZE * 0.3;
    const lines = layoutRuns(runs, Math.floor(s.width), measure, { pad });
    const width = Math.min(s.width, Math.max(...lines.map((line) => line.width)) + 1);
    const g = prepare(canvas, width, lines.length * s.lineHeight);
    g.font = s.font;
    const base = baseline(g, s.lineHeight, s.size);
    lines.forEach((line, i) => {
      const y = i * s.lineHeight + base;
      for (const part of line.parts) {
        if (part.type === "code") {
          const size = s.size * CODE_SIZE;
          g.fillStyle = s.shade;
          g.beginPath();
          if (g.roundRect) g.roundRect(part.x, y - size, part.width, size * 1.3, 4);
          else g.rect(part.x, y - size, part.width, size * 1.3);
          g.fill();
          g.fillStyle = s.color;
          g.font = s.code;
          drawCode(g, graphemes(part.text), part.x + pad, y);
        } else {
          g.fillStyle = s.color;
          g.font = s.font;
          g.fillText(part.text, part.x, y);
        }
      }
    });
  };
}

// As wide as its longest line: the block around it scrolls sideways, as it does with real text.
function codeBlock(text) {
  const lines = layoutCode(text);
  return (canvas, box) => {
    const s = styleOf(box);
    const pen = canvas.getContext("2d");
    pen.font = s.font;
    const width = Math.max(1, ...lines.map((cells) => codeWidth(pen, cells.join(""))));
    const g = prepare(canvas, width + 1, lines.length * s.lineHeight);
    g.font = s.font;
    g.fillStyle = s.color;
    const base = baseline(g, s.lineHeight, s.size);
    lines.forEach((cells, i) => drawCode(g, cells, 0, i * s.lineHeight + base));
  };
}

function picture(draw) {
  const canvas = h("canvas", { class: "drawn", "aria-hidden": "true" });
  drawings.set(canvas, draw);
  return canvas;
}

/** A question's paragraphs and code blocks, to put in the page and then redraw(). */
export function drawnQuestion(text) {
  return parseRich(text).map((block) => (block.type === "code"
    ? h("div", { class: "rich__code", tabindex: "0", role: "region", "aria-label": "Code, shown as a picture" },
        picture(codeBlock(block.text)))
    : h("p", { class: "rich__text" }, picture(paragraph(parseInline(block.text))))));
}

export const drawnOption = (text) => picture(paragraph(parseInline(text)));

/** Draw every picture inside `root` for the size and style it has now. */
export function redraw(root) {
  for (const canvas of root.querySelectorAll("canvas.drawn")) {
    drawings.get(canvas)?.(canvas, canvas.parentElement);
  }
}

/** Run `draw` whenever what's inside `root` no longer fits: a new width, zoom level or font, or
 *  also a new `height`. */
export function onReflow(root, draw, signal, { height = false } = {}) {
  let seen = "";
  const check = () => {
    const now = `${root.clientWidth}x${height ? root.clientHeight : ""}@${scale()}`;
    if (now === seen || !root.clientWidth) return;
    seen = now;
    draw();
  };
  const sizes = new ResizeObserver(check);
  sizes.observe(root);
  signal.addEventListener("abort", () => sizes.disconnect());
  window.addEventListener("resize", check, { signal });
  document.fonts?.addEventListener("loadingdone", draw, { signal });
}

/** An image the same way, so it can't be dragged out of the page or saved from it. */
export async function drawImage(canvas, blob) {
  const image = await createImageBitmap(blob);
  canvas.width = image.width;
  canvas.height = image.height;
  canvas.getContext("2d").drawImage(image, 0, 0);
  image.close();
}

/** Faint tiles of `lines` over the whole canvas, which lies behind the question: a photo or a
 *  screenshot of the exam then says whose it was. */
export function drawWatermark(canvas, lines) {
  const box = canvas.parentElement;
  const [width, height] = [box.clientWidth, box.clientHeight];
  if (!width || !height || !lines.length) return;
  const g = prepare(canvas, width, height);
  const style = getComputedStyle(canvas);
  g.fillStyle = style.color;
  g.font = `${style.fontSize} ${style.getPropertyValue("--font-mono")}`;
  const size = parseFloat(style.fontSize);
  const across = Math.max(...lines.map((line) => g.measureText(line).width)) + size * 4;
  const down = size * 8;
  g.rotate(-Math.PI / 9);
  const reach = Math.hypot(width, height);
  for (let row = 0, y = 0; y < reach * 1.4; row += 1, y += down) {
    for (let x = -reach - (row % 2) * (across / 2); x < reach; x += across) {
      lines.forEach((line, i) => g.fillText(line, x, y + i * size * 1.4));
    }
  }
}
