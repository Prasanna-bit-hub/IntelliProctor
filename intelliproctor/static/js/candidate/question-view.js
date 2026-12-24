// The question on screen: its text, its image and its options, drawn as pictures over a faint
// watermark that names the candidate and the session. Where an admin gave this candidate the text
// version, the same places hold ordinary text for a screen reader instead. There's only ever one
// question here, and clear() takes it away.
import { $, h } from "../lib/dom.js";
import { renderInline, renderRich } from "../lib/richtext.js";
import { drawImage, drawWatermark, drawnOption, drawnQuestion, onReflow, redraw } from "./question-canvas.js";

export const LETTERS = "ABCDEF";

const isChosen = (q, chosen, id) => (q.multi ? Array.isArray(chosen) && chosen.includes(id) : chosen === id);

/** `loadImage(questionId)` answers with a Blob. */
export function createQuestionView({ loadImage, signal }) {
  const text = $("#question-text");
  const options = $("#question-options");
  const image = $("#question-image");
  const watermark = $("#question-watermark");
  let marks = [];   // the watermark's lines
  let shown = null; // the id of the question here, so a late image isn't put under another one

  const draw = () => {
    redraw(text);
    redraw(options);
  };
  onReflow(options, draw, signal);
  onReflow(watermark.parentElement, () => drawWatermark(watermark, marks), signal, { height: true });

  async function showImage(content, n) {
    image.hidden = true;
    if (!content.image) return;
    try {
      const blob = await loadImage(content.id);
      if (shown !== content.id) return;
      await drawImage(image, blob);
      if (shown !== content.id) return;
      image.setAttribute("aria-label", `Image for question ${n}`);
      image.hidden = false;
    } catch (err) {
      console.warn("question image didn’t load", err);
    }
  }

  function option(q, content, i, { asText, chosen, onChoose }) {
    const { id, text: words } = content.options[i];
    const input = h("input", {
      type: q.multi ? "checkbox" : "radio", name: "answer", value: String(id),
      "aria-label": asText ? null : `Option ${LETTERS[i]}`, onchange: () => onChoose(id),
    });
    input.checked = isChosen(q, chosen, id);
    return h("label", { class: `option${q.multi ? " option--multi" : ""}` }, input,
      h("span", { class: "bubble", "aria-hidden": "true" }, LETTERS[i]),
      h("span", { class: "option__text" }, asText ? renderInline(words) : drawnOption(words)));
  }

  return {
    /** What the watermark says: the candidate's ID and the session's. */
    mark(lines) {
      marks = lines;
      drawWatermark(watermark, marks);
    },
    /** `q` is the question's place in the paper, `content` what the server sent when it opened. */
    show(q, n, content, how) {
      const same = shown === content.id;
      shown = content.id;
      if (how.asText) {
        text.removeAttribute("role");
        text.removeAttribute("aria-label");
        text.replaceChildren(renderRich(content.text));
      } else {
        text.setAttribute("role", "group");
        text.setAttribute("aria-label", `Question ${n}, shown as a picture. If you use a screen reader, ask the exam’s admin for the text version.`);
        text.replaceChildren(...drawnQuestion(content.text));
      }
      options.setAttribute("role", q.multi ? "group" : "radiogroup");
      options.replaceChildren(...content.options.map((_, i) => option(q, content, i, how)));
      draw();
      if (!same) showImage(content, n);
    },
    /** The choice changed: a chosen option is drawn bolder. */
    choose(q, chosen) {
      for (const input of options.querySelectorAll("input")) input.checked = isChosen(q, chosen, Number(input.value));
      redraw(options);
    },
    clear() {
      shown = null;
      text.replaceChildren();
      text.removeAttribute("aria-label");
      options.replaceChildren();
      image.hidden = true;
      image.width = 0;
      image.height = 0;
    },
  };
}
