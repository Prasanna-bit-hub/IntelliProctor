// Candidate API client. The session token lives in sessionStorage so a page refresh doesn't
// lose the exam, and is never put in a URL.
import { clock } from "./net.js";

const STORE_KEY = "intelliproctor.session";
// The same token, kept after the tab is closed, with the ID it belongs to. Only one use: when
// that ID checks in again on this browser while its exam is still going, the server lets it
// back in. Forgotten once the exam is over.
const RETURN_KEY = "intelliproctor.return";

const sameCandidate = (a, b) => a?.candidateId === b.candidateId && a?.examCode === b.examCode;

function heldToken(who) {
  try {
    const held = JSON.parse(localStorage.getItem(RETURN_KEY) || "null");
    return sameCandidate(held, who) ? held.token : null;
  } catch {
    return null; // storage is off: they just can't return after closing the tab
  }
}

export class ApiError extends Error {
  constructor(status, body) {
    super(body?.message || `Request failed (${status})`);
    this.status = status;
    this.code = body?.error || "error";
    this.body = body;
  }

  get retryable() {
    return this.status === 0 || this.status === 429 || this.status >= 500;
  }
}

async function request(method, url, { token, json, body, headers = {}, keepalive = false } = {}) {
  const init = { method, headers: { ...headers }, keepalive, credentials: "same-origin" };
  if (token) init.headers.Authorization = `Bearer ${token}`;
  if (json !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(json);
  } else if (body !== undefined) {
    init.body = body;
  }
  let resp;
  try {
    resp = await fetch(url, init);
  } catch (err) {
    throw new ApiError(0, { error: "network", message: "You appear to be offline." });
  }
  const data = resp.headers.get("Content-Type")?.includes("json") ? await resp.json() : null;
  if (!resp.ok) throw new ApiError(resp.status, data);
  return data;
}

export async function fetchRules() {
  return request("GET", "/api/rules");
}

export class CandidateApi {
  constructor({ sessionId, token, exam }) {
    Object.assign(this, { sessionId, token, exam });
  }

  static async create({ candidateName, candidateId, examCode, email, emailConfirm, consent, clientInfo }) {
    const who = { candidateId: candidateId.trim().toUpperCase(), examCode };
    const data = await request("POST", "/api/sessions", {
      token: heldToken(who),
      json: { candidate_name: candidateName, candidate_id: candidateId, exam_code: examCode,
              email, email_confirm: emailConfirm, consent, client_info: clientInfo },
    });
    const api = new CandidateApi({ sessionId: data.session_id, token: data.token, exam: data.exam });
    // email is masked by the server (p•••••@gmail.com): the end screen shows it.
    api.save({ candidateName, email: data.email, track: data.track, chooseTrack: data.choose_track,
               idCheck: Boolean(data.id_check) });
    api.resumed = Boolean(data.resumed); // their own session, still going
    try {
      localStorage.setItem(RETURN_KEY, JSON.stringify({ ...who, token: data.token }));
    } catch { /* storage is off */ }
    return api;
  }

  /** Is this candidate on the drive's list? { listed, email (masked), track, assigned } */
  static lookup(examCode, candidateId) {
    return request("POST", "/api/checkin/lookup", { json: { exam_code: examCode, candidate_id: candidateId } });
  }

