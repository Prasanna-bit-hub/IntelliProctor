import assert from "node:assert/strict";
import { test } from "node:test";
import { parseInline, parseRich, plainText } from "../../intelliproctor/static/js/lib/richtext.js";

test("fenced blocks become code, the rest stays text", () => {
  const text = "What does this print?\n```js\nconsole.log(<b>1</b>);\n  indented();\n```\nPick one.";
  assert.deepEqual(parseRich(text), [
    { type: "text", text: "What does this print?" },
    { type: "code", lang: "js", text: "console.log(<b>1</b>);\n  indented();" },
    { type: "text", text: "Pick one." },
  ]);
});

test("a fence that is never closed still makes code, and Windows line ends are fine", () => {
  assert.deepEqual(parseRich("Look:\r\n```\r\nx = 1\r\ny = 2"), [
    { type: "text", text: "Look:" },
    { type: "code", lang: "", text: "x = 1\ny = 2" },
  ]);
});

test("backticks inside a line are inline code, not a fence", () => {
  assert.deepEqual(parseRich("Use ``` to start a block"), [
    { type: "text", text: "Use ``` to start a block" },
  ]);
  assert.deepEqual(parseInline("Is `a ?? b` the same as `a || b`?"), [
    { type: "text", text: "Is " },
    { type: "code", text: "a ?? b" },
    { type: "text", text: " the same as " },
    { type: "code", text: "a || b" },
    { type: "text", text: "?" },
  ]);
  assert.deepEqual(parseInline("no code here"), [{ type: "text", text: "no code here" }]);
  assert.deepEqual(parseInline("a lone ` stays"), [{ type: "text", text: "a lone ` stays" }]);
});

test("plain text drops the fences for labels", () => {
  assert.equal(plainText("Fix it:\n```py\nprint( 1 )\n```"), "Fix it: print( 1 )");
  assert.deepEqual(parseRich(""), []);
  assert.deepEqual(parseRich(null), []);
});
