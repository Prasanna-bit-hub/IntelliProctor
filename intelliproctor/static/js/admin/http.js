// Admin fetch helper: same-origin cookies, CSRF header on writes, JSON errors, and a redirect
// to the sign-in page when the session has expired.
const csrfToken = () => document.querySelector('meta[name="csrf-token"]')?.content || "";

export class AdminError extends Error {
  constructor(status, body) {
    super(body?.message || (status ? `The server answered ${status}.` : "The server didn’t respond."));
    this.status = status;
    this.code = body?.error || "error";
    this.body = body;
  }
}

/** `json` sends a JSON body; `form` a FormData (multipart, for files). */
export async function adminFetch(url, { method = "GET", json, form } = {}) {
  const headers = { Accept: "application/json" };
  if (method !== "GET") headers["X-CSRFToken"] = csrfToken();
  if (json !== undefined) headers["Content-Type"] = "application/json";
  let resp;
  try {
    resp = await fetch(url, { method, headers, credentials: "same-origin",
                              body: form ?? (json === undefined ? undefined : JSON.stringify(json)) });
  } catch {
    throw new AdminError(0, null);
  }
  const body = await resp.json().catch(() => null);
  if (resp.status === 401) {
    window.location.assign(`/admin/login?next=${encodeURIComponent(window.location.pathname)}`);
    throw new AdminError(401, body);
  }
  if (!resp.ok) throw new AdminError(resp.status, body);
  return body;
}
