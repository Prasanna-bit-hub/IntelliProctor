import assert from "node:assert/strict";
import { test } from "node:test";
import { looksLikeCode, parseInline, parseRich, plainText } from "../../intelliproctor/static/js/lib/richtext.js";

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

// Question bank files put code on its own lines with no ``` around it.
test("an SQL question: the table and the query are code, the question is text", () => {
  const text = "emp(id, name, dept, salary, manager_id):\n  (1, Sneha, IT, 85000, NULL)\n"
    + "  (2, Vikram, Sales, 80000, 1)\n\nWhat does this query return?\nSELECT COUNT(salary) FROM emp;";
  assert.deepEqual(parseRich(text), [
    { type: "code", lang: "", text: "emp(id, name, dept, salary, manager_id):\n  (1, Sneha, IT, 85000, NULL)\n  (2, Vikram, Sales, 80000, 1)" },
    { type: "text", text: "What does this query return?" },
    { type: "code", lang: "", text: "SELECT COUNT(salary) FROM emp;" },
  ]);
});

test("Python keeps its indentation and blank lines inside the code", () => {
  const text = "What is the output of this Python code?\ndef f(v, acc=[]):\n    acc.append(v)\n\n    return acc\nprint(f(2), f(3))";
  assert.deepEqual(parseRich(text), [
    { type: "text", text: "What is the output of this Python code?" },
    { type: "code", lang: "", text: "def f(v, acc=[]):\n    acc.append(v)\n\n    return acc\nprint(f(2), f(3))" },
  ]);
});

test("event loops and numbered JavaScript expressions are code; markup stays as typed", () => {
  const loop = "What does this JavaScript print (in order)?\nconsole.log('A');\nsetTimeout(() => console.log('<b>B</b>'), 0);";
  assert.deepEqual(parseRich(loop).map((b) => b.type), ["text", "code"]);
  assert.equal(parseRich(loop)[1].text, "console.log('A');\nsetTimeout(() => console.log('<b>B</b>'), 0);");
  const numbered = "What do these JavaScript expressions evaluate to?\n(1) typeof NaN\n(2) '' ?? 'y'";
  assert.deepEqual(parseRich(numbered), [
    { type: "text", text: "What do these JavaScript expressions evaluate to?" },
    { type: "code", lang: "", text: "(1) typeof NaN\n(2) '' ?? 'y'" },
  ]);
});

test("line breaks in ordinary writing don't make code", () => {
  for (const text of [
    "Which of these is true?\nI. All cats are animals\nII. Some animals are cats",
    "Read the passage.\nThen answer the question below.",
    "If x = 5 and y = 3,\nwhat is x + y?",
    "(1) Paris\n(2) London",
  ]) {
    assert.deepEqual(parseRich(text), [{ type: "text", text }], text);
  }
  assert.deepEqual(parseRich("Given:\ndef f(n):\n    return n * 2\nWhat is f(3)?").map((b) => b.type),
                   ["text", "code", "text"]);
  // A fence still decides on its own: the lines around it are text, whatever they look like.
  assert.deepEqual(parseRich("x = 1\n```\ny = 2\n```").map((b) => b.type), ["text", "code"]);
});

test("looksLikeCode reads one line", () => {
  for (const line of ["  (3, Arjun, Sales, 85000, 2)", "SELECT * FROM t", "a = list(range(8))",
                      "x, y = 1, 2", "[1, 2].map((n) => n * 2)", "for i in range(n):", "print(a[3:5])"]) {
    assert.equal(looksLikeCode(line), true, line);
  }
  for (const line of ["What does this query return?", "Given:", "What is printed when x == 3?", ""]) {
    assert.equal(looksLikeCode(line), false, line);
  }
});
