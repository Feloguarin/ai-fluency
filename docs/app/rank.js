/* Your percentile from a release's noisy score bands. Must match percentile() in
   compare-service/worker.js (a test checks they agree). Loaded by index.html and by Node. */
(function (root) {
  "use strict";
  const BANDS = 10;
  // below[k] = people under band k, estimated from whichever end adds up fewer noisy bands,
  // using the exact cohort size n for the top end; kept within [0, n] and never decreasing.
  function percentile(bands, n, score) {
    const below = [0];
    for (let k = 1; k < BANDS; k++) {
      const est = k <= BANDS / 2
        ? bands.slice(0, k).reduce((a, x) => a + x, 0)
        : n - bands.slice(k).reduce((a, x) => a + x, 0);
      below.push(Math.max(below[k - 1], Math.min(n, Math.max(0, est))));
    }
    below.push(n);
    const b = Math.min(BANDS - 1, Math.floor(score / 10));
    return Math.max(0, Math.min(100, Math.round(((below[b] + (below[b + 1] - below[b]) / 2) / n) * 100)));
  }
  const api = { percentile };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.AIF_RANK = api;
})(typeof self !== "undefined" ? self : this);
