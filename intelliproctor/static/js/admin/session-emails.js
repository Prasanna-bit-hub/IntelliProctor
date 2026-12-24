// Session page, Emails band: the receipt and result emails, releasing the result, and
// sending an email again. The server decides what can be released (results.py).
import { $, h, setText } from "../lib/dom.js";
import { formatClock, formatDay } from "../lib/format.js";
import { EMAIL_KIND, EMAIL_STATUS } from "./emails-ui.js";
import { adminFetch } from "./http.js";

const when = (iso) => (iso ? `${formatDay(iso)}, ${formatClock(iso)}` : "–");

export function createEmails(sessionId, { announce = () => {}, onChange = () => {} } = {}) {
  const api = `/admin/api/sessions/${encodeURIComponent(sessionId)}`;
  const band = $("#emails");
  const dialog = $("#release-dialog");
  let data = null;

  function lead(email) {
    if (email.release === "released") {
      const by = email.released_by === "system" ? "the automatic release" : email.released_by;
      return `Result released ${when(email.released_at)}, by ${by}.`;
    }
    if (email.release === "ready") {
      return email.flagged_rejection
        ? "Not released yet. A proctoring flag is part of why this candidate isn’t eligible: check before sending."
        : "Not released yet.";
    }
    return email.release_text;
  }

  function actions(entry, latestResult) {
    const resendable = ["sent", "failed", "skipped"].includes(entry.status)
      && (entry.kind === "receipt" || entry.id === latestResult);
    return h("td", { class: "emails__actions" },
      h("a", { href: entry.preview_url, target: "_blank", rel: "noopener" }, "View"),
      resendable ? h("button", { type: "button", class: "button button--quiet button--small",
                                 onclick: () => resend(entry) }, "Send again") : null);
  }

  function render() {
    const { email, emails } = data;
    band.hidden = !email.address && !emails.length;
    setText($("#emails-lead"), email.address ? lead(email) : email.release_text);
    $("#release-result").hidden = email.release !== "ready";
    const preview = $("#result-preview");
    preview.hidden = email.release !== "ready";
    preview.href = `/admin/sessions/${encodeURIComponent(sessionId)}/result-preview.html`;
    const latestResult = emails.find((e) => e.kind !== "receipt")?.id;
    $("#emails-table").hidden = !emails.length;
    $("#emails-rows").replaceChildren(...emails.map((e) => h("tr", null,
      h("td", null, EMAIL_KIND[e.kind] || e.kind,
        e.shortlisted == null || e.kind === "receipt" ? null
          : h("span", { class: "sub" }, e.shortlisted ? "Shortlisted" : "Not shortlisted")),
      h("td", { class: "emails__to" }, e.to),
      h("td", null, h("span", { class: `email-status email-status--${e.status}` }, EMAIL_STATUS[e.status] || e.status),
        e.error ? h("span", { class: "sub" }, e.error) : null,
        e.status === "queued" && e.attempts ? h("span", { class: "sub" }, `Tried ${e.attempts} times. Next try ${when(e.next_attempt_at)}.`) : null),
      h("td", null, when(e.sent_at || e.created_at),
        h("span", { class: "sub" }, e.created_by === "system" ? "Automatic" : e.created_by)),
      actions(e, latestResult))));
  }

  async function refresh() {
    try {
      data = await adminFetch(`${api}/emails`);
      render();
    } catch (err) {
      if (err.status !== 401) setText($("#emails-error"), err.message);
    }
  }

  async function resend(entry) {
    setText($("#emails-error"), "");
    try {
      data = await adminFetch(`/admin/api/emails/${entry.id}/resend`, { method: "POST" });
      render();
      announce(`${EMAIL_KIND[entry.kind]} email queued to send again.`);
    } catch (err) {
      setText($("#emails-error"), err.message);
    }
  }

  $("#release-result").addEventListener("click", () => {
    setText($("#release-dialog-text"), `Email the result to ${data.email.address}? Once it’s sent it can’t be taken back; a later change of outcome sends a correction.`);
    setText($("#release-error"), "");
    dialog.showModal();
  });
  $("#release-cancel").addEventListener("click", () => dialog.close());
  $("#release-confirm").addEventListener("click", async () => {
    $("#release-confirm").disabled = true;
    try {
      data = await adminFetch(`${api}/release`, { method: "POST" });
      dialog.close();
      render();
      announce("Result released. It’s on its way.");
      onChange();
    } catch (err) {
      setText($("#release-error"), err.message);
    } finally {
      $("#release-confirm").disabled = false;
    }
  });

  return { refresh };
}
