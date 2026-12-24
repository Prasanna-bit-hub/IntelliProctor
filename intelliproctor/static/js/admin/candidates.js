// Admin drive page: the candidate list (candidate_id, name, email, track). Choosing a file
// previews it; Save list sends it again to add and update the listed candidates.
import { $, h, setText } from "../lib/dom.js";
import { adminFetch } from "./http.js";

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

let ctx = null;
let file = null;
let preview = null;
let people = [];

function renderList() {
  $("#candidates-table").hidden = people.length === 0;
  $("#candidates-clear").hidden = people.length === 0;
  setText($("#candidates-count"), people.length ? plural(people.length, "candidate") : "Nobody listed");
  $("#candidates-list").replaceChildren(...people.map((c) => h("tr", null,
    h("td", { class: "mono" }, c.candidate_id),
    h("td", null, c.name || "—"),
    h("td", null, c.email || h("span", { class: "muted" }, "They type it at check-in")),
    h("td", null, c.track || "—"),
    h("td", { class: "cell-action" }, h("button", {
      class: "button button--quiet button--small", type: "button", "aria-label": `Remove ${c.candidate_id}`,
      onclick: () => remove(c),
    }, "Remove")))));
}

function renderPreview() {
  const { summary, rows } = preview;
  const ordered = [...rows.filter((r) => r.errors.length), ...rows.filter((r) => !r.errors.length)];
  $("#candidates-rows").replaceChildren(...ordered.slice(0, 300).map((r) => h("tr",
    { "data-state": r.errors.length ? "error" : "ok" },
    h("td", { class: "mono" }, String(r.row)),
    h("td", { class: "mono" }, r.candidate_id || "—"),
    h("td", null, r.name || "—"),
    h("td", null, r.email || "—"),
    h("td", null, r.track || "—"),
    h("td", null, r.errors.length
      ? h("ul", { class: "preview__problems" }, r.errors.map((e) => h("li", null, e)))
      : h("span", { class: "muted" }, r.notes.join(" ") || "Ready")))));
  let text = `${plural(summary.rows, "row")}: ${summary.ready} ready`;
  if (summary.updates) text += `, ${summary.updates} already listed`;
  if (summary.errors) text += `, ${summary.errors} with problems. Fix them in your file, then choose it again`;
  setText($("#candidates-summary"), `${text}.`);
  $("#candidates-save").disabled = summary.errors > 0;
  $("#candidates-preview").hidden = false;
}

function closePreview() {
  file = null;
  preview = null;
  $("#candidates-file").value = "";
  $("#candidates-preview").hidden = true;
}

async function send(confirm) {
  const form = new FormData();
  form.append("file", file);
  if (confirm) form.append("confirm", "1");
  return adminFetch(`${ctx.api}/candidates`, { method: "POST", form });
}

function remove(c) {
  ctx.ask({
    title: `Remove ${c.candidate_id}?`,
    text: "They come off the candidate list. A session they’ve already started isn’t affected.",
    yes: "Remove",
    no: "Keep them",
    run: async () => {
      const body = await adminFetch(`${ctx.api}/candidates/${c.id}`, { method: "DELETE" });
      people = body.candidates;
      renderList();
      ctx.apply(body.exam, `${c.candidate_id} removed from the list.`);
    },
  });
}

export function initCandidates(context) {
  ctx = context;
  $("#candidates-file").addEventListener("change", async () => {
    setText($("#candidates-file-error"), "");
    $("#candidates-preview").hidden = true;
    file = $("#candidates-file").files[0] || null;
    if (!file) return;
    try {
      preview = await send(false);
      renderPreview();
    } catch (err) {
      if (err.status !== 401) setText($("#candidates-file-error"), err.message);
    }
  });
  $("#candidates-cancel").addEventListener("click", closePreview);
  $("#candidates-save").addEventListener("click", async () => {
    $("#candidates-save").disabled = true;
    try {
      const body = await send(true);
      people = body.candidates;
      closePreview();
      renderList();
      const { added, updated } = body.saved;
      ctx.apply(body.exam, `${plural(added, "candidate")} added, ${updated} updated.`);
    } catch (err) {
      if (err.status !== 401) setText($("#candidates-file-error"), err.message);
      $("#candidates-save").disabled = false;
    }
  });
  $("#candidates-clear").addEventListener("click", () => ctx.ask({
    title: "Remove everyone from the list?",
    text: `All ${plural(people.length, "candidate")} come off the candidate list. Sessions already started aren’t affected.`,
    yes: "Remove everyone",
    no: "Keep the list",
    run: async () => {
      const body = await adminFetch(`${ctx.api}/candidates`, { method: "DELETE" });
      people = [];
      renderList();
      ctx.apply(body.exam, "The candidate list is empty.");
    },
  }));
  adminFetch(`${ctx.api}/candidates`).then((body) => {
    people = body.candidates;
    renderList();
  }).catch((err) => {
    if (err.status !== 401) setText($("#candidates-file-error"), `The candidate list didn’t load: ${err.message}`);
  });
}
