/* Small crypto, time and sign-in helpers. No secrets live here; they come from env. */

const enc = new TextEncoder();

export function b64url(bytes) {
  let s = "";
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromB64url(text) {
  const s = String(text).replace(/-/g, "+").replace(/_/g, "/");
  return atob(s + "=".repeat((4 - (s.length % 4)) % 4));
}

export function randomToken(bytes = 32) {
  const a = new Uint8Array(bytes);
  crypto.getRandomValues(a);
  return b64url(a);
}

export async function sha256b64(text) {
  return b64url(await crypto.subtle.digest("SHA-256", enc.encode(text)));
}

// Keyed hash of a provider's user id. Without the secret, a leaked table can't be matched
// back to accounts by hashing every GitHub id.
export async function hmacB64(secret, text) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return b64url(await crypto.subtle.sign("HMAC", key, enc.encode(text)));
}

// Months are the only time unit stored next to an account: "2027-01".
export function monthOf(date) {
  return date.toISOString().slice(0, 7);
}
export function previousMonth(month) {
  const [y, m] = month.split("-").map(Number);
  return m === 1 ? `${y - 1}-12` : `${y}-${String(m - 1).padStart(2, "0")}`;
}

// ---- GitHub -------------------------------------------------------------------------------
// `base` and `apiBase` exist only so a test can stand in for GitHub.
export function githubAuthorizeUrl({ clientId, redirectUri, state, codeChallenge, base = "https://github.com" }) {
  const u = new URL(base + "/login/oauth/authorize");
  u.searchParams.set("client_id", clientId);
  u.searchParams.set("redirect_uri", redirectUri);
  u.searchParams.set("state", state);
  u.searchParams.set("code_challenge", codeChallenge);
  u.searchParams.set("code_challenge_method", "S256");
  u.searchParams.set("allow_signup", "false");
  // No scope: only the public profile is readable, and only its numeric id is used.
  return u.toString();
}

// Swap the one-time code for a token, read the account's numeric id, and drop the token.
export async function githubSubject({ http, clientId, clientSecret, code, redirectUri, codeVerifier, base = "https://github.com", apiBase = "https://api.github.com" }) {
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
  const u = await res.json().catch(() => ({}));
  return Number.isInteger(u.id) && u.id > 0 ? String(u.id) : null;
}

// ---- Google -------------------------------------------------------------------------------
// Scope "openid" only: Google returns a stable account id ("sub") and no email or name.
export function googleAuthorizeUrl({ clientId, redirectUri, state, codeChallenge, base = "https://accounts.google.com" }) {
  const u = new URL(base + "/o/oauth2/v2/auth");
  u.searchParams.set("client_id", clientId);
  u.searchParams.set("redirect_uri", redirectUri);
  u.searchParams.set("response_type", "code");
  u.searchParams.set("scope", "openid");
  u.searchParams.set("state", state);
  u.searchParams.set("code_challenge", codeChallenge);
  u.searchParams.set("code_challenge_method", "S256");
  u.searchParams.set("prompt", "select_account");
  return u.toString();
}

// The ID token comes straight from Google's token endpoint over HTTPS in exchange for our
// client secret, so its claims can be read without checking the signature (Google's own
// guidance). Audience, issuer and expiry are still checked.
export async function googleSubject({ http, clientId, clientSecret, code, redirectUri, codeVerifier, now = Date.now(), tokenUrl = "https://oauth2.googleapis.com/token" }) {
  const body = new URLSearchParams({ client_id: clientId, client_secret: clientSecret, code, redirect_uri: redirectUri,
    code_verifier: codeVerifier, grant_type: "authorization_code" });
  const res = await http(tokenUrl, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: body.toString() });
  const t = await res.json().catch(() => ({}));
  const parts = typeof t.id_token === "string" ? t.id_token.split(".") : [];
  if (parts.length !== 3) return null;
  let claims;
  try { claims = JSON.parse(fromB64url(parts[1])); } catch (e) { return null; }
  if (claims.aud !== clientId) return null;
  if (!["https://accounts.google.com", "accounts.google.com"].includes(claims.iss)) return null;
  if (!(Number(claims.exp) * 1000 > now)) return null;
  return typeof claims.sub === "string" && /^[0-9]{1,64}$/.test(claims.sub) ? claims.sub : null;
}
