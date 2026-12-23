// Step 1: candidate details, the email their result goes to, and consent. When the candidate
// is on the drive's list with an email, that address is used and the email fields go away.
import { deviceProblem } from "../detectors/browser-events.js";
import { CandidateApi } from "../lib/api.js";
import { $, setText } from "../lib/dom.js";
import { initMagnetic } from "../ui/magnetic.js";

const REQUIRED = {
  "candidate-name": "Enter your full name.",
  "candidate-id": "Enter your candidate ID.",
  "exam-code": "Enter the exam code from your invitation.",
};
const SERVER_FIELDS = {
  candidate_name: "candidate-name",
  candidate_id: "candidate-id",
  exam_code: "exam-code",
  email: "email",
  email_confirm: "email-confirm",
  consent: "consent",
};
// A first check; the server has the final say.
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s.]{2,}$/;

let listed = null;    // the last lookup's answer
let lookedUp = "";    // the code and ID it was for

function fieldError(id, message) {
  const input = $(`#${id}`);
  setText($(`#${id}-error`), message || "");
  if (message) input.setAttribute("aria-invalid", "true");
  else input.removeAttribute("aria-invalid");
}

function clientInfo() {
  return {
    user_agent: navigator.userAgent.slice(0, 300),
    brands: navigator.userAgentData?.brands?.map((b) => b.brand.slice(0, 40)).slice(0, 6),
    language: navigator.language,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    screen: `${screen.width}x${screen.height}`,
    pixel_ratio: window.devicePixelRatio,
  };
}

const emailFromList = () => Boolean(listed?.email);

function showListed() {
  $("#email-fields").hidden = emailFromList();
  const parts = [];
  if (emailFromList()) parts.push(`Your result will be emailed to ${listed.email}, the address on your exam’s candidate list.`);
  if (listed?.track) parts.push(`Your track: ${listed.track}.`);
  // Caught while they type, before the whole form is filled in.
  if (listed?.roster_only && !listed.on_roster) {
    fieldError("candidate-id", "This candidate ID isn’t on this exam’s list. Check it, or ask whoever runs your exam.");
  }
  $("#listed").hidden = parts.length === 0;
  setText($("#listed"), parts.join(" "));
}

/** Ask whether this ID is on the drive's list, once the code and the ID are both typed. */
async function lookup() {
  const code = $("#exam-code").value.trim().toUpperCase();
  const id = $("#candidate-id").value.trim();
  const key = `${code}\n${id.toUpperCase()}`;
  if (!code || !id || key === lookedUp) return;
  lookedUp = key;
  try {
    listed = await CandidateApi.lookup(code, id);
  } catch {
    listed = null; // an unknown or closed code is reported when they continue
  }
  if (key === lookedUp) showListed();
}

function emailProblems() {
  if (emailFromList()) return [];
  const email = $("#email").value.trim();
  const confirm = $("#email-confirm").value.trim();
  if (!email) return [["email", "Enter your email address. Your result is sent there."]];
  if (!EMAIL.test(email)) return [["email", "Enter your email address, like name@example.com."]];
  if (confirm.toLowerCase() !== email.toLowerCase()) {
    return [["email-confirm", confirm ? "The two email addresses don’t match." : "Type your email address again."]];
  }
  return [];
}

export function initDetails({ onCreated, onRefused }) {
  const form = $("#details-form");
  const submit = $("#details-submit");
  const submitLabel = $("#details-submit-label");
  const letGo = initMagnetic(submit); // until the exam page, which has no pointer effects
  const formError = $("#details-error");
  // Said before they fill anything in, not after the setup check.
  const wrongDevice = deviceProblem();
  setText(formError, wrongDevice);
  submit.disabled = Boolean(wrongDevice);

  for (const id of [...Object.keys(REQUIRED), "email", "email-confirm", "consent"]) {
    $(`#${id}`).addEventListener("input", () => fieldError(id, ""));
  }
  $("#exam-code").addEventListener("blur", (e) => {
    e.target.value = e.target.value.trim().toUpperCase();
    lookup();
  });
  $("#candidate-id").addEventListener("blur", lookup);
  // Pasting into the second field defeats its purpose.
  $("#email-confirm").addEventListener("paste", (e) => e.preventDefault());
  if ($("#exam-code").value && $("#candidate-id").value) lookup();

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (wrongDevice) return;
    setText(formError, "");
    await lookup();
    let firstInvalid = null;
    for (const [id, message] of Object.entries(REQUIRED)) {
      const empty = !$(`#${id}`).value.trim();
      fieldError(id, empty ? message : "");
      if (empty && !firstInvalid) firstInvalid = $(`#${id}`);
    }
    fieldError("email", "");
    fieldError("email-confirm", "");
    for (const [id, message] of emailProblems()) {
      fieldError(id, message);
      if (!firstInvalid) firstInvalid = $(`#${id}`);
    }
    const consent = $("#consent").checked;
    fieldError("consent", consent ? "" : "Tick the box to agree before you continue.");
    if (!consent && !firstInvalid) firstInvalid = $("#consent");
    if (firstInvalid) {
      firstInvalid.focus();
      return;
    }

    submit.disabled = true;
    setText(submitLabel, "Checking your details…");
    try {
      const api = await CandidateApi.create({
        candidateName: $("#candidate-name").value.trim(),
        candidateId: $("#candidate-id").value.trim(),
        examCode: $("#exam-code").value.trim().toUpperCase(),
        email: emailFromList() ? null : $("#email").value.trim(),
        emailConfirm: emailFromList() ? null : $("#email-confirm").value.trim(),
        consent: true,
        clientInfo: clientInfo(),
      });
      letGo();
      onCreated(api);
    } catch (err) {
      if (err.code === "attempt_blocked" || err.code === "attempts_used") {
        onRefused(err);
        return;
      }
      const field = SERVER_FIELDS[err.body?.field] || (err.code === "unknown_exam_code" ? "exam-code" : null);
      if (field && !$(`#${field}`).closest("[hidden]")) {
        fieldError(field, err.message);
        $(`#${field}`).focus();
      } else if (err.status === 429) {
        setText(formError, "Too many attempts from this device. Wait a minute, then try again.");
      } else if (err.status === 0) {
        setText(formError, "Can’t reach the exam server. Check your internet connection, then try again.");
      } else {
        setText(formError, err.message || "Something went wrong on our side. Try again in a moment.");
      }
    } finally {
      submit.disabled = false;
      setText(submitLabel, "Continue to setup check");
    }
  });
}
