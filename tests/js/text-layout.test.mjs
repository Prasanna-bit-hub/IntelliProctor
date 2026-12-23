// Run with:  node --test tests/js
import assert from "node:assert/strict";
import { test } from "node:test";
import { parseInline } from "../../intelliproctor/static/js/lib/richtext.js";
import { graphemes, layoutCode, layoutRuns } from "../../intelliproctor/static/js/lib/text-layout.js";

const measure = (type, text) => graphemes(text).length * (type === "code" ? 12 : 10);
const lay = (text, width, options) => layoutRuns(parseInline(text), width, measure, options);
const read = (lines) => lines.map((line) => line.parts.map((p) => p.text).join(""));

test("lines break at spaces, and no line is wider than the space there is", () => {
  const lines = lay("A train leaves the station at noon", 120);
  assert.deepEqual(read(lines), ["A train", "leaves the", "station at", "noon"]);
  assert.ok(lines.every((line) => line.width <= 120));
});

test("nothing in the text is lost or repeated, whatever the width", () => {
  const text = "What does `print(a[0])` show, given `a = [1, 2]`? Pick one.";
  const flat = text.replace(/[` ]/g, "");
  for (let width = 30; width < 900; width += 37) {
    assert.equal(read(lay(text, width)).join("").replace(/ /g, ""), flat, `at ${width}`);
  }
});

test("typed line breaks are kept, blank lines too, and extra spaces aren't", () => {
  assert.deepEqual(read(lay("One   two\n\n  three ", 500)), ["One two", "", "three"]);
});

test("inline code is its own part, and a full stop after it stays with it", () => {
  const [line] = lay("Run `ls`.", 500, { pad: 4 });
  assert.deepEqual(line.parts.map((p) => [p.type, p.text, p.x, p.width]), [
    ["text", "Run ", 0, 40], ["code", "ls", 40, 32], ["text", ".", 72, 10]]);
  const lines = lay("Run it `ls`.", 100, { pad: 4 });
  assert.deepEqual(read(lines), ["Run it", "ls."]);
});

test("a word longer than the line is broken between characters, never inside one", () => {
  assert.deepEqual(read(lay("abcdefgh", 30)), ["abc", "def", "gh"]);
  assert.deepEqual(read(lay("e\u0301e\u0301e\u0301", 20)), ["e\u0301e\u0301", "e\u0301"]);
});

test("empty text still takes up one line", () => {
  assert.equal(lay("", 100).length, 1);
});

test("code keeps its spaces and line breaks, and tabs become columns", () => {
  assert.deepEqual(layoutCode("if a:\n\treturn  1\nab\tc").map((cells) => cells.join("")),
    ["if a:", "    return  1", "ab  c"]);
});
