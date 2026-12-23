// Where each piece of a question's text goes when it's drawn on a canvas instead of written into
// the page: lines broken at spaces as a browser does, inline code kept in its own font, code
// blocks as typed. Pure: the caller measures the text, so tests/js/text-layout.test.mjs runs it
// under Node.

const segmenter = typeof Intl !== "undefined" && Intl.Segmenter
  ? new Intl.Segmenter(undefined, { granularity: "grapheme" }) : null;

/** The characters as a reader sees them, so an accent or an emoji is never cut in half. */
export const graphemes = (text) =>
  (segmenter ? Array.from(segmenter.segment(text), (s) => s.segment) : Array.from(text));

const TOKENS = /\n|[ \t\f\v]+|[^ \t\f\v\n]+/g;
const TAB = 4;

/** Words, each a list of fragments: "`x`." is one word, half code and half text. */
function toWords(runs) {
  const words = [];
  let glue = false; // the last word goes on: nothing came between it and this fragment
  let space = null; // the run a space belongs to, when one came before this fragment
  runs.forEach((run, index) => {
    for (const token of run.text.match(TOKENS) || []) {
      if (token === "\n") {
        words.push(null);
        glue = false;
        space = null;
      } else if (/^[ \t\f\v]/.test(token)) {
        glue = false;
        space = index;
      } else {
        const fragment = { run: index, type: run.type, text: token };
        if (glue) words.at(-1).fragments.push(fragment);
        else words.push({ space, fragments: [fragment] });
        glue = true;
        space = null;
      }
    }
  });
  return words;
}

/**
 * Break `runs` ({ type: "text" | "code", text }, from parseInline) into lines no wider than
 * `width`. `measure(type, text)` gives a width. Returns { width, parts: [{ type, text, x, width }] }
 * per line; a code part has `pad` of space inside each end of it.
 */
export function layoutRuns(runs, width, measure, { pad = 0 } = {}) {
  const lines = [];
  let line = [];
  let used = 0;

  const size = (f) => measure(f.type, f.text) + (f.type === "code" ? 2 * pad : 0);
  const endLine = () => {
    let x = 0;
    const parts = line.map((f) => {
      const part = { type: f.type, text: f.text, x, width: size(f) };
      x += part.width;
      return part;
    });
    lines.push({ width: x, parts });
    line = [];
    used = 0;
  };
  const put = (fragment) => {
    const last = line.at(-1);
    if (last && last.run === fragment.run) last.text += fragment.text;
    else line.push({ ...fragment });
    used = line.reduce((sum, f) => sum + size(f), 0);
  };

  for (const word of toWords(runs)) {
    if (word === null) {
      endLine();
      continue;
    }
    const wide = word.fragments.reduce((sum, f) => sum + size(f), 0);
    if (line.length) {
      const space = word.space === null ? null
        : { run: word.space, type: runs[word.space].type, text: " " };
      const gap = space ? measure(space.type, " ") : 0;
      if (used + gap + wide > width) endLine();
      else if (space) put(space);
    }
    if (wide <= width) {
      word.fragments.forEach(put);
      continue;
    }
    for (const fragment of word.fragments) { // longer than a whole line: broken where it has to be
      for (const char of graphemes(fragment.text)) {
        const one = { ...fragment, text: char };
        if (line.length && used + size(one) > width) endLine();
        put(one);
      }
    }
  }
  if (line.length || !lines.length) endLine();
  return lines;
}

/** A code block's lines as typed, with tabs opened out to columns of four. */
export function layoutCode(text) {
  return String(text ?? "").split("\n").map((source) => {
    const cells = [];
    for (const char of graphemes(source)) {
      if (char === "\t") cells.push(...Array(TAB - (cells.length % TAB)).fill(" "));
      else cells.push(char);
    }
    return cells;
  });
}
