// Admin drive page: import questions from a .csv or .xlsx. Choosing a file previews it (the
// server checks every row and saves nothing); Import sends the same file again to save it.
import { $, h, setText } from "../lib/dom.js";
import { plainText } from "../lib/richtext.js";
import { adminFetch } from "./http.js";

const SHOWN = 300; // rows listed in the preview; problems always come first
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

let ctx = null;
let file = null;
let preview = null;

const dialog = $("#import-dialog");

function reset() {
  file = null;
  preview = null;
  $("#import-file").value = "";
  $("#import-preview").hidden = true;
  $("#import-save").disabled = true;
  $("#import-skip").checked = true;
  setText($("#import-file-error"), "");
  setText($("#import-error"), "");
}

function rowItem(row) {
  const checks = row.errors.length
    ? h("ul", { class: "preview__problems" }, row.errors.map((e) => h("li", null, e)))
    : row.duplicate
      ? h("span", { class: "preview__dup" }, row.duplicate)
      : h("span", { class: "muted" }, row.new_section ? "Ready, in a new section" : "Ready");
  const text = plainText(row.question);
  return h("tr", { "data-state": row.errors.length ? "error" : row.duplicate ? "duplicate" : "ok" },
    h("td", { class: "mono" }, String(row.row)),
    h("td", null, `${row.track || "—"} › ${row.section || "—"}`),
    h("td", { class: "preview__q" }, text.length > 110 ? `${text.slice(0, 109)}…` : text || "—"),
    h("td", null, checks));
}

function render() {
  const { summary, rows } = preview;
  const ordered = [...rows.filter((r) => r.errors.length), ...rows.filter((r) => !r.errors.length && r.duplicate),
                   ...rows.filter((r) => !r.errors.length && !r.duplicate)];
  $("#import-rows").replaceChildren(...ordered.slice(0, SHOWN).map(rowItem));
  const parts = [`${plural(summary.rows, "row")}: ${summary.ready - summary.duplicates} ready`];
  if (summary.errors) parts.push(`${summary.errors} with problems`);
  if (summary.duplicates) parts.push(plural(summary.duplicates, "duplicate"));
  let text = `${parts.join(", ")}.`;
  if (summary.new_sections.length) text += ` New ${summary.new_sections.length === 1 ? "section" : "sections"}: ${summary.new_sections.join(", ")}.`;
  if (summary.errors) text += " Fix the rows with problems in your file, then choose it again.";
  if (rows.length > SHOWN) text += ` Showing the first ${SHOWN} rows.`;
  setText($("#import-summary"), text);
  $("#import-skip-row").hidden = summary.duplicates === 0;
  $("#import-preview").hidden = false;
  updateButton();
}

function updateButton() {
  const save = $("#import-save");
  if (!preview || preview.summary.errors) {
    save.disabled = true;
    setText(save, "Import");
    return;
  }
  const skip = $("#import-skip").checked ? preview.summary.duplicates : 0;
  const count = preview.summary.ready - skip;
  save.disabled = count === 0;
  setText(save, count ? `Import ${plural(count, "question")}` : "Nothing to import");
}

async function send(confirm) {
  const form = new FormData();
  form.append("file", file);
  if (confirm) {
    form.append("confirm", "1");
    form.append("skip_duplicates", $("#import-skip").checked ? "1" : "0");
  }
  return adminFetch(`${ctx.api}/questions/import`, { method: "POST", form });
}

export function initImport(context) {
  ctx = context;
  $("#import-questions").addEventListener("click", () => {
    reset();
    dialog.showModal();
    $("#import-file").focus();
  });
  $("#import-cancel").addEventListener("click", () => dialog.close());
  $("#import-skip").addEventListener("change", updateButton);
  $("#import-file").addEventListener("change", async () => {
    setText($("#import-file-error"), "");
    setText($("#import-error"), "");
    $("#import-preview").hidden = true;
    preview = null;
    updateButton();
    file = $("#import-file").files[0] || null;
    if (!file) return;
    setText($("#import-summary"), "Checking the file…");
    try {
      preview = await send(false);
      render();
    } catch (err) {
      if (err.status !== 401) setText($("#import-file-error"), err.message);
    }
  });
  $("#import-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!preview || preview.summary.errors) return;
    const save = $("#import-save");
    save.disabled = true;
    try {
      const body = await send(true);
      const { imported, skipped, created_sections: created } = body.imported;
      let message = `${plural(imported, "question")} imported`;
      if (skipped) message += `, ${plural(skipped, "duplicate")} left out`;
      if (created.length) message += `. New ${created.length === 1 ? "section" : "sections"}: ${created.join(", ")}`;
      ctx.apply(body.exam, `${message}.`);
      dialog.close();
    } catch (err) {
      if (err.status !== 401) setText($("#import-error"), err.message);
      updateButton();
    }
  });
}
