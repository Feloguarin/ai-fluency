# AI Fluency launch week: December 14–20, 2026

Help people build their first report and change one habit.

Prepared December 11 with GPT and Claude Opus 5.5. Based on the live V2 landing page and origin/main, not the older README on v2/fixes. This is a publishing plan; nothing has been posted or scheduled.

## Launch readiness comes first

- Fixed live: GitHub About now describes eight habits and a beta level, and links to the current landing page instead of `/app/`.
- Prepared in this branch: README download-and-inspect instructions; landing-page link to those instructions; precise privacy notes for the “ask your AI” route; removal of the stale “all three ways” wording.
- Compare is a preview with example data. Do not promise rankings, a live benchmark, or a population of users.
- `/app/` is an older, still reachable flow. Use only the current landing page in this campaign. Migrating old links is a follow-up, separate from ongoing Compare edits.
- Before Monday, try the released command with a consenting tester on their own machine. Record their operating system, completion, and blocker, not their logs. This research checked the public page and source; it did not run the released tool on someone's private history.

## Positioning and audience

**Main promise:** “Find one habit to improve in how you work with AI.”

**Product sentence:** “AI Fluency turns the history your coding tools already keep into a private report: eight habits, a beta level, and what to try next.”

**Hook to test:** “Did anyone run the tests after the AI's last change?” This is a question, not a claim that most users fail to check.

Start with people already using Claude Code, Codex or Cursor who have local session history. Secondary audience: people teaching those users or leading engineering teams. Ordinary ChatGPT web conversations are not the same thing as Codex sessions. Do not pitch this as a universal assessment for every AI user.

