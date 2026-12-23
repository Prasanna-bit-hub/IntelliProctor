// Admin drive page: which candidate IDs get the questions as normal text, for a screen reader,
// instead of as pictures.
import { $, h, setText } from "../lib/dom.js";
import { atTime } from "./access.js";
import { adminFetch } from "./http.js";

export function initTextVersion({ api, announce }) {
  const url = `${api}/text-version`;
  const input = $("#text-version-id");
  const error = $("#text-version-error");

  function render({ candidates }) {
    setText($("#text-version-count"), candidates.length
      ? `${candidates.length} ${candidates.length === 1 ? "candidate" : "candidates"}` : "Nobody");
    $("#text-version-table").hidden = candidates.length === 0;
    $("#text-version-list").replaceChildren(...candidates.map((c) => h("tr", null,
      h("td", { class: "mono" }, c.candidate_id),
      h("td", null, `By ${c.by}, ${atTime(c.at)}`),
      h("td", { class: "cell-action" }, h("button", {
        class: "button button--quiet button--small", type: "button",
        "aria-label": `Remove the text version for ${c.candidate_id}`,
        onclick: () => set(c.candidate_id, false),
      }, "Remove")))));
  }

  async function set(candidateId, on) {
    setText(error, "");
    input.removeAttribute("aria-invalid");
    try {
      render(await adminFetch(url, { method: "POST", json: { candidate_id: candidateId, on } }));
      if (on) input.value = "";
      announce(on ? `${candidateId} gets the questions as text.` : `${candidateId} sees the questions as pictures again.`);
    } catch (err) {
      if (err.status === 401) return;
      input.setAttribute("aria-invalid", "true");
      setText(error, err.message);
    }
  }

  $("#text-version-form").addEventListener("submit", (event) => {
    event.preventDefault();
    set(input.value.trim(), true);
  });
  adminFetch(url).then(render).catch((err) => {
    if (err.status !== 401) setText(error, `This list didn’t load: ${err.message}`);
  });
}
