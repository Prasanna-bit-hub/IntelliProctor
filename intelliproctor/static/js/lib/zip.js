// A small ZIP reader for the roster upload: lists the files and inflates them with the
// browser's own DecompressionStream. Stored and deflated entries only; no ZIP64, no
// encryption. Limits keep a hostile archive (a "zip bomb") from eating the admin's memory.

const EOCD = 0x06054b50;
const CENTRAL = 0x02014b50;
const LOCAL = 0x04034b50;

export const ZIP_LIMITS = { entries: 2000, entryBytes: 15 * 1024 * 1024, totalBytes: 300 * 1024 * 1024 };

export class ZipError extends Error {}

function findEnd(view) {
  // The end record is 22 bytes plus a comment of up to 65535 bytes, at the very end.
  const stop = Math.max(0, view.byteLength - 22 - 0xffff);
  for (let i = view.byteLength - 22; i >= stop; i -= 1) {
    if (view.getUint32(i, true) === EOCD) return i;
  }
  throw new ZipError("This isn’t a ZIP file, or it’s damaged.");
}

const decoder = new TextDecoder();

/** The files in a ZIP (an ArrayBuffer): [{ name, size, read() -> Promise<Uint8Array> }]. */
export function listZip(buffer, limits = ZIP_LIMITS) {
  const view = new DataView(buffer);
  const end = findEnd(view);
  const count = view.getUint16(end + 10, true);
  let at = view.getUint32(end + 16, true);
  if (count === 0xffff || at === 0xffffffff) throw new ZipError("ZIP64 archives aren’t supported. Re-save it as a normal ZIP.");
  if (count > limits.entries) throw new ZipError(`That ZIP has ${count} files; the limit is ${limits.entries}.`);

  const files = [];
  let total = 0;
  for (let n = 0; n < count; n += 1) {
    if (at + 46 > view.byteLength || view.getUint32(at, true) !== CENTRAL) {
      throw new ZipError("This ZIP file is damaged.");
    }
    const flags = view.getUint16(at + 8, true);
    const method = view.getUint16(at + 10, true);
    const packed = view.getUint32(at + 20, true);
    const size = view.getUint32(at + 24, true);
    const nameLength = view.getUint16(at + 28, true);
    const extraLength = view.getUint16(at + 30, true);
    const commentLength = view.getUint16(at + 32, true);
    const offset = view.getUint32(at + 42, true);
    const name = decoder.decode(new Uint8Array(buffer, at + 46, nameLength));
    at += 46 + nameLength + extraLength + commentLength;
    if (name.endsWith("/")) continue; // a folder
    total += size;
    const problem = flags & 1 ? "it’s encrypted"
      : method !== 0 && method !== 8 ? "it uses an unsupported compression"
      : size > limits.entryBytes ? "it’s too large"
      : total > limits.totalBytes ? "the ZIP holds too much in total"
      : null;
    files.push({ name, size, problem, read: () => readEntry(buffer, view, { offset, method, packed, size, limits }) });
  }
  return files;
}

async function readEntry(buffer, view, { offset, method, packed, size, limits }) {
  if (view.getUint32(offset, true) !== LOCAL) throw new ZipError("This ZIP file is damaged.");
  const start = offset + 30 + view.getUint16(offset + 26, true) + view.getUint16(offset + 28, true);
  if (start + packed > buffer.byteLength) throw new ZipError("This ZIP file is damaged.");
  const data = new Uint8Array(buffer, start, packed);
  if (method === 0) return data.slice();
  // Inflate, but stop as soon as it grows past what the directory promised (or the limit).
  const cap = Math.min(size, limits.entryBytes);
  const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
  const reader = stream.getReader();
  const chunks = [];
  let length = 0;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    length += value.length;
    if (length > cap) {
      await reader.cancel();
      throw new ZipError("A file in this ZIP is larger than it claims.");
    }
    chunks.push(value);
  }
  const out = new Uint8Array(length);
  let pos = 0;
  for (const chunk of chunks) {
    out.set(chunk, pos);
    pos += chunk.length;
  }
  return out;
}
