// Admin drives list: every drive with its check-in state, and a dialog to create one.
import { $, h, setText } from "../lib/dom.js";
import { handoff } from "../ui/skeleton.js";
import { adminFetch } from "./http.js";

const tbody = $("#rows");
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function checkInCell(exam) {
  if (exam.active) {
    return h("td", {}, h("span", { class: "status status--live" },
      h("span", { class: "status__dot", "aria-hidden": "true" }), "Open"));
  }
  return h("td", {},
    h("span", { class: "status status--ended" }, "Closed"),
    exam.problems.length > 0 && h("span", { class: "sub" },
      exam.placeholders ? `${plural(exam.placeholders, "placeholder")} left` : "Not ready to open"));
}

async function copy(text, button) {
  try {
    await navigator.clipboard.writeText(text);
    setText(button, "Copied");
    setTimeout(() => setText(button, "Copy link"), 1800);
  } catch {
    setText($("#announce"), `Copy this link: ${text}`);
  }
}

function row(exam) {
  const copyButton = h("button", { class: "button button--quiet button--small row-action", type: "button",
                                   title: exam.link }, "Copy link");
  copyButton.addEventListener("click", () => copy(exam.link, copyButton));
  return h("tr", {},
    h("td", { class: "cell-candidate" },
      h("a", { href: `/admin/exams/${exam.id}` }, exam.name),
      h("span", { class: "sub mono" }, exam.code)),
    checkInCell(exam),
    h("td", { class: "num mono" }, String(exam.track_count)),
    h("td", { class: "num" }, h("span", { class: "bignum display" }, String(exam.question_count))),
    h("td", { class: "num mono" }, `${exam.duration_min} min`),
    h("td", { class: "num" }, h("span", { class: `bignum display${exam.session_count ? "" : " bignum--none"}` },
                                String(exam.session_count))),
    h("td", { class: "cell-action" }, exam.active ? copyButton : null));
}

async function load() {
  $("#state-error").hidden = true;
  try {
    const { exams } = await adminFetch("/admin/api/exams");
    tbody.replaceChildren(...exams.map(row));
    $("#state-empty").hidden = exams.length > 0;
    $("#exams-table").hidden = exams.length === 0;
    $("#table-shell").classList.remove("is-loading");
    handoff($("#skeleton")); // only the first time: after that the layer is gone
    const open = exams.filter((e) => e.active).length;
    setText($("#summary"), exams.length
      ? `${plural(exams.length, "drive")}, ${open} open for check-in`
      : "No drives yet");
  } catch (err) {
    if (err.status === 401) return;
    tbody.replaceChildren();
    $("#skeleton").hidden = true;
    $("#table-shell").classList.remove("is-loading");
    setText($("#error-detail"), err.message);
    $("#state-error").hidden = false;
    setText($("#summary"), "Drives didn’t load");
  }
}

// ---------------------------------------------------------------- new drive

const dialog = $("#new-dialog");
const form = $("#new-form");
const FIELDS = ["name", "code", "duration_min"];

function clearErrors() {
  setText($("#new-error"), "");
  for (const field of FIELDS) {
    setText($(`#new-${field}-error`), "");
    form.elements[field].removeAttribute("aria-invalid");
  }
}

$("#new-exam").addEventListener("click", () => {
  form.reset();
  clearErrors();
  dialog.showModal();
});
$("#new-cancel").addEventListener("click", () => dialog.close());
$("#new-code").addEventListener("blur", (e) => { e.target.value = e.target.value.trim().toUpperCase(); });

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearErrors();
  const submit = form.querySelector("[type=submit]");
  submit.disabled = true;
  try {
    const { exam } = await adminFetch("/admin/api/exams", {
      method: "POST",
      json: {
        name: form.elements.name.value,
        code: form.elements.code.value.trim().toUpperCase(),
        duration_min: Number(form.elements.duration_min.value),
      },
    });
    window.location.assign(`/admin/exams/${exam.id}`);
  } catch (err) {
    const field = FIELDS.includes(err.body?.field) ? err.body.field : null;
    if (field) {
      setText($(`#new-${field}-error`), err.message);
      form.elements[field].setAttribute("aria-invalid", "true");
      form.elements[field].focus();
    } else if (err.status !== 401) {
      setText($("#new-error"), err.message);
    }
  } finally {
    submit.disabled = false;
  }
});

$("#retry").addEventListener("click", load);
load();
