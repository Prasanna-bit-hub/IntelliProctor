// Question and option text with code in it. A block between two lines of three backticks
// (```) becomes a <pre><code> block, and `text in single backticks` becomes inline <code>.
// Text with line breaks but no ``` (as question bank files have it) is read line by line:
// lines that look like code or table rows become code blocks, with their indentation, and
// sentences stay text. Everything is written with textContent, so markup in a question is
// shown, never run. The parsers are pure (tests/js/richtext.test.mjs runs them under Node).

const FENCE_OPEN = /^\s*```\s*([\w#+.-]{0,20})\s*$/;
const FENCE_CLOSE = /^\s*```\s*$/;
const HAS_FENCE = /^\s*```/m;

// Signs a line is code: punctuation and operators sentences don't use, a line that starts
// with a call, an assignment, an array, a keyword or SQL, a table row "(1, Asha, HR)" or a
// table's columns "emp(id, name):", or a numbered item "(2) [] + {}" that isn't just words.
const CODE_SIGNS = [
  /[;{}]|=>|[=!]==?|\+\+|&&|\|\||<<|>>/,
  /^[\w$.]+\(/,
  /^[A-Za-z_$][\w$.]*(?:\[[^\]]*\])*(?:\s*,\s*[A-Za-z_$][\w$.]*)*\s*[-+*/%]?=\s/,
  /^\[/,
  /^(?:for|while|if|elif|else|def|class|return|let|const|var|function|import|print|lambda|try|except|async|await)\b/,
  /^(?:SELECT|WITH|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|FROM|WHERE|GROUP BY|ORDER BY|HAVING|UNION|VALUES|JOIN|LEFT JOIN|INNER JOIN)\b/,
  /^\(.*\),?$/,
];
const NUMBERED = /^\(\d{1,2}\)\s+(.+)$/;
// Plain words, as in "(1) Paris" or "Given:", which stay text.
const WORDS = /^[A-Za-z][A-Za-z ,.'’:?!-]*$/;
// A sentence: a capital or a digit first, at least three words, and a full stop, question
// mark, colon or exclamation mark at the end.
const SENTENCE = /^[A-Z0-9]\S*(?:\s+\S+){2,}[.?:!]$/;

function codeSigns(line) {
  if (/^[ \t]+\S/.test(line)) return true; // indented: code, or rows under a table's name
  const text = line.trim();
  const numbered = NUMBERED.exec(text);
  if (numbered) return !WORDS.test(numbered[1]) || CODE_SIGNS.some((s) => s.test(numbered[1]));
  return CODE_SIGNS.some((sign) => sign.test(text));
}

/** In text that has code in it, is this line code (or a table row)? A sentence is text even
 *  with "==" in it, unless it has ; { } or =>. A line with no sign either way is text when
 *  it reads as a sentence or is just words, and code otherwise. */
export function looksLikeCode(line) {
  const text = line.trim();
  if (!text) return false;
  if (codeSigns(line)) return /^[ \t]/.test(line) || !SENTENCE.test(text) || /[;{}]|=>/.test(text);
  return !(SENTENCE.test(text) || WORDS.test(text));
}

/** Text with line breaks and no fences: runs of code lines become code blocks (blank lines
 *  inside them kept), the other lines text. */
function parseLines(text) {
  const blocks = [];
  const lines = text.split("\n");
  let i = 0;
  while (i < lines.length) {
    if (!lines[i].trim()) {
      i += 1;
      continue;
    }
    const code = looksLikeCode(lines[i]);
    const run = [];
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) {
        // A blank line stays inside code only when more code follows it.
        let next = i + 1;
        while (next < lines.length && !lines[next].trim()) next += 1;
        if (!code || next >= lines.length || !looksLikeCode(lines[next])) break;
        run.push(...lines.slice(i, next));
        i = next;
        continue;
      }
      if (looksLikeCode(line) !== code) break;
      run.push(line);
      i += 1;
    }
    blocks.push(code ? { type: "code", lang: "", text: run.join("\n").replace(/\s+$/, "") }
                     : { type: "text", text: run.join("\n") });
  }
  return blocks;
}

/** Blocks of { type: "text", text } and { type: "code", text, lang }. */
export function parseRich(value) {
  const source = String(value ?? "").replace(/\r\n?/g, "\n");
  if (source.includes("\n") && !HAS_FENCE.test(source) && source.split("\n").some(codeSigns)) {
    return parseLines(source);
  }
  const blocks = [];
  let buffer = [];
  let code = null; // { lang, lines } while inside a fence
  const flushText = () => {
    const text = buffer.join("\n").replace(/^\n+|\n+$/g, "");
    if (text.trim()) blocks.push({ type: "text", text });
    buffer = [];
  };
  for (const line of source.split("\n")) {
    if (code) {
      if (FENCE_CLOSE.test(line)) {
        blocks.push({ type: "code", lang: code.lang, text: code.lines.join("\n") });
        code = null;
      } else {
        code.lines.push(line);
      }
      continue;
    }
    const open = FENCE_OPEN.exec(line);
    if (open) {
      flushText();
      code = { lang: open[1] || "", lines: [] };
    } else {
      buffer.push(line);
    }
  }
  if (code) blocks.push({ type: "code", lang: code.lang, text: code.lines.join("\n") }); // never closed
  flushText();
  return blocks;
}

/** Runs of { type: "text" | "code", text } for one line or paragraph. */
export function parseInline(value) {
  const text = String(value ?? "");
  const parts = [];
  const pattern = /`([^`\n]+)`/g;
  let last = 0;
  for (let match = pattern.exec(text); match; match = pattern.exec(text)) {
    if (match.index > last) parts.push({ type: "text", text: text.slice(last, match.index) });
    parts.push({ type: "code", text: match[1] });
    last = pattern.lastIndex;
  }
  if (last < text.length) parts.push({ type: "text", text: text.slice(last) });
  return parts;
}

/** Text with inline code, as a fragment. */
export function renderInline(value, doc = document) {
  const fragment = doc.createDocumentFragment();
  for (const part of parseInline(value)) {
    if (part.type === "code") {
      const code = doc.createElement("code");
      code.textContent = part.text;
      fragment.append(code);
    } else {
      fragment.append(doc.createTextNode(part.text));
    }
  }
  return fragment;
}

/** Paragraphs and code blocks, as a fragment. */
export function renderRich(value, doc = document) {
  const fragment = doc.createDocumentFragment();
  for (const block of parseRich(value)) {
    if (block.type === "code") {
      const pre = doc.createElement("pre");
      pre.className = "rich__code";
      pre.tabIndex = 0; // long lines scroll, so it must be reachable from the keyboard
      pre.setAttribute("role", "region");
      pre.setAttribute("aria-label", block.lang ? `Code (${block.lang})` : "Code");
      const code = doc.createElement("code");
      code.textContent = block.text;
      pre.append(code);
      fragment.append(pre);
    } else {
      const p = doc.createElement("p");
      p.className = "rich__text";
      p.append(renderInline(block.text, doc));
      fragment.append(p);
    }
  }
  return fragment;
}

/** The question as plain text for labels: code fences removed, code kept. */
export function plainText(value) {
  return parseRich(value).map((b) => b.text).join(" ").replace(/\s+/g, " ").trim();
}
