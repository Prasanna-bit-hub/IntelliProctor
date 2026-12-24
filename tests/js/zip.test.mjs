// The roster ZIP reader: stored and deflated files, folders skipped, and hostile archives
// refused rather than inflated.
import assert from "node:assert/strict";
import { test } from "node:test";
import { deflateRawSync } from "node:zlib";

import { ZipError, listZip } from "../../intelliproctor/static/js/lib/zip.js";

/** Build a ZIP from [{ name, data, method, claimSize?, flags? }]. */
function makeZip(entries) {
  const locals = [];
  const centrals = [];
  let offset = 0;
  for (const { name, data = new Uint8Array(), method = 0, claimSize, flags = 0 } of entries) {
    const nameBytes = Buffer.from(name);
    const body = method === 8 ? deflateRawSync(data) : Buffer.from(data);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(flags, 6);
    local.writeUInt16LE(method, 8);
    local.writeUInt32LE(body.length, 18);
    local.writeUInt32LE(claimSize ?? data.length, 22);
    local.writeUInt16LE(nameBytes.length, 26);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE(flags, 8);
    central.writeUInt16LE(method, 10);
    central.writeUInt32LE(body.length, 20);
    central.writeUInt32LE(claimSize ?? data.length, 24);
    central.writeUInt16LE(nameBytes.length, 28);
    central.writeUInt32LE(offset, 42);
    locals.push(local, nameBytes, body);
    centrals.push(central, nameBytes);
    offset += 30 + nameBytes.length + body.length;
  }
  const dir = Buffer.concat(centrals);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(dir.length, 12);
  end.writeUInt32LE(offset, 16);
  const all = Buffer.concat([...locals, dir, end]);
  return all.buffer.slice(all.byteOffset, all.byteOffset + all.length);
}

const text = (s) => new TextEncoder().encode(s);

test("lists files and reads stored and deflated ones", async () => {
  const photo = text("pretend jpeg ".repeat(200));
  const zip = makeZip([
    { name: "roster/" },
    { name: "roster/S-1001.jpg", data: photo, method: 8 },
    { name: "S-1002.JPG", data: text("stored"), method: 0 },
  ]);
  const files = listZip(zip);
  assert.deepEqual(files.map((f) => [f.name, f.problem]), [["roster/S-1001.jpg", null], ["S-1002.JPG", null]]);
  assert.deepEqual(await files[0].read(), photo);
  assert.equal(new TextDecoder().decode(await files[1].read()), "stored");
});

test("a file that inflates past its stated size is stopped", async () => {
  const zip = makeZip([{ name: "bomb.jpg", data: new Uint8Array(500_000), method: 8, claimSize: 1000 }]);
  const [file] = listZip(zip);
  await assert.rejects(file.read(), ZipError);
});

test("oversized, encrypted and too many files are refused before reading", () => {
  const limits = { entries: 2, entryBytes: 100, totalBytes: 150 };
  const files = listZip(makeZip([
    { name: "a.jpg", data: new Uint8Array(90) },
    { name: "b.jpg", data: new Uint8Array(101) },
  ]), limits);
  assert.deepEqual(files.map((f) => f.problem), [null, "it’s too large"]);
  const locked = listZip(makeZip([{ name: "c.jpg", data: text("x"), flags: 1 }]));
  assert.equal(locked[0].problem, "it’s encrypted");
  assert.throws(() => listZip(makeZip([{ name: "1" }, { name: "2" }, { name: "3" }]), limits), ZipError);
  assert.throws(() => listZip(new ArrayBuffer(10)), ZipError);
});
