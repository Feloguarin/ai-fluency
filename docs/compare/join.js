/* Compare sign-in and saving, for docs/compare/index.html.

   Sign-in is a full-page trip to Google or GitHub and back (no popups, so it works on phones
   and with strict browsers). Before leaving, this page keeps a one-time secret (the verifier)
   and the record in this tab's sessionStorage. The service sends the page back with a
   one-use, 60-second ticket in the #fragment, which browsers never send to any server; only
   this tab's verifier can turn it into a session. The session is remembered in localStorage
   so later visits skip sign-in.

   window.AIF_JOIN(rec, provider)  leaves for sign-in ("google" | "github"). Call it inside
                                   the click handler. Rejects only if it can't start.
   window.AIF_RESUME(rec)          on page load: finishes a sign-in that just came back (the
                                   person clicked a sign-in button here), saves rec and resolves
                                   {account, story}. Otherwise resolves null. With rec null (the
                                   "your data" page) it only signs in and saves nothing.
   window.AIF_SIGNED_IN()          true when this browser remembers a session.
   window.AIF_SHARE(rec)           with a remembered session, saves rec and resolves {account,
                                   story}; null when the session has ended. Call it only from a
                                   click: a link alone must never share for someone.
   window.AIF_ME()                 your account (provider, joined month, months shared), or null
                                   when this browser isn't signed in.
   window.AIF_STORY(version)       the newest published month, or null. No sign-in.
   window.AIF_EXPORT()             everything kept about you, as JSON.
   window.AIF_DELETE()             deletes your account and every saved row, then signs out.
   window.AIF_SIGNOUT()            forgets the session in this browser and on the service.
   The service address comes from window.AIF_COMPARE.API. */
(function () {
  "use strict";
  var SESSION = "aif.compare.session", PENDING = "aif.compare.pending";
  var SOON = "Comparisons open soon.";

  function api() {
    var c = window.AIF_COMPARE || {};
    return String(c.API || "").replace(/\/$/, "");
  }
  function b64url(bytes) {
    var s = "";
    for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  function random(n) {
    var a = new Uint8Array(n);
    crypto.getRandomValues(a);
    return b64url(a);
  }
  function sha256(text) {
    return crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)).then(function (d) { return b64url(new Uint8Array(d)); });
  }
  function store(kind, key, value) {
    try {
      var s = kind === "local" ? localStorage : sessionStorage;
      if (value === undefined) return JSON.parse(s.getItem(key) || "null");
      if (value === null) s.removeItem(key); else s.setItem(key, JSON.stringify(value));
    } catch (e) { return null; }
    return null;
  }
  function call(path, opts) {
    opts = opts || {};
    var headers = { "Content-Type": "application/json" };
    var sess = store("local", SESSION);
    if (opts.auth && sess && sess.token) headers.Authorization = "Bearer " + sess.token;
    return fetch(api() + path, {
      method: opts.body ? "POST" : (opts.method || "GET"), headers: headers, body: opts.body ? JSON.stringify(opts.body) : undefined,
      credentials: "omit", referrerPolicy: "no-referrer", cache: "no-store",
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (out) {
        if (res.status === 401 && opts.auth) store("local", SESSION, null);
        if (!res.ok) { var e = new Error(out.error || "The comparison service didn't answer. Please try again."); e.status = res.status; throw e; }
        return out;
      });
    }, function () { throw new Error("Couldn't reach the comparison service. Check your connection and try again."); });
  }

  // A sign-in that just came back: take the ticket out of the address before anything else
  // reads it, and put the record's #r= link back so the page works as usual.
  var returned = null;
  (function () {
    var h = location.hash.replace(/^#/, "");
    if (!/(^|&)aif_(ticket|error)=/.test(h)) return;
    var p = new URLSearchParams(h);
    var pending = store("session", PENDING);
    returned = { ticket: p.get("aif_ticket"), error: p.get("aif_error"), pending: pending };
    var hash = pending && pending.hash ? pending.hash : "";
    try { history.replaceState(null, "", location.pathname + location.search + hash); } catch (e) { location.hash = hash; }
  })();

  function finish(rec) {
    return call("/contribute", { auth: true, body: { record: rec } }).then(function (saved) {
      return story(rec.scoring_version).then(function (s) { return { account: saved.account, story: s, month: saved.month, replaced: saved.replaced }; });
    });
  }
  function story(version) {
    return call("/story?v=" + encodeURIComponent(version || "")).then(function (o) { return o.story || null; }, function () { return null; });
  }

  window.AIF_JOIN = function (rec, provider) {
    if (!api()) return Promise.reject(new Error(SOON));
    if (provider !== "google" && provider !== "github") return Promise.reject(new Error("Choose Google or GitHub."));
    var verifier = random(32);
    store("session", PENDING, { verifier: verifier, rec: rec, hash: location.hash });
    return sha256(verifier).then(function (challenge) {
      var back = location.origin + location.pathname;
      location.assign(api() + "/auth/start?" + new URLSearchParams({ provider: provider, challenge: challenge, back: back }).toString());
      return new Promise(function () {});   // the page is leaving
    });
  };

  window.AIF_RESUME = function (rec) {
    if (!api()) return Promise.resolve(null);
    if (returned) {
      var r = returned;
      returned = null;
      store("session", PENDING, null);
      if (r.error) return Promise.reject(new Error(r.error));
      if (!r.ticket || !r.pending || !r.pending.verifier) return Promise.reject(new Error("Sign-in didn't finish. Please try again."));
      return call("/auth/redeem", { body: { ticket: r.ticket, verifier: r.pending.verifier } }).then(function (out) {
        store("local", SESSION, { token: out.token });
        var record = rec || r.pending.rec;
        return record ? finish(record) : { account: out.account, story: null };
      });
    }
    return Promise.resolve(null);
  };

  window.AIF_SIGNED_IN = function () { var s = store("local", SESSION); return !!(api() && s && s.token); };
  window.AIF_SHARE = function (rec) {
    if (!window.AIF_SIGNED_IN() || !rec) return Promise.resolve(null);
    return finish(rec).catch(function (e) { if (e.status === 401) return null; throw e; });
  };

  window.AIF_ME = function () {
    var sess = store("local", SESSION);
    if (!api() || !sess || !sess.token) return Promise.resolve(null);
    return call("/me", { auth: true }).then(function (o) { return o.account || null; }, function (e) { if (e.status === 401) return null; throw e; });
  };
  window.AIF_STORY = function (version) { return api() ? story(version) : Promise.resolve(null); };
  window.AIF_EXPORT = function () { return api() ? call("/me/export", { auth: true }) : Promise.reject(new Error(SOON)); };
  window.AIF_DELETE = function () {
    if (!api()) return Promise.reject(new Error(SOON));
    return call("/me/delete", { auth: true, body: {} }).then(function (out) { store("local", SESSION, null); return out; });
  };
  window.AIF_SIGNOUT = function () {
    var had = store("local", SESSION);
    store("local", SESSION, null);
    if (!api() || !had || !had.token) return Promise.resolve({ ok: true });
    return fetch(api() + "/auth/signout", { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + had.token },
      body: "{}", credentials: "omit", referrerPolicy: "no-referrer" }).then(function () { return { ok: true }; }, function () { return { ok: true }; });
  };
})();
