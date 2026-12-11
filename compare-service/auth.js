/* Small crypto and time helpers for sign-in. No secrets live here; they come from env. */

const enc = new TextEncoder();

export function b64url(bytes) {
  let s = "";
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function randomToken(bytes = 32) {
  const a = new Uint8Array(bytes);
  crypto.getRandomValues(a);
  return b64url(a);
}

export async function sha256b64(text) {
  return b64url(await crypto.subtle.digest("SHA-256", enc.encode(text)));
}

// Weeks are whole numbers counted from Monday 1970-01-05 (UTC). Only week numbers are
// ever stored next to an account, never dates or times.
const WEEK0 = Date.UTC(1970, 0, 5);
export function weekOf(date) {
  return Math.floor((date.getTime() - WEEK0) / (7 * 86400000));
}
export function weekStart(week) {
  return new Date(WEEK0 + week * 7 * 86400000);
}
export function dayOf(date) {
  return Math.floor(date.getTime() / 86400000);
}

// GitHub sign-in: the URL the popup is sent to.
// `base` and `apiBase` exist only so a local end-to-end test can stand in for GitHub.
export function githubAuthorizeUrl({ clientId, redirectUri, state, codeChallenge, base = "https://github.com" }) {
  const u = new URL(base + "/login/oauth/authorize");
  u.searchParams.set("client_id", clientId);
  u.searchParams.set("redirect_uri", redirectUri);
  u.searchParams.set("state", state);
  u.searchParams.set("code_challenge", codeChallenge);
  u.searchParams.set("code_challenge_method", "S256");
  u.searchParams.set("allow_signup", "false");
  // No scope: only the public profile (id, login, account age) is read.
  return u.toString();
}

// Swap the one-time code for a GitHub token, read the public profile, and drop the token.
export async function githubProfile({ http, clientId, clientSecret, code, redirectUri, codeVerifier, base = "https://github.com", apiBase = "https://api.github.com" }) {
  const tok = await http(base + "/login/oauth/access_token", {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ client_id: clientId, client_secret: clientSecret, code, redirect_uri: redirectUri, code_verifier: codeVerifier }),
  });
  const t = await tok.json().catch(() => ({}));
  if (!t.access_token) return null;
  const res = await http(apiBase + "/user", {
    headers: { Authorization: "Bearer " + t.access_token, Accept: "application/vnd.github+json", "User-Agent": "ai-fluency-compare" },
  });
  if (!res.ok) return null;
  const u = await res.json();
  if (!Number.isInteger(u.id) || typeof u.login !== "string") return null;
  return {
    githubId: u.id,
    login: u.login,
    createdAt: Date.parse(u.created_at) || Date.now(),
    publicRepos: Number(u.public_repos) || 0,
    followers: Number(u.followers) || 0,
  };
}

// Cloudflare Turnstile, checked on the server. One challenge per share.
export async function turnstileOk({ http, secret, token, hostname, action }) {
  if (!secret) return false;  // not configured: fail closed
  if (!token || token.length > 2048) return false;
  const body = new FormData();
  body.append("secret", secret);
  body.append("response", token);
  const res = await http("https://challenges.cloudflare.com/turnstile/v0/siteverify", { method: "POST", body });
  const out = await res.json().catch(() => ({}));
  return !!out.success && (!hostname || out.hostname === hostname) && (!action || out.action === action);
}