A report can observe workflow evidence; it cannot certify someone's ability or prove productivity. Levels are beta. Credit Dakan and Feller's 4D framework, developed with Anthropic, without suggesting endorsement. The [framework's own site](https://aifluencyframework.org/) and [Anthropic's explanation of observable behaviors](https://academy.claude.com/tutorials/the-ai-fluency-index) support this distinction.

## How a reader becomes a user

1. Post one understandable habit and a visible example.
2. Link directly to https://feloguarin.github.io/ai-fluency/ . Keep the link in the post; do not require a comment to receive it.
3. Point existing AI-tool users to “Ask your AI”; offer Terminal and the inspect-first route alongside it. Explain that their AI tool can see command output under its normal data settings.
4. Ask them to open the report and choose one next step.
5. Invite an optional reply: “Built it. My next habit is ___.” Sharing a score or report is not required.
6. Reply with one useful next action. After a few tasks, invite them to rerun and reflect. Do not promise a level increase within a week.

For someone on a phone: offer the example report now and tell them to save the link for the computer where they use their coding tool. For someone stuck: ask for operating system, tool, and a redacted error, never raw logs.

## Calendar

All times are New York time. These are starting experiments, not claims about the platforms' algorithms. Allocate roughly one hour daily for posting and help. Publish only while available to answer replies. LinkedIn has three main posts; other days are follow-up comments, not forced feed posts.

| Date | X | Threads | LinkedIn | Asset and action | Tag |
|---|---|---|---|---|---|
| Mon Dec 14 | 10:00: launch thread, drafts below | 12:30: personal invitation | Update profile Featured link; answer existing conversations | Example checks screenshot, visibly labeled “Example data”; help first five volunteers | No cold tags |
| Tue Dec 15 | 10:00: setup walkthrough | 12:30: “stuck getting started?” | 09:00: launch post | 30-second walkthrough: landing → copy prompt → completed example report; separate simulated screens from a real run | None |
| Wed Dec 16 | 10:00: what counts as a check | 12:30: ask about final-edit checking | Respond to launch comments | Simple example: test → edit → check again; do not claim a measured failure rate | Boris Cherny, only in a relevant reply |
| Thu Dec 17 | 10:00: privacy and inspection | 12:30: plain privacy explanation | 09:00: privacy and team-learning post | Source link and inspect-first instructions | Simon Willison on X, only for a concrete technical question |
| Fri Dec 18 | 10:00: one next-step prompt | 12:30: one habit people chose | 09:00: learning/framework post | Example “Do this next” card, labeled; optional approved user quote | Rick Dakan on LinkedIn; optional Addy Osmani instead, on engineering angle |
| Sat Dec 19 | 11:00: optional help reminder; otherwise replies | 11:30: light check-in | Reply only | Resolve setup blockers; do not manufacture a success roundup | None |
| Sun Dec 20 | 16:00: recap with confirmed results, or fallback below | 16:30: ask what to improve | Reply only; prepare next week's strongest story | Record completion confirmations, next steps tried, recurring blockers | Only users who agreed to be quoted/tagged |

## Copy to publish

Use the full landing URL wherever “[link]” appears. Visual assets below are briefs, not newly produced recordings. Existing report images are available in `docs/assets/` on main; all use example data. Check that their label remains visible when cropped.

### Monday: launch

**X — four short posts**

1. Did anyone run the tests after your AI's last change? I built AI Fluency to help answer questions like that from your coding history. Eight habits, a beta level, and one thing to try next. Free and open source. [link]
2. It reads the session history your tools already keep on your computer and builds a local report. Claude Code, Codex and Cursor are supported, along with other tools. You can preview a report before running anything.
3. Open the site on your computer and choose Terminal or “Ask your AI.” The report engine doesn't upload your logs. If your AI runs it, that tool can see the command output under its normal data settings.
4. Build your report, choose one next step, and tell me what surprised you. No need to share your score or logs. If setup gets in the way, tell me your operating system and AI tool so I can help.

**Threads**

I wanted a better answer to “am I getting better at working with AI?” So I built AI Fluency. It turns the history your coding tools already keep into a private report with eight habits and a next step. Try it on your computer: [link]. I'm curious which habit surprises you.

### Tuesday: remove setup friction

**X**

Here's how to get your first AI Fluency report: open the site on your computer, choose “Ask your AI,” paste the prompt into your coding tool, then open the report. Terminal works too. Pick ONE habit to work on. [link]

**Threads**

If you saved AI Fluency yesterday, this is your reminder to try it on the computer where you use your coding tool. Stuck getting started? Tell me your tool and operating system. Please don't post your logs. [link]

**LinkedIn**

When an AI finishes coding, what happens after its last edit?

A test that passed before that edit may no longer tell you whether the final result works.

I built AI Fluency to help people inspect habits like this in their own work. It reads the session history their coding tools already keep and builds a report with eight habits, a beta level, and a practical next step.

It is free and open source. The report engine runs on your computer and does not upload your logs. You can run it yourself or ask your coding AI to run it; in the second case, that tool can see the command output under its normal data settings.

Try it here: [link]

Choose one next step. If you want, tell me which one you picked. The attached report uses example data.

### Wednesday: teach the habit

**X**

Test → edit → done? There's a missing step: check again after the edit. AI Fluency looks for checks after the last change. Open your report and see what evidence it found. [link]

**Threads**

When your AI says “done,” do you open the result, run a test, or keep going? AI Fluency gives you a way to look back at that habit. I'm interested in what the report gets right AND what it misses. [link]

**Optional contextual reply to Boris** — only under a directly relevant post:

I've been working on a local report that checks whether verification happened after the final edit. What would you count as convincing evidence that a coding task is finished? The counting rules and source are public: [link].

### Thursday: explain privacy

**X**

AI Fluency's report engine runs locally and doesn't upload your logs. You can download and read the script before running it. If you ask an AI tool to run it, that tool can see the command output. Both paths are explained here: [link]

**Threads**

You shouldn't have to send me your AI conversations to get useful feedback. AI Fluency builds the report on your computer. If your coding AI runs it for you, its usual data settings apply to what it sees. Here's how it works: [link]

**LinkedIn**

A useful conversation about AI habits shouldn't require collecting everyone's private prompts.

AI Fluency's report engine works locally. People can read the script first, build a report on their own computer, and choose whether to share anything.

There is one distinction worth making: when an AI tool runs the command, that tool can see the output. Running it yourself in a terminal keeps those results out of an AI conversation.

For a team exercise, I would ask each person to choose one habit to practice, then discuss what helped. Sharing levels should be optional; the levels are beta, not a basis for ranking employees.

Example and instructions: [link]

### Friday: turn a report into action

**X**

The useful part of an AI Fluency report is what you do next. Pick a “Do this next” suggestion, inspect the change your AI proposes, and try it on your next task. Tell me whether it helped. [link]

**Threads**

If you tried AI Fluency this week, what ONE habit are you working on? Clearer requests? Checking the final result? Saving a rule you keep repeating? No score needed. If you haven't tried it: [link]

**LinkedIn**

AI fluency involves more than writing a good prompt.

Rick Dakan and Joseph Feller's 4D framework, developed with Anthropic, gave me a useful way to think about delegation, description, discernment and diligence.

AI Fluency is my independent attempt to help people reflect on some observable working habits using their own coding-tool history. It cannot see everything that matters, and its levels are beta.

The practical question is: which habit will you change on your next task?

Build a private report: [link]

Rick, I'd value your perspective on where this kind of evidence helps reflection and where it falls short.

Select Rick's verified LinkedIn profile when composing; do not imply he has reviewed the tool. Credit Joseph in text; his exact LinkedIn profile was not confirmed.

### Saturday: support, optional

**X**

Trying AI Fluency this weekend? If setup fails, reply with your operating system, coding tool, and a redacted error. Keep logs and private project details out of the reply. Start here: [link]

**Threads**

Weekend experiment: build your AI Fluency report and pick one habit to try on your next task. I'd love to hear what made the report useful, or what stopped you getting there. [link]

### Sunday: close the loop

**X — safe fallback if there isn't enough feedback for a roundup**

What would make AI Fluency more useful: easier setup, clearer explanations, or better next steps? If you built a report this week, tell me where it helped or fell short. You can still try it here: [link]

**Threads — safe fallback**

A week of sharing AI Fluency has me focused on one question: does the report help you change something? If you tried it, what did you do next? If you got stuck, where? [link]

If there are confirmed results, replace the opener with the exact number of people who voluntarily confirmed completion and one permissioned quote. Do not turn downloads into users, examples into evidence, or a few replies into population claims.

## Who to tag and why

These are research-backed candidates, not promises of interest or reach. Use at most one relevant person per post or reply. Never repeat the same cold ask on all three platforms.

| Person | Where | Relevant angle and ask | Evidence / confidence |
|---|---|---|---|
| Rick Dakan | [LinkedIn](https://www.linkedin.com/in/rick-dakan) | Friday framework credit; ask where log-based reflection helps or misses the point | Profile and framework authorship verified through LinkedIn and the framework's own site |
| Boris Cherny | [X @bcherny](https://x.com/bcherny) | Wednesday: what should count as a final verification? Prefer a relevant reply | Public X profile identifies Claude Code |
| Simon Willison | [X @simonw](https://x.com/simonw) | Thursday: local report, inspectable script, limits of log evidence | Handle linked by [his own site](https://simonwillison.net/about/) |
| Addy Osmani | [X @addyosmani](https://x.com/addyosmani), [LinkedIn](https://www.linkedin.com/in/addyosmani/) | Alternative Friday engineering post: making one useful habit persist across tasks | Accounts and AI engineering focus linked from [his own site](https://addyosmani.com/) |
| Ethan Mollick | [LinkedIn](https://www.linkedin.com/in/emollick) | Later, after a small pilot: offer a concrete finding about reflection, with limitations | LinkedIn profile found; a stretch candidate, not part of the first week's critical path |
| Joseph Feller | Name in attribution; no unverified tag | Framework co-author; ask about measurement limits only after verifying the exact account | [Framework site](https://aifluencyframework.org/) and [UCC profile](https://research.ucc.ie/en/persons/joseph-feller/) confirm identity; exact social profile unconfirmed |

**Threads:** Simon's `@simonwillison` appears in third-party records, but the profile could not be verified directly in this research. Do not transfer X handles to Threads or guess. Week one should use no cold named Threads tags: respond to relevant builders who engage and tag only people who actually tried it and agreed to be mentioned. A confirmed tester is more useful than a speculative celebrity tag.

## Daily operating routine and measurement

Spend 15 minutes before a post joining a few relevant conversations with a useful answer; do not paste the same link into unrelated discussions. Spend 30 minutes after posting helping readers start. Spend 15 minutes later recording blockers and following up with people who requested help. DMs are draft-only unless separately authorized.

**Internal first-week goals, not forecasts:** 15 voluntarily confirmed completed reports, 5 people who report trying a next step, and 3 follow-up accounts of what changed. A larger audience may support higher targets, but no account analytics were available here.

Track in a simple private note: date, platform/post URL, optional completion confirmation, next step tried, blocker, and permission to quote. Do not collect reports or transcripts. Completion confirmations are a lower bound; many people will run it silently. Release downloads can be a rough interest signal, but include retries and are not unique users. No tracking was added to the product.

If the first five volunteers cannot finish, pause new launch posts and fix setup. If people finish but do not know what to do, improve the next-step explanation. If they complete and try changes, reuse the strongest hook. Use native platform link-click counts only if available; UTM links alone do not measure completions.

No follower counts, expected impressions, algorithm claims, or claims of improving users' skill are needed to execute this plan.