  static restore() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(STORE_KEY) || "null");
      return saved?.sessionId && saved?.token ? new CandidateApi(saved) : null;
    } catch {
      return null;
    }
  }

  save(extra = {}) {
    const current = JSON.parse(sessionStorage.getItem(STORE_KEY) || "{}");
    sessionStorage.setItem(STORE_KEY, JSON.stringify({
      ...current, ...extra, sessionId: this.sessionId, token: this.token, exam: this.exam,
    }));
  }

  /** Everything stored for this session (e.g. candidateName), for re-rendering after refresh. */
  get saved() {
    try {
      return JSON.parse(sessionStorage.getItem(STORE_KEY) || "{}");
    } catch {
      return {};
    }
  }

  /** The exam is over, or the server no longer knows it: nothing to come back to. */
  static clear() {
    sessionStorage.removeItem(STORE_KEY);
    try {
      localStorage.removeItem(RETURN_KEY);
    } catch { /* storage is off */ }
  }

  #url(path) {
    return `/api/sessions/${encodeURIComponent(this.sessionId)}${path}`;
  }

  /** `pageId` names this load of the page: starting a running exam from another one locks it.
   *  `view`: the page's size as it passed the check, which a brief exit has to come back to. */
  start(calibration, checks, pageId, view) {
    return request("POST", this.#url("/start"), {
      token: this.token, json: { calibration, checks, page_id: pageId, view },
    });
  }

  /** Lock the exam: the candidate left it. `report` = { id, reason, startedAt, before, after }.
   *  Sent so that it still arrives when the page is closing. */
  lock({ id, reason, startedAt, before, after, meta }) {
    return request("POST", this.#url("/lock"), {
      token: this.token,
      keepalive: true,
      json: { id, reason, started_at: Math.round(startedAt), client_now: Math.round(clock()),
              viewport_before: before, viewport_after: after, meta },
    });
  }

  /** The page is back in fullscreen: { view, overlay }. The server says whether that was a brief
   *  exit, by its own clock, and answers like lockState(). */
  lockReturn({ view, overlay }) {
    return request("POST", this.#url("/lock/return"), { token: this.token, json: { view, overlay } });
  }

  /** { status, locked, resuming, reason }, and `brief` while it can still be forgiven: the locked
   *  screen waits on this. */
  lockState() {
    return request("GET", this.#url("/lock"), { token: this.token });
  }

  /** { status, warning, acknowledged, started, locked, resuming, identity, lock_mode,
   *  brief_exits_left } while live;
   *  { status } once ended. */
  heartbeat() {
    return request("POST", this.#url("/heartbeat"), { token: this.token });
  }

  /** Tell the server the candidate read the final warning. */
  acknowledgeWarning() {
    return request("POST", this.#url("/warning/ack"), { token: this.token });
  }

  /** The stopped screen: can they ask to continue, and what happened to their request? */
  emergency() {
    return request("GET", this.#url("/emergency"), { token: this.token });
  }

  requestResume(reason) {
    return request("POST", this.#url("/emergency"), { token: this.token, json: { reason } });
  }

  /** The tracks this candidate can choose from: { tracks, current, duration_min, locked }. */
  tracks() {
    return request("GET", this.#url("/tracks"), { token: this.token });
  }

  chooseTrack(trackId) {
    return request("PUT", this.#url("/track"), { token: this.token, json: { track_id: trackId } });
  }

  /** The outline of this candidate's paper: which questions, their sections and marks, and the
   *  answers saved so far. What a question says comes from openQuestion(). */
  paper() {
    return request("GET", this.#url("/paper"), { token: this.token });
  }

  /** Start a timed section's clock; answers with the paper, now including its questions. */
  openSection(sectionId) {
    return request("POST", this.#url(`/sections/${encodeURIComponent(sectionId)}/open`), { token: this.token });
  }

  /** What one question says, sent while it's open: { question, as_text, limit_s, ends_at, closed }.
   *  Starts its clock if its section limits the time for each question. */
  openQuestion(questionId) {
    return request("POST", this.#url(`/questions/${encodeURIComponent(questionId)}/open`), { token: this.token });
  }

  /** An open question's image as a Blob (the token can't go in an <img> URL). */
  async questionImage(questionId) {
    let resp;
    try {
      resp = await fetch(this.#url(`/questions/${encodeURIComponent(questionId)}/image`), {
        headers: { Authorization: `Bearer ${this.token}` }, credentials: "same-origin",
      });
    } catch {
      throw new ApiError(0, { error: "network", message: "You appear to be offline." });
    }
    if (!resp.ok) throw new ApiError(resp.status, null);
    return resp.blob();
  }

  /** Autosave one answer; `option` is an option id (a list of them for a question with
   *  several correct answers), or null to clear it. */
  saveAnswer(questionId, option) {
    return request("PUT", this.#url(`/answers/${encodeURIComponent(questionId)}`), {
      token: this.token,
      json: { option },
    });
  }

  finish(answers) {
    return request("POST", this.#url("/finish"), { token: this.token, json: { answers } });
  }

  /** `ev` = { id, type, startedAt (ms), durationMs, ongoing, confidence?, meta? } */
  upsertEvent(ev, { keepalive = false } = {}) {
    return request("POST", this.#url("/events"), {
      token: this.token,
      keepalive,
      json: {
        id: ev.id,
        type: ev.type,
        started_at: Math.round(ev.startedAt),
        client_now: Math.round(clock()),
        duration_ms: Math.max(0, Math.round(ev.durationMs)),
        ongoing: ev.ongoing,
        confidence: ev.confidence,
        meta: ev.meta,
      },
    });
  }

  // Identity check. Embeddings go to the server only: never into storage or a URL.

  /** The blinks and head turns measured; the server answers { passed, attempts_left }. */
  identityLiveness(report) {
    return request("POST", this.#url("/identity/liveness"), { token: this.token, json: { report } });
  }

  identityEnroll(embeddings) {
    return request("POST", this.#url("/identity/enroll"), { token: this.token, json: { embeddings } });
  }

  /** kind: "checkin" or "id_card". */
  identityPhoto(kind, blob) {
    return request("POST", this.#url(`/identity/photo/${kind}`), {
      token: this.token,
      body: blob,
      headers: { "Content-Type": "image/jpeg" },
    });
  }

  /** One comparison during the exam. The reply has snapshot_for when it asks for the frame. */
  identityCheck({ embedding, trigger, yaw, faceWidth }) {
    return request("POST", this.#url("/identity/check"), {
      token: this.token,
      json: { embedding, trigger, yaw, face_width: faceWidth },
    });
  }

  // ID document check. Photos come from the live camera only, one at a time; then the attempt.

  /** { required, state: capture | waiting | done | rejected, documents, tries_left, message? } */
  idCheckState() {
    return request("GET", this.#url("/id-check"), { token: this.token });
  }

  /** kind: "card" (close up) or "together" (beside the face). */
  idCheckPhoto(kind, blob) {
    return request("POST", this.#url(`/id-check/photo/${kind}`), {
      token: this.token,
      body: blob,
      headers: { "Content-Type": "image/jpeg" },
    });
  }

  /** { document, masked_confirmed?, card_embedding | unreadable, together_embedding } */
  idCheckSubmit(attempt) {
    return request("POST", this.#url("/id-check"), { token: this.token, json: attempt });
  }

  uploadSnapshot(eventId, blob) {
    return request("POST", this.#url(`/events/${encodeURIComponent(eventId)}/snapshot`), {
      token: this.token,
      body: blob,
      headers: { "Content-Type": "image/jpeg" },
    });
  }
}
