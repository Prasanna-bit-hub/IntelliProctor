// Candidate API client. The session token lives in sessionStorage so a page refresh doesn't
// lose the exam, and is never put in a URL.
import { clock } from "./net.js";

const STORE_KEY = "intelliproctor.session";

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

  static async create({ candidateName, candidateId, examCode, consent, clientInfo }) {
    const data = await request("POST", "/api/sessions", {
      json: { candidate_name: candidateName, candidate_id: candidateId, exam_code: examCode,
              consent, client_info: clientInfo },
    });
    const api = new CandidateApi({ sessionId: data.session_id, token: data.token, exam: data.exam });
    api.save({ candidateName });
    return api;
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

  static clear() {
    sessionStorage.removeItem(STORE_KEY);
  }

  #url(path) {
    return `/api/sessions/${encodeURIComponent(this.sessionId)}${path}`;
  }

  start(calibration, checks) {
    return request("POST", this.#url("/start"), { token: this.token, json: { calibration, checks } });
  }

  /** { status, warning, acknowledged, resuming, identity } while live; { status } once ended. */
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

  /** This candidate's questions (no answer key) and the answers saved so far. */
  paper() {
    return request("GET", this.#url("/paper"), { token: this.token });
  }

  /** Autosave one answer; `option` is an option id, or null to clear it. */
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

  uploadSnapshot(eventId, blob) {
    return request("POST", this.#url(`/events/${encodeURIComponent(eventId)}/snapshot`), {
      token: this.token,
      body: blob,
      headers: { "Content-Type": "image/jpeg" },
    });
  }
}
