// Release results page: every candidate in the drive, which results can go, and releasing the
// chosen ones after a confirmation. The server checks each one again (results.py).
import { $, h, setText } from "../lib/dom.js";
import { OUTCOME_LABEL } from "../lib/format.js";
import { EMAIL_STATUS, resultEmailLine } from "./emails-ui.js";
import { adminFetch } from "./http.js";

const root = $("#release");
const examId = root.dataset.examId;
const api = `/admin/api/exams/${encodeURIComponent(examId)}/release`;
const picked = new Set();
const seen = new Set(); // ready results already shown once, so a reload doesn't re-tick them
let rows = [];

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function stateCell(r) {
  if (r.result_status) {
    return h("td", null, h("span", { class: `email-status email-status--${r.result_status}` }, resultEmailLine(r)),
      r.result_status === "failed" ? h("span", { class: "sub" }, EMAIL_STATUS.failed) : null);
  }
  if (r.release === "ready") {
    return h("td", null, "Ready",
      r.flagged_rejection ? h("span", { class: "sub release__flag" }, "A proctoring flag is part of this. Check before sending.") : null);
  }
  return h("td", { class: "muted" }, r.release_text);
}

function row(r) {
  const ready = r.release === "ready";
  const box = h("input", { type: "checkbox", "aria-label": `Release ${r.name}’s result`, disabled: ready ? null : "" });
  box.checked = picked.has(r.id);
  box.addEventListener("change", () => {
    if (box.checked) picked.add(r.id);
    else picked.delete(r.id);
    update();
  });
  return h("tr", { "data-id": r.id },
    h("td", { class: "release__pick" }, box),
    h("td", null, h("a", { href: `/admin/sessions/${encodeURIComponent(r.id)}` }, r.name),
      h("span", { class: "sub mono" }, r.candidate_id)),
    h("td", null, r.track || "–"),
    h("td", { class: "num" }, r.percent == null
      ? h("span", { class: "bignum bignum--none display" }, "–")
      : h("span", { class: "bignum display" }, String(r.percent), h("span", { class: "bignum__unit" }, "%"))),
    h("td", null, r.outcome ? h("span", { class: `outcome outcome--${r.outcome}` }, OUTCOME_LABEL[r.outcome]) : h("span", { class: "muted" }, r.outcome_label)),
    h("td", { class: "release__email" }, r.address || h("span", { class: "muted" }, "None")),
    stateCell(r),
    h("td", null, ready ? h("a", { href: `/admin/sessions/${encodeURIComponent(r.id)}/result-preview.html`, target: "_blank", rel: "noopener" }, "Preview") : null));
}

function update() {
  const ready = rows.filter((r) => r.release === "ready");
  const sent = rows.filter((r) => r.release === "released").length;
  const waiting = rows.filter((r) => r.release === "needs_review").length;
  const button = $("#release-selected");
  button.disabled = picked.size === 0;
  setText(button, picked.size ? `Release ${plural(picked.size, "result")}` : "Release results");
  const all = $("#pick-all");
  all.disabled = ready.length === 0;
  all.checked = ready.length > 0 && ready.every((r) => picked.has(r.id));
  all.indeterminate = picked.size > 0 && !all.checked;
  setText($("#summary"), rows.length
    ? `${plural(rows.length, "candidate")}: ${ready.length} ready to release, ${waiting} waiting for a decision, ${sent} released.`
    : "No candidates in this drive yet.");
}

function render() {
  $("#rows").replaceChildren(...rows.map(row));
  update();
}

async function load() {
  const track = $("#track-filter").value;
  try {
    const data = await adminFetch(track ? `${api}?track=${encodeURIComponent(track)}` : api);
    rows = data.rows;
    const select = $("#track-filter");
    if (select.options.length === 1) {
      for (const t of data.tracks) select.append(h("option", { value: String(t.id) }, t.name));
    }
    // Ready results start ticked, except a rejection a proctoring flag is part of.
    const ready = new Set(rows.filter((r) => r.release === "ready").map((r) => r.id));
    for (const id of [...picked]) if (!ready.has(id)) picked.delete(id);
    for (const r of rows) if (r.release === "ready" && !r.flagged_rejection && !seen.has(r.id)) picked.add(r.id);
    for (const readyId of ready) seen.add(readyId);
    setText($("#page-error"), "");
    render();
  } catch (err) {
    if (err.status !== 401) setText($("#page-error"), err.message);
  } finally {
    root.setAttribute("aria-busy", "false");
  }
}

$("#pick-all").addEventListener("change", (e) => {
  for (const r of rows) {
    if (r.release !== "ready") continue;
    if (e.target.checked) picked.add(r.id);
    else picked.delete(r.id);
  }
  render();
});
$("#track-filter").addEventListener("change", load);

const dialog = $("#confirm-dialog");
$("#release-selected").addEventListener("click", () => {
  const chosen = rows.filter((r) => picked.has(r.id));
  const shortlisted = chosen.filter((r) => r.outcome === "eligible").length;
  const flagged = chosen.filter((r) => r.flagged_rejection).length;
  setText($("#confirm-text"), `Email ${plural(chosen.length, "candidate")} their result:`);
  const lines = [
    h("li", null, `${shortlisted} shortlisted for the next round`),
    h("li", null, `${chosen.length - shortlisted} not shortlisted`),
  ];
  if (flagged) lines.push(h("li", { class: "release__flag" }, `${flagged} of them not eligible partly because of a proctoring flag`));
  $("#confirm-counts").replaceChildren(...lines);
  setText($("#confirm-error"), "");
  dialog.showModal();
});
$("#confirm-cancel").addEventListener("click", () => dialog.close());
$("#confirm-send").addEventListener("click", async () => {
  const send = $("#confirm-send");
  send.disabled = true;
  try {
    const result = await adminFetch(api, { method: "POST", json: { session_ids: [...picked] } });
    dialog.close();
    picked.clear();
    const skipped = result.skipped.length ? ` ${plural(result.skipped.length, "wasn’t", "weren’t")} ready and stayed: ${result.skipped.map((s) => s.name).join(", ")}.` : "";
    setText($("#announce"), `${plural(result.released, "result")} released.${skipped}`);
    setText($("#page-error"), skipped.trim());
    await load();
  } catch (err) {
    setText($("#confirm-error"), err.message);
  } finally {
    send.disabled = false;
  }
});

load();
