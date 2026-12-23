// 06 Button to progress. For downloads and uploads that take a moment: the button's face
// folds into a bar that shows real progress (bytes received or sent, or model bytes fetched),
// fills to 100%, then opens back into a button saying what's ready ("Open PDF", "Done").
//
//   <button class="pbutton" type="button">
//     <span class="pbutton__face">Download PDF</span>
//     <span class="pbutton__bar" aria-hidden="true"><span class="pbutton__fill"></span></span>
//     <span class="pbutton__status visually-hidden" role="status"></span>
//   </button>
import { reducedMotion, settled } from "./motion.js";

const FOLD = "inset(calc(50% - 3px) 0 calc(50% - 3px) 0 round 999px)";
const OPEN = "inset(0 0 0 0 round 6px)";

export function progressButton(button) {
  const face = button.querySelector(".pbutton__face");
  const bar = button.querySelector(".pbutton__bar");
  const fill = button.querySelector(".pbutton__fill");
  const status = button.querySelector(".pbutton__status");
  const original = face.textContent;
  let lastAnnounced = -1;

  const morph = (el, frames, ms = 260) => (reducedMotion() || !el.animate
    ? Promise.resolve()
    : settled(el.animate(frames, { duration: ms, easing: "cubic-bezier(0.3, 0.7, 0.2, 1)", fill: "forwards" }), ms));

  return {
    async start() {
      button.dataset.state = "progress";
      button.setAttribute("aria-busy", "true");
      fill.style.transform = "scaleX(0)";
      await Promise.all([
        morph(face, [{ clipPath: OPEN, opacity: 1 }, { clipPath: FOLD, opacity: 0 }]),
        morph(bar, [{ opacity: 0, transform: "scaleX(0.6)" }, { opacity: 1, transform: "scaleX(1)" }]),
      ]);
    },
    /** fraction 0..1, or null while the total isn't known yet. */
    report(fraction) {
      const f = fraction === null ? 0.08 : Math.max(0, Math.min(1, fraction));
      fill.style.transform = `scaleX(${f})`;
      button.dataset.indeterminate = fraction === null ? "true" : "";
      const pct = Math.round(f * 100);
      if (fraction !== null && pct >= lastAnnounced + 25) {
        lastAnnounced = pct;
        status.textContent = `${pct}% done`;
      }
    },
    async finish(label = "Done ✓", { href = null } = {}) {
      fill.style.transform = "scaleX(1)";
      await new Promise((r) => setTimeout(r, reducedMotion() ? 0 : 180));
      face.textContent = label;
      status.textContent = label.replace(/[↗✓]/g, "").trim();
      button.dataset.state = "done";
      button.removeAttribute("aria-busy");
      if (href) button.dataset.href = href;
      await Promise.all([
        morph(bar, [{ opacity: 1 }, { opacity: 0 }], 160),
        morph(face, [{ clipPath: FOLD, opacity: 0 }, { clipPath: OPEN, opacity: 1 }]),
      ]);
    },
    async fail(message) {
      status.textContent = message;
      await this.finish("Try again");
      button.dataset.state = "";
    },
    reset() {
      face.textContent = original;
      button.dataset.state = "";
      delete button.dataset.href;
      lastAnnounced = -1;
      for (const el of [face, bar]) el.getAnimations?.().forEach((a) => a.cancel());
      fill.style.transform = "scaleX(0)";
    },
  };
}

/** GET ``url`` and report the bytes received. Resolves with a Blob, or a File when the
 * server names the file (Content-Disposition). */
export async function fetchWithProgress(url, onProgress, init = {}) {
  const resp = await fetch(url, { credentials: "same-origin", ...init });
  if (!resp.ok) throw new Error(`The server said ${resp.status}.`);
  const total = Number(resp.headers.get("Content-Length")) || 0;
  if (!resp.body) {
    onProgress(1);
    return resp.blob();
  }
  const reader = resp.body.getReader();
  const chunks = [];
  let received = 0;
  onProgress(total ? 0 : null);
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    received += value.length;
    onProgress(total ? received / total : null);
  }
  onProgress(1);
  const type = resp.headers.get("Content-Type") || "application/octet-stream";
  const name = /filename="([^"]+)"/.exec(resp.headers.get("Content-Disposition") || "")?.[1];
  return name ? new File(chunks, name, { type }) : new Blob(chunks, { type });
}

/** POST ``body`` (FormData) with upload progress. Resolves with the parsed JSON reply. */
export function uploadWithProgress(url, body, onProgress, headers = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    for (const [k, v] of Object.entries(headers)) xhr.setRequestHeader(k, v);
    xhr.upload.addEventListener("progress", (e) => onProgress(e.lengthComputable ? e.loaded / e.total : null));
    xhr.addEventListener("load", () => {
      onProgress(1);
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(Object.assign(new Error(data?.message || `The server said ${xhr.status}.`), { status: xhr.status, body: data }));
    });
    xhr.addEventListener("error", () => reject(Object.assign(new Error("The upload didn’t reach the server."), { status: 0 })));
    xhr.send(body);
  });
}
