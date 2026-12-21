// Question and option text with code in it. A block between two lines of three backticks
// (```) becomes a <pre><code> block, and `text in single backticks` becomes inline <code>.
// Everything is written with textContent, so markup in a question is shown, never run.
// parseRich and parseInline are pure (tests/js/richtext.test.mjs runs them under Node).

const FENCE_OPEN = /^\s*```\s*([\w#+.-]{0,20})\s*$/;
const FENCE_CLOSE = /^\s*```\s*$/;

/** Blocks of { type: "text", text } and { type: "code", text, lang }. */
export function parseRich(value) {
  const blocks = [];
  let buffer = [];
  let code = null; // { lang, lines } while inside a fence
  const flushText = () => {
    const text = buffer.join("\n").replace(/^\n+|\n+$/g, "");
    if (text.trim()) blocks.push({ type: "text", text });
    buffer = [];
  };
  for (const line of String(value ?? "").replace(/\r\n?/g, "\n").split("\n")) {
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
