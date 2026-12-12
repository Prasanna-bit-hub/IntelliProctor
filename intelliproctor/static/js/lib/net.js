// Small networking helpers shared by the candidate pages.

/** Fetch a binary asset, reporting progress as a 0..1 fraction (null when size unknown). */
export async function fetchWithProgress(url, onProgress = () => {}, init = {}) {
  const resp = await fetch(url, init);
  if (!resp.ok) throw new Error(`Couldn't download ${url} (${resp.status})`);
  const total = Number(resp.headers.get("Content-Length")) || 0;
  if (!resp.body || !total) {
    const buf = new Uint8Array(await resp.arrayBuffer());
    onProgress(1);
    return buf;
  }
  const reader = resp.body.getReader();
  const chunks = [];
  let received = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    received += value.length;
    onProgress(Math.min(received / total, 1));
  }
  const out = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.length;
  }
  onProgress(1);
  return out;
}

/** Warm the HTTP cache for a file a library will fetch itself, with progress. */
export async function prefetch(url, onProgress) {
  await fetchWithProgress(url, onProgress, { mode: "cors", credentials: "omit" });
}

export function uuid() {
  if (globalThis.crypto?.randomUUID) return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Monotonic wall-clock milliseconds (immune to system clock changes mid-exam). */
export const clock = () => performance.timeOrigin + performance.now();
