// Admin drive page: import questions from a .csv or .xlsx, in the template's columns or a
// question bank file's. Choosing a file previews it (the server checks every row and saves
// nothing); Import sends the same file again to save it. Rows with an ID update the question
// with that ID; the section's questions whose ID the file no longer has are marked inactive.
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

const ACTION = {
  new: "Ready",
  update: "Ready: updates the question with this ID",
  unchanged: "Already in the bank, unchanged",
  reactivate: "Ready: brings back the inactive question with this ID",
};

function rowItem(row) {
  const ready = row.new_section && row.action === "new" ? "Ready, in a new section" : ACTION[row.action];
  const checks = row.errors.length
    ? h("ul", { class: "preview__problems" }, row.errors.map((e) => h("li", null, e)))
    : row.duplicate
      ? h("span", { class: "preview__dup" }, row.duplicate)
      : h("span", { class: "muted" }, ready);
  const text = plainText(row.question);
  return h("tr", { "data-state": row.errors.length ? "error" : row.duplicate ? "duplicate" : "ok" },
    h("td", { class: "mono" }, String(row.row)),
    h("td", { class: "mono preview__id" }, row.external_id || "—"),
    h("td", null, `${row.track || "—"} › ${row.section || "—"}`),
    h("td", { class: "preview__q" }, text.length > 110 ? `${text.slice(0, 109)}…` : text || "—"),
    h("td", null, checks));
}

function render() {
  const { summary, rows } = preview;
  // Problems first, then duplicates, then the rows that change something, then the rest.
  const rank = (r) => (r.errors.length ? 0 : r.duplicate ? 1 : r.action === "unchanged" ? 3 : 2);
  const ordered = rows.map((r, i) => [rank(r), i, r]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map((x) => x[2]);
  $("#import-rows").replaceChildren(...ordered.slice(0, SHOWN).map(rowItem));
  const bank = summary.format === "bank" ? "A question bank file. " : "";
  const parts = [`${plural(summary.rows, "row")}: ${summary.ready - summary.duplicates} ready`];
  if (summary.errors) parts.push(`${summary.errors} with problems`);
  if (summary.duplicates) parts.push(plural(summary.duplicates, "duplicate"));
  let text = `${bank}${parts.join(", ")}.`;
  const byId = [];
  if (summary.new) byId.push(`${summary.new} new`);
  if (summary.updated) byId.push(`${summary.updated} to update`);
  if (summary.reactivated) byId.push(`${summary.reactivated} to bring back`);
  if (summary.unchanged) byId.push(`${summary.unchanged} unchanged`);
  if (byId.length && (summary.updated || summary.reactivated || summary.unchanged)) text += ` Of those, ${byId.join(", ")}.`;
  if (summary.deactivate) text += ` ${plural(summary.deactivate, "question")} no longer in the file will be marked inactive.`;
  if (summary.placeholders) text += ` ${plural(summary.placeholders, "placeholder")} will be replaced.`;
  if (summary.new_sections.length) text += ` New ${summary.new_sections.length === 1 ? "section" : "sections"}: ${summary.new_sections.join(", ")}.`;
  if (summary.errors) text += " Fix the rows with problems in your file, then choose it again.";
  if (rows.length > SHOWN) text += ` Showing the first ${SHOWN} rows.`;
  setText($("#import-summary"), text);
  // The same figures as big numerals; only those that aren't zero, rows always.
  const counts = [
    ["Rows", summary.rows], ["Ready", summary.ready - summary.duplicates], ["Problems", summary.errors],
    ["Duplicates", summary.duplicates], ["New", summary.new], ["To update", summary.updated],
    ["To bring back", summary.reactivated], ["Unchanged", summary.unchanged], ["Inactive", summary.deactivate],
  ].filter(([label, n], i) => i === 0 || n);
  $("#import-counts").replaceChildren(...counts.map(([label, n]) => h("div", { class: label === "Problems" ? "is-problem" : null },
    h("dt", { class: "label" }, label), h("dd", { class: "bignum display" }, String(n)))));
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
  const { summary } = preview;
  const skip = $("#import-skip").checked ? summary.duplicates : 0;
  const count = summary.ready - skip - (summary.unchanged ?? 0);
  const retire = summary.deactivate ?? 0;
  save.disabled = count === 0 && retire === 0;
  setText(save, count ? `Import ${plural(count, "question")}`
    : retire ? `Mark ${plural(retire, "question")} inactive` : "Nothing to change");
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
      const { created: added, updated, reactivated, deactivated, skipped, created_sections: created } = body.imported;
      let message = `${plural(added, "question")} added`;
      if (updated) message += `, ${updated} updated`;
      if (reactivated) message += `, ${reactivated} brought back`;
      if (deactivated) message += `, ${deactivated} marked inactive`;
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
