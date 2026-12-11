/* A first comparison that needs no other sharers: published figures from Anthropic's AI Fluency
   Index (Swanson, Bent, Ludwig, Dakan, Feller; Feb 23, 2026). The study scored 9,830 multi-turn
   Claude.ai chats from January 20 to 26, 2026, for 11 behaviors of the 4D framework, each as
   present or absent per chat. Only the three behaviors that match a habit in this report are used.
   The measures differ (chats that showed it at least once vs. coding tasks), so the page calls it a
   rough guide, never a ranking. */
(function (root) {
  "use strict";
  var STUDY = {
    name: "Anthropic's AI Fluency Index",
    url: "https://www.anthropic.com/research/AI-fluency-index",
    cite: "Swanson, Bent, Ludwig, Dakan and Feller, \"Anthropic Education Report: The AI Fluency Index\", February 23, 2026",
    chats: 9830,
    window: "January 20 to 26, 2026",
    rows: [
      { habit: "say_what_you_need", behavior: "clarifies the goal before asking for help", d4: "Description", pct: 51.1 },
      { habit: "plan_first", behavior: "asks the AI about the approach before it starts", d4: "Delegation", pct: 10.1 },
      { habit: "check_last_change", behavior: "checks the facts and claims that matter", d4: "Discernment", pct: 8.7 }
    ]
  };

  // habits: the person's rounded record (multiples of 10, 90 means 90 to 100, or null).
  // Returns one row per matched habit the person has a number for.
  function compare(habits) {
    var out = [];
    STUDY.rows.forEach(function (r) {
      var v = habits ? habits[r.habit] : null;
      if (v === null || v === undefined || v % 10 !== 0 || v < 0 || v > 90) return;
      var hi = v + 10;
      var side = hi <= r.pct ? "less" : v >= r.pct ? "more" : "same";
      out.push({ habit: r.habit, behavior: r.behavior, d4: r.d4, pct: r.pct, lo: v, hi: hi, side: side });
    });
    return out;
  }

  var api = { STUDY: STUDY, compare: compare };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.AIF_REFERENCE = api;
})(this);
