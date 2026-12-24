// Step 1b: choosing a track, from a ruled list. Shown only in drives where candidates pick one, and
// only before the exam starts; the server keeps it fixed from then on.
import { $, h, setText } from "../lib/dom.js";
import { formatLimit } from "../lib/format.js";

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function card(track, current) {
  const input = h("input", { type: "radio", name: "track", value: String(track.id), class: "track-card__input" });
  input.checked = track.id === current;
  const sections = track.sections.map((s) => h("li", null,
    h("span", null, s.name),
    h("span", { class: "muted" }, [plural(s.questions, "question"), s.time_limit_min ? `${s.time_limit_min} min` : null,
      s.question_limit_s ? `${formatLimit(s.question_limit_s)} each` : null].filter(Boolean).join(", "))));
  return h("label", { class: "track-card" }, input,
    h("span", { class: "track-card__body" },
      h("span", { class: "track-card__name" }, track.name),
      track.sections.length > 1 ? h("ul", { class: "track-card__sections" }, sections) : null),
    h("span", { class: "track-card__count" },
      h("span", { class: "track-card__num" }, String(track.questions)),
      h("span", { class: "track-card__unit" }, track.questions === 1 ? "question" : "questions")));
}

/** Shows the cards and resolves with the chosen track ({ id, name }) once it's saved. */
export async function chooseTrack({ api }) {
  const form = $("#track-form");
  const submit = $("#track-submit");
  const error = $("#track-error");
  let data;
  for (let attempt = 1; ; attempt += 1) {
    try {
      data = await api.tracks();
      break;
    } catch (err) {
      setText(error, err.status === 0 ? "Can’t reach the exam server. Retrying…" : err.message);
      if (!err.retryable) throw err;
      await new Promise((r) => setTimeout(r, Math.min(10000, 1000 * attempt)));
    }
  }
  setText(error, "");
  $("#track-cards").replaceChildren(...data.tracks.map((t) => card(t, data.current)));
  submit.disabled = !form.querySelector("input[name=track]:checked");
  form.addEventListener("change", () => { submit.disabled = false; });

  return new Promise((resolve) => {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const picked = form.querySelector("input[name=track]:checked");
      if (!picked) {
        setText(error, "Choose a track to continue.");
        return;
      }
      submit.disabled = true;
      setText(error, "");
      try {
        const { track, question_count: count } = await api.chooseTrack(Number(picked.value));
        api.exam = { ...api.exam, question_count: count };
        api.save({ track, chooseTrack: false });
        resolve(track);
      } catch (err) {
        setText(error, err.status === 0
          ? "Can’t reach the exam server. Check your internet connection, then try again."
          : err.message);
        submit.disabled = false;
      }
    });
  });
}
