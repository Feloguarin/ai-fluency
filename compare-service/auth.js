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
    provider: "github",
    uid: String(u.id),
    login: u.login,
    createdAt: Date.parse(u.created_at) || Date.now(),
    publicRepos: Number(u.public_repos) || 0,
    followers: Number(u.followers) || 0,
  };
}

// Google sign-in: the URL the popup is sent to. Asks only for "openid email": the account's
// stable id and its email address, which the owner needs to tell who to approve.
export function googleAuthorizeUrl({ clientId, redirectUri, state, codeChallenge, base = "https://accounts.google.com" }) {
  const u = new URL(base + "/o/oauth2/v2/auth");
  u.searchParams.set("client_id", clientId);
  u.searchParams.set("redirect_uri", redirectUri);
  u.searchParams.set("response_type", "code");
  u.searchParams.set("scope", "openid email");
  u.searchParams.set("state", state);
  u.searchParams.set("code_challenge", codeChallenge);
  u.searchParams.set("code_challenge_method", "S256");
  u.searchParams.set("prompt", "select_account");
  return u.toString();
}

function decodeJwtPayload(jwt) {
  const part = String(jwt || "").split(".")[1];
  if (!part) return null;
  try {
    const b64 = part.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((part.length + 3) % 4);
    return JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))));
  } catch (e) { return null; }
}

// Swap the one-time code for Google's ID token and read who signed in. The token comes
// straight from Google's token endpoint over TLS, so (as Google's docs allow) its claims are
// read without checking the signature; audience, issuer, expiry and a verified email are checked.
// Google shares no account creation date, so Google accounts have no age check.
export async function googleProfile({ http, clientId, clientSecret, code, redirectUri, codeVerifier, now = Date.now(), tokenUrl = "https://oauth2.googleapis.com/token" }) {
  const res = await http(tokenUrl, {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ code, client_id: clientId, client_secret: clientSecret, redirect_uri: redirectUri,
      grant_type: "authorization_code", code_verifier: codeVerifier }).toString(),
  });
  const t = await res.json().catch(() => ({}));
  const c = decodeJwtPayload(t.id_token);
  if (!c || typeof c.sub !== "string" || !/^[0-9]{1,64}$/.test(c.sub)) return null;
  if (c.aud !== clientId || !["accounts.google.com", "https://accounts.google.com"].includes(c.iss)) return null;
  if (!(Number(c.exp) * 1000 > now)) return null;
  if (c.email_verified !== true || typeof c.email !== "string") return null;
  return { provider: "google", uid: "g:" + c.sub, login: c.email.toLowerCase(), createdAt: null };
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
