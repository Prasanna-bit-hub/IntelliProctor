// Step 1: candidate details and consent.
import { CandidateApi } from "../lib/api.js";
import { $, setText } from "../lib/dom.js";

const REQUIRED = {
  "candidate-name": "Enter your full name.",
  "candidate-id": "Enter your candidate ID.",
  "exam-code": "Enter the exam code from your invitation.",
};
const SERVER_FIELDS = {
  candidate_name: "candidate-name",
  candidate_id: "candidate-id",
  exam_code: "exam-code",
  consent: "consent",
};

function fieldError(id, message) {
  const input = $(`#${id}`);
  setText($(`#${id}-error`), message || "");
  if (message) input.setAttribute("aria-invalid", "true");
  else input.removeAttribute("aria-invalid");
}

function clientInfo() {
  return {
    user_agent: navigator.userAgent.slice(0, 300),
    language: navigator.language,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    screen: `${screen.width}x${screen.height}`,
    pixel_ratio: window.devicePixelRatio,
  };
}

export function initDetails({ onCreated }) {
  const form = $("#details-form");
  const submit = $("#details-submit");
  const formError = $("#details-error");

  for (const id of [...Object.keys(REQUIRED), "consent"]) {
    $(`#${id}`).addEventListener("input", () => fieldError(id, ""));
  }
  $("#exam-code").addEventListener("blur", (e) => { e.target.value = e.target.value.trim().toUpperCase(); });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    setText(formError, "");
    let firstInvalid = null;
    for (const [id, message] of Object.entries(REQUIRED)) {
      const empty = !$(`#${id}`).value.trim();
      fieldError(id, empty ? message : "");
      if (empty && !firstInvalid) firstInvalid = $(`#${id}`);
    }
    const consent = $("#consent").checked;
    fieldError("consent", consent ? "" : "Tick the box to agree before you continue.");
    if (!consent && !firstInvalid) firstInvalid = $("#consent");
    if (firstInvalid) {
      firstInvalid.focus();
      return;
    }

    submit.disabled = true;
    setText(submit, "Checking your details…");
    try {
      const api = await CandidateApi.create({
        candidateName: $("#candidate-name").value.trim(),
        candidateId: $("#candidate-id").value.trim(),
        examCode: $("#exam-code").value.trim().toUpperCase(),
        consent: true,
        clientInfo: clientInfo(),
      });
      onCreated(api);
    } catch (err) {
      const field = SERVER_FIELDS[err.body?.field] || (err.code === "unknown_exam_code" ? "exam-code" : null);
      if (field) {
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
      setText(submit, "Continue to setup check");
    }
  });
}
