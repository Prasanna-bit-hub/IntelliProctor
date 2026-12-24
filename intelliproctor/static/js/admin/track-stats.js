// Drive page, Results by track: candidates, average marks and shortlisted per track, each
// with its own CSV. Shown once anyone has checked in.
import { $, h } from "../lib/dom.js";
import { adminFetch } from "./http.js";

const band = $("#track-results");
const examId = $("#exam-edit").dataset.examId;
const csv = band.querySelector("[data-csv]").dataset.csv;
const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;

function row(t) {
  const shortlisted = t.marked ? `${t.shortlisted} of ${t.marked} (${t.shortlisted_percent}%)` : "–";
  const url = `${csv}?track=${encodeURIComponent(t.id)}&tz=${encodeURIComponent(tz)}`;
  return h("tr", null,
    h("th", { scope: "row" }, t.name, t.enabled ? null : h("span", { class: "sub" }, "Turned off")),
    h("td", { class: "num mono" }, String(t.candidates)),
    h("td", { class: "num mono" }, t.average_percent == null ? "–" : `${t.average_percent}%`),
    h("td", { class: "num mono" }, shortlisted),
    h("td", { class: "num" }, t.candidates ? h("a", { href: url, download: "" }, "CSV") : null));
}

async function load() {
  try {
    const { tracks } = await adminFetch(`/admin/api/exams/${encodeURIComponent(examId)}/track-stats`);
    band.hidden = !tracks.some((t) => t.candidates);
    $("#track-results-rows").replaceChildren(...tracks.filter((t) => t.candidates || t.enabled).map(row));
  } catch (err) {
    if (err.status !== 401) console.warn("track results didn’t load", err);
  }
}

load();
