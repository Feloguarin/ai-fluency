(function () {
  "use strict";

  const data = window.AIF_DATA;
  const app = document.getElementById("app");
  if (!data || !data.coaching) {
    app.textContent = "Run AI Fluency to make a report from your logs.";
    return;
  }

  const { action, dimensions } = data.coaching;
  const { sessions, first_day, last_day } = data.data;
  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);
  const format = (number) => number.toLocaleString("en-US");
  const count = (number, unit) => `${format(number)} ${unit}${number === 1 ? "" : "s"}`;
  const date = (day) => new Intl.DateTimeFormat("en-US", {
    month: "short", day: "numeric", year: "numeric", timeZone: "UTC"
  }).format(new Date(day + "T00:00:00Z"));
  const dateRange = first_day && last_day
    ? (first_day === last_day ? date(first_day) : `${date(first_day)} – ${date(last_day)}`) : "";
  document.getElementById("scope").textContent = [
    data.example ? "Example report" : "Private report", count(sessions, "session"), dateRange
  ].filter(Boolean).join(" · ");

  function evidenceCard(dimension, row) {
    const determinate = row.observed + row.not_observed;
    const total = determinate + row.unclear;
    const summary = determinate ? `${format(row.observed)} of ${format(determinate)} observed`
      : (row.unclear ? "Results unclear" : (row.supported_sessions ? "No matching activity" : "Unavailable in these logs"));
    const states = [
      ["observed", row.observed, "observed"],
      ["absent", row.not_observed, "not observed"],
      ["unclear", row.unclear, "unclear"],
    ];
    const bar = total ? `<span class="bar" aria-hidden="true">${states.map(([style, value]) =>
      `<span class="${style}" style="width:${100 * value / total}%"></span>`).join("")}</span>` : "";
    const distribution = total ? `<ul class="dist" aria-label="Evidence counts for ${escape(row.unit)}">${
      states.map(([style, value, label]) =>
        `<li><span class="${style}" aria-hidden="true"></span>${format(value)} ${label}</li>`).join("")
    }</ul>` : "";
    const checks = row.check_results;
    return `<details class="card" id="${dimension.toLowerCase()}">
      <summary><span class="dimension">${dimension}</span><span class="signal">${escape(row.title)}</span>
        <span class="caption">${summary}${determinate && row.unclear ? ` · ${format(row.unclear)} unclear` : ""}</span>${bar}</summary>
      <div class="detail">
        ${distribution}
        <p>${escape(row.method)}</p>
        ${dimension === "Delegation" && row.observed ? `<p>A person supplied or requested a plan in
          ${format(row.human_plans)} of the ${format(row.observed)} tasks with a recorded plan.</p>` : ""}
        ${checks && row.observed ? `<p>Among checked tasks, ${format(checks.requested)} had a recorded request for a check and
          ${format(checks.unattributed)} did not. ${format(checks.failed)} ended with a recorded check failure.</p>` : ""}
        <p>${escape(row.limits)}</p>
        <p>Log coverage for this signal is ${format(row.supported_sessions)} of ${count(sessions, "session")}.</p>
        ${row.examples.length ? `<ul aria-label="Recent examples">${row.examples.map((example) =>
          `<li>${escape(example.tool)} on ${date(example.day)} · ${example.state === "observed" ? "Observed" : "Not observed"}</li>`).join("")}</ul>` : ""}
      </div>
    </details>`;
  }

  const lead = action && dimensions[action.dimension];
  app.innerHTML = `<section class="hero ${lead ? "with-action" : ""}" aria-labelledby="next">
    <div>
      <p class="eyebrow">Next session</p>
      <h1 id="next">${lead ? escape(action.title) : "No clear next step yet"}</h1>
      <p class="explanation">${lead
        ? `${escape(lead.gap)} in ${format(lead.not_observed)} of ${format(lead.observed + lead.not_observed)} ${escape(lead.unit)}.${lead.unclear ? " Another " + format(lead.unclear) + (lead.unclear === 1 ? " was" : " were") + " unclear." : ""}`
        : "Open the evidence below to see what your logs cover."}</p>
    </div>
    ${lead ? `<div class="prompt-panel">
      <p id="suggestion">${escape(action.prompt)}</p>
      <button type="button" id="copy" aria-describedby="suggestion">Copy prompt</button>
      <span role="status" id="copy-status"></span>
      <textarea id="copy-fallback" aria-label="Prompt to copy" readonly hidden></textarea>
    </div>` : ""}
  </section>
  <section class="evidence" aria-labelledby="evidence-title">
    <h2 id="evidence-title">What the logs show</h2>
    <p>Four behaviors informed by the 4D framework.</p>
    <div class="grid">${Object.entries(dimensions).map(([dimension, row]) => evidenceCard(dimension, row)).join("")}</div>
  </section>
  <footer>
    <details>
      <summary>About these findings</summary>
      <p>Coaching requires at least 20 clear cases and a gap in at least one in five of those cases, across at least three sessions. Unclear cases can make up at most one in five of the total. The report checks final-edit checks, sharing checks, opening requests and planning, in that order.</p>
      <p><a href="https://www-cdn.anthropic.com/b383cf6baddbfc72fdf8b0ed533a518e2872d531.pdf" target="_blank" rel="noopener">The AI Fluency Framework by Rick Dakan, Joseph Feller and Anthropic</a></p>
    </details>
  </footer>`;

  if (lead) document.getElementById("copy").addEventListener("click", async () => {
    const status = document.getElementById("copy-status");
    try {
      await navigator.clipboard.writeText(action.prompt);
      status.textContent = "Copied";
    } catch {
      const field = document.getElementById("copy-fallback");
      field.value = action.prompt;
      field.hidden = false;
      field.select();
      status.textContent = "Select and copy the prompt below.";
    }
  });
})();
