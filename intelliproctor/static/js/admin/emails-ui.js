// Words for emails to candidates, shared by the sessions list, the session page and the
// release page, so they all describe an email the same way.
export const EMAIL_KIND = { receipt: "Receipt", result: "Result", correction: "Correction" };
export const EMAIL_STATUS = {
  queued: "Waiting to send", sending: "Sending", sent: "Sent", failed: "Failed",
  skipped: "Not sent: test address", dropped: "Held back",
};
export const RELEASE_LABEL = {
  ready: "Not released", released: "Released", live: "", no_email: "No email address",
  not_marked: "Not marked", needs_review: "Waiting for a decision",
};

/** One short line about a session's result email, for a table cell. */
export function resultEmailLine(email) {
  if (!email) return "";
  if (email.result_status) {
    const kind = EMAIL_KIND[email.result_kind] || "Result";
    const status = { sent: "emailed", queued: "waiting to send", sending: "sending", failed: "email failed",
                     skipped: "not sent", dropped: "held back" }[email.result_status] || email.result_status;
    return `${kind} ${status}`;
  }
  return RELEASE_LABEL[email.release] || "";
}
