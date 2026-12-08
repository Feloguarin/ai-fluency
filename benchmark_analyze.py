#!/usr/bin/env python3
"""Step 2 Multi-Track Benchmark Analytics (benchmark_analyze.py).

Reads episodes.jsonl or benchmark_bundle.json produced by benchmark_extract.py
and generates multi-track insights across:
  - Build (Code): tests passing, file thrashing, git HEAD line survival
  - Create (Knowledge Work): source-grounded writing, rewrite loops, clean acceptance
  - Explore / Personal: first-pass clarity, concise resolution, zero unfair test penalties

Also tests which human habits actually move outcomes (controlling by sample size
and work track) and renders terminal, JSON, or standalone HTML reports.

Pure Python 3.8+ standard library. Zero external runtime dependencies.
"""

import argparse
import html as _html
import json
import math
import os
import statistics
from collections import Counter, defaultdict

import benchmark_extract as be
import insight

INSIGHTS_SCHEMA = "ai-fluency-benchmark-insights/1"

TRACK_META = {
    "build_code": {
        "label": "Build (Code)",
        "emoji": "⚙️",
        "desc": "Software edits, debugging, refactors & test runs",
    },
    "create_knowledge": {
        "label": "Create (Knowledge Work)",
        "emoji": "📝",
        "desc": "Docs, specs, memos, research, analysis & structured writing",
    },
    "explore_personal": {
        "label": "Explore / Personal",
        "emoji": "🧭",
        "desc": "Q&A, brainstorming, learning & everyday tasks",
    },
}


def _model_family(models):
    if not models:
        return "unknown"
    m = str(models[-1]).lower()
    if "opus" in m:
        return "claude-opus"
    if "sonnet" in m:
        return "claude-sonnet"
    if "haiku" in m:
        return "claude-haiku"
    if "codex" in m:
        return "gpt-codex"
    if "gpt-5" in m:
        return "gpt-5"
    if "gpt-4" in m:
        return "gpt-4"
    if "gemini" in m:
        return "gemini"
    return m.split("@")[0][:24]


def _backfill_episode(ep):
    """Ensure older Step 1 episode rows also get clean work_track / complexity_tier defaults."""
    row = dict(ep)
    if not row.get("work_track"):
        files = row.get("edited_files") or []
        code_ed = sum(1 for f in files if be._file_kind(f) == "code")
        doc_ed = sum(1 for f in files if be._file_kind(f) == "doc")
        cfg_ed = sum(1 for f in files if be._file_kind(f) == "config")
        row["work_track"] = be._classify_work_track(
            source=row.get("source", ""),
            prompts=row.get("prompt_previews") or [],
            tool_calls=int(row.get("tool_calls") or 0),
            verify_attempts=int(row.get("verify_attempts") or 0),
            code_edited=code_ed,
            doc_edited=doc_ed,
            config_edited=cfg_ed,
            code_reads=0,
            doc_reads=0,
            web_events=int(row.get("web_events") or 0),
            edit_events=int(row.get("edit_events") or 0),
            write_events=int(row.get("write_events") or 0),
        )
    if not row.get("complexity_tier"):
        row["complexity_tier"] = be._classify_complexity_tier(
            work_track=row["work_track"],
            prompt_count=int(row.get("prompt_count") or 0),
            tool_calls=int(row.get("tool_calls") or 0),
            distinct_files_edited=int(row.get("distinct_files_edited") or 0),
            edit_lines_added=int(row.get("edit_lines_added") or 0),
            edit_lines_removed=int(row.get("edit_lines_removed") or 0),
            write_lines_added=int(row.get("write_lines_added") or 0),
            verify_attempts=int(row.get("verify_attempts") or 0),
            read_events=int(row.get("read_events") or 0),
            web_events=int(row.get("web_events") or 0),
        )
    if "rewrite_cues" not in row:
        row["rewrite_cues"] = 0
    if "first_pass_clean" not in row:
        row["first_pass_clean"] = bool(
            int(row.get("prompt_count") or 0) > 0
            and int(row.get("correction_count") or 0) == 0
            and int(row.get("rewrite_cues") or 0) == 0
            and int(row.get("vetoes") or 0) == 0
            and int(row.get("verify_failures") or 0) == 0
        )
    if "ended_cleanly" not in row:
        row["ended_cleanly"] = not bool(row.get("ended_with_verify_fail"))
    if "has_deliverable" not in row:
        row["has_deliverable"] = bool(int(row.get("total_edits") or 0) > 0)
    return row


def load_episodes(path):
    """Load episodes from a Step 1/2 episodes.jsonl or benchmark_bundle.json file."""
    with open(path, encoding="utf-8") as fh:
        raw = fh.read().strip()
    if not raw:
        return []
    eps = None
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            eps = data.get("episodes") if isinstance(data.get("episodes"), list) else ([data] if "episode_id" in data else [])
        elif isinstance(data, list):
            eps = data
    except json.JSONDecodeError:
        eps = None
    if eps is None:
        eps = [json.loads(line) for line in raw.splitlines() if line.strip()]
    return [_backfill_episode(e) for e in eps]


def _mean(vals):
    return round(sum(vals) / len(vals), 4) if vals else None


def _median(vals):
    return round(statistics.median(vals), 2) if vals else None


def _rate(num, den):
    return round(num / den, 4) if den > 0 else None


def _git_field(e, key):
    """Read a git metric from a flattened JSONL row or a nested bundle episode."""
    if key in e:
        return e.get(key)
    return (e.get("git") or {}).get(key)


def _survival_label(t):
    n = t.get("git_ai_survival_mature_episodes") or 0
    if not n:
        return "n/a"
    return f"{_pct(t.get('git_mean_ai_line_survival_rate_mature'))} (n={n})"


def _summarize_group(eps):
    """Compute fair multi-track metrics over an episode subset."""
    n = len(eps)
    if n == 0:
        return {"episodes": 0}

    prompts = [int(e.get("prompt_count") or 0) for e in eps]
    active_s = [float(e.get("active_seconds") or 0.0) for e in eps]
    review_s = [float(e.get("human_review_seconds") or 0.0) for e in eps]
    post_edit_gaps = [float(e["post_edit_review_median_s"]) for e in eps if e.get("post_edit_review_median_s") is not None]

    clean_first = sum(1 for e in eps if e.get("first_pass_clean"))
    ended_clean = sum(1 for e in eps if e.get("ended_cleanly"))
    rework_eps = sum(1 for e in eps if (int(e.get("correction_count") or 0) + int(e.get("rewrite_cues") or 0)) > 0)
    with_constraints = sum(1 for e in eps if float(e.get("constraint_rate") or 0.0) > 0)
    with_intent = sum(1 for e in eps if float(e.get("intent_rate") or 0.0) > 0)

    # Code-specific metrics (computed ONLY over episodes with known verification outcomes/edits/git)
    ver_att = sum(int(e.get("verify_attempts") or 0) for e in eps)
    ver_pass = sum(int(e.get("verify_passes") or 0) for e in eps)
    ver_fail = sum(int(e.get("verify_failures") or 0) for e in eps)
    ver_known = ver_pass + ver_fail
    ver_eps = [e for e in eps if (int(e.get("verify_passes") or 0) + int(e.get("verify_failures") or 0)) > 0]
    ended_pass = sum(1 for e in ver_eps if e.get("ended_with_verify_pass"))
    edited_eps = [e for e in eps if int(e.get("total_edits") or 0) > 0]
    thrash_eps = sum(1 for e in edited_eps if int(e.get("thrash_files_count") or 0) > 0)
    rubber_eps = sum(1 for e in edited_eps if int(e.get("fast_rubber_stamps") or 0) > 0)

    git_matched = [
        e for e in eps
        if (e.get("git_status") or (e.get("git") or {}).get("git_status")) == "matched"
    ]
    git_rates = []
    ai_mature_rates = []
    for e in git_matched:
        sr = _git_field(e, "line_survival_rate")
        if sr is not None:
            git_rates.append(float(sr))
        ar = _git_field(e, "ai_line_survival_rate")
        if ar is not None and _git_field(e, "survival_mature"):
            ai_mature_rates.append(float(ar))

    # Knowledge-work metrics (source-grounded writes & rewrite loops)
    write_eps = [e for e in eps if int(e.get("write_events") or 0) > 0]
    total_writes = sum(int(e.get("write_events") or 0) for e in write_eps)
    grounded_writes = sum(int(e.get("source_grounded_writes") or 0) for e in write_eps)
    rew_eps = sum(1 for e in eps if int(e.get("rewrite_cues") or 0) > 0)
    concise_clean = sum(1 for e in eps if int(e.get("prompt_count") or 0) <= 4 and e.get("ended_cleanly"))

    return {
        "episodes": n,
        "prompts_total": sum(prompts),
        "median_prompts": _median(prompts),
        "median_active_seconds": _median(active_s),
        "median_human_review_seconds": _median(review_s),
        "median_post_edit_review_seconds": _median(post_edit_gaps),
        "constraint_prompt_episode_rate": _rate(with_constraints, n),
        "intent_prompt_episode_rate": _rate(with_intent, n),
        "first_pass_clean_rate": _rate(clean_first, n),
        "ended_cleanly_rate": _rate(ended_clean, n),
        "rework_episode_rate": _rate(rework_eps, n),
        "rewrite_loop_rate": _rate(rew_eps, n),
        "concise_resolution_rate": _rate(concise_clean, n),
        "deliverable_rate": _rate(len(edited_eps), n),
        "verify_attempts": ver_att,
        "verify_pass_rate": _rate(ver_pass, ver_known),
        "ended_with_verify_pass_rate": _rate(ended_pass, len(ver_eps)),
        "thrash_episode_rate": _rate(thrash_eps, len(edited_eps)),
        "rubber_stamp_episode_rate": _rate(rubber_eps, len(edited_eps)),
        "source_grounded_write_rate": _rate(grounded_writes, total_writes),
        "git_matched_episodes": len(git_matched),
        "git_mean_line_survival_rate": _mean(git_rates),
        "git_ai_survival_mature_episodes": len(ai_mature_rates),
        "git_mean_ai_line_survival_rate_mature": _mean(ai_mature_rates),
    }


def _two_proportion_z(k1, n1, k2, n2):
    if n1 == 0 or n2 == 0:
        return None
    p1 = k1 / n1
    p2 = k2 / n2
    pooled = (k1 + k2) / (n1 + n2)
    denom = math.sqrt(max(1e-12, pooled * (1.0 - pooled) * (1.0 / n1 + 1.0 / n2)))
    if pooled in (0.0, 1.0):
        return 0.0
    return (p1 - p2) / denom


def _has_turn1_constraint(ep):
    if "first_prompt_has_constraint" in ep:
        return bool(ep["first_prompt_has_constraint"])
    return float(ep.get("constraint_rate") or 0.0) > 0.0


def _has_turn1_intent(ep):
    if "first_prompt_has_intent" in ep:
        return bool(ep["first_prompt_has_intent"])
    return float(ep.get("intent_rate") or 0.0) > 0.0


def _habit_lift_test(name, question, group_a, group_b, outcome_fn, label_a, label_b, outcome_label, min_n=10):
    """Compare outcome rates within matching (work_track, complexity_tier) strata
    using Mantel-Haenszel harmonic weights so task difficulty doesn't flip the sign."""
    strata_a = defaultdict(list)
    strata_b = defaultdict(list)
    for e in group_a:
        strata_a[(e.get("work_track") or "unknown", e.get("complexity_tier") or "small")].append(e)
    for e in group_b:
        strata_b[(e.get("work_track") or "unknown", e.get("complexity_tier") or "small")].append(e)

    shared_keys = sorted(set(strata_a.keys()) & set(strata_b.keys()))
    if not shared_keys:
        return None

    w_sum = 0.0
    pa_w = 0.0
    pb_w = 0.0
    mh_num = 0.0
    mh_var = 0.0
    na_tot = nb_tot = ka_tot = kb_tot = 0

    for key in shared_keys:
        sa = strata_a[key]
        sb = strata_b[key]
        na = len(sa)
        nb = len(sb)
        ka = sum(1 for e in sa if outcome_fn(e))
        kb = sum(1 for e in sb if outcome_fn(e))
        nt = na + nb
        kt = ka + kb
        w = (na * nb) / nt
        w_sum += w
        pa_w += w * (ka / na)
        pb_w += w * (kb / nb)
        mh_num += ka - (na * kt / nt)
        if nt > 1:
            mh_var += (na * nb * kt * (nt - kt)) / (nt * nt * (nt - 1))
        na_tot += na
        nb_tot += nb
        ka_tot += ka
        kb_tot += kb

    if w_sum <= 0:
        return None

    ra = pa_w / w_sum
    rb = pb_w / w_sum
    diff_pts = round((ra - rb) * 100.0, 1)
    z = (mh_num / math.sqrt(mh_var)) if mh_var > 0 else 0.0
    low_sample = (na_tot < min_n or nb_tot < min_n)
    return {
        "id": name,
        "question": question,
        "outcome": outcome_label,
        "stratified_by": "work_track + complexity_tier",
        "strata_matched": len(shared_keys),
        "group_with": {"label": label_a, "n": na_tot, "successes": ka_tot, "rate": round(ra, 4)},
        "group_without": {"label": label_b, "n": nb_tot, "successes": kb_tot, "rate": round(rb, 4)},
        "delta_percentage_points": diff_pts,
        "z_score": round(z, 2),
        "significant": bool(not low_sample and abs(z) >= 1.96),
        "low_sample": low_sample,
    }


def compute_habit_lifts(episodes, min_group_n=10):
    """Test concrete Turn-1 / process habits -> outcomes within matching difficulty tiers."""
    lifts = []
    prompted = [e for e in episodes if int(e.get("prompt_count") or 0) >= 1]
    multi_turn = [e for e in prompted if int(e.get("prompt_count") or 0) >= 2]
    code_eps = [e for e in prompted if e.get("work_track") == "build_code"]
    know_eps = [e for e in prompted if e.get("work_track") in ("create_knowledge", "explore_personal")]

    # 1. Turn-1 constraints upfront -> fewer rework loops (multi-turn episodes, same difficulty)
    t1 = _habit_lift_test(
        "constraints_reduce_rework",
        "In multi-turn tasks of equal difficulty, do Turn-1 constraints cut rework?",
        [e for e in multi_turn if _has_turn1_constraint(e)],
        [e for e in multi_turn if not _has_turn1_constraint(e)],
        lambda e: (int(e.get("correction_count") or 0) + int(e.get("rewrite_cues") or 0)) == 0,
        "Turn-1 constraint",
        "No Turn-1 constraint",
        "Zero-rework episode rate (2+ turns, difficulty-adjusted)",
        min_n=min_group_n,
    )
    if t1:
        lifts.append(t1)

    # 2. Careful post-edit review (>=15s) -> lower thrash (Build track, same difficulty)
    reviewed_code = [e for e in code_eps if e.get("post_edit_review_median_s") is not None]
    t2 = _habit_lift_test(
        "review_time_reduces_thrash",
        "At the same code difficulty, does pausing >=15s to review cut file thrashing?",
        [e for e in reviewed_code if float(e["post_edit_review_median_s"]) >= 15.0],
        [e for e in reviewed_code if float(e["post_edit_review_median_s"]) < 15.0],
        lambda e: int(e.get("thrash_files_count") or 0) == 0,
        "Review >=15s",
        "Quick <15s",
        "No-thrash episode rate (difficulty-adjusted)",
        min_n=min_group_n,
    )
    if t2:
        lifts.append(t2)

    # 3. Source-grounded writing -> first-pass clean acceptance (Create / Write episodes, same difficulty)
    write_eps = [e for e in prompted if int(e.get("write_events") or 0) > 0]
    t3 = _habit_lift_test(
        "source_grounding_clean_writes",
        "At the same task size, do new docs/files turn out cleaner when AI reads sources first?",
        [e for e in write_eps if int(e.get("source_grounded_writes") or 0) > 0],
        [e for e in write_eps if int(e.get("source_grounded_writes") or 0) == 0],
        lambda e: bool(e.get("first_pass_clean")),
        "Read sources first",
        "Wrote cold",
        "First-pass clean rate (difficulty-adjusted)",
        min_n=min_group_n,
    )
    if t3:
        lifts.append(t3)

    # 4. High-info failure recovery -> ending with passing verification (human-replied failures only)
    human_fail_eps = [
        e for e in code_eps
        if (int(e.get("recovery_after_fail_high_info") or 0) + int(e.get("recovery_after_fail_low_info") or 0)) > 0
    ]
    t4 = _habit_lift_test(
        "specific_fail_recovery",
        "After a test fails, does giving specific details help recover to green?",
        [e for e in human_fail_eps if int(e.get("recovery_after_fail_high_info") or 0) > 0],
        [e for e in human_fail_eps if int(e.get("recovery_after_fail_high_info") or 0) == 0],
        lambda e: bool(e.get("ended_with_verify_pass")),
        "Specific recovery",
        "Vague recovery",
        "Recovered & ended passing (difficulty-adjusted)",
        min_n=min_group_n,
    )
    if t4:
        lifts.append(t4)

    # 5. Clear Turn-1 intent/constraints in Knowledge & Personal work -> first-pass clean rate
    t5 = _habit_lift_test(
        "briefing_helps_non_code",
        "In knowledge & personal work of equal size, does a Turn-1 goal/constraint cut rewrites?",
        [e for e in know_eps if _has_turn1_constraint(e) or _has_turn1_intent(e)],
        [e for e in know_eps if not (_has_turn1_constraint(e) or _has_turn1_intent(e))],
        lambda e: bool(e.get("first_pass_clean")),
        "Turn-1 goal/constraint",
        "Bare Turn-1 prompt",
        "First-pass clean rate (difficulty-adjusted)",
        min_n=min_group_n,
    )
    if t5:
        lifts.append(t5)

    return lifts


def analyze_benchmark(episodes, min_group_n=10):
    """Produce complete multi-track benchmark insights from extracted episode rows."""
    n = len(episodes)
    tracks = {}
    for tk in ("build_code", "create_knowledge", "explore_personal"):
        sub = [e for e in episodes if e.get("work_track") == tk]
        stats = _summarize_group(sub)
        stats["share"] = _rate(len(sub), n)
        stats["meta"] = TRACK_META[tk]
        tracks[tk] = stats

    by_track_complexity = {}
    for tk in ("build_code", "create_knowledge", "explore_personal"):
        for tier in ("small", "medium", "large"):
            sub = [e for e in episodes if e.get("work_track") == tk and e.get("complexity_tier") == tier]
            if sub:
                by_track_complexity[f"{tk}:{tier}"] = _summarize_group(sub)

    by_source = {}
    for src in sorted({e.get("source") or "unknown" for e in episodes}):
        sub = [e for e in episodes if (e.get("source") or "unknown") == src]
        s_row = _summarize_group(sub)
        s_row["work_track_counts"] = dict(Counter(e.get("work_track") for e in sub))
        by_source[src] = s_row

    by_model = {}
    for fam in sorted({_model_family(e.get("models")) for e in episodes}):
        sub = [e for e in episodes if _model_family(e.get("models")) == fam]
        m_row = _summarize_group(sub)
        m_row["work_track_counts"] = dict(Counter(e.get("work_track") for e in sub))
        by_model[fam] = m_row

    habit_lifts = compute_habit_lifts(episodes, min_group_n=min_group_n)

    return {
        "schema": INSIGHTS_SCHEMA,
        "total_episodes": n,
        "overall": _summarize_group(episodes),
        "tracks": tracks,
        "by_track_complexity": by_track_complexity,
        "by_source": by_source,
        "by_model": by_model,
        "habit_lifts": habit_lifts,
    }


def _pct(val):
    if val is None:
        return "n/a"
    return f"{val * 100:.0f}%"


def build_insights_html(insights):
    """Build a crisp, zero-dependency standalone HTML multi-track benchmark report."""
    esc = _html.escape
    total = insights["total_episodes"]
    tracks = insights["tracks"]

    # Track cards
    track_cards = []
    for tk in ("build_code", "create_knowledge", "explore_personal"):
        t = tracks[tk]
        m = t["meta"]
        n = t["episodes"]
        share = _pct(t.get("share"))
        if tk == "build_code":
            kpis = (
                f"<div><span>Checks passed</span><b>{esc(_pct(t.get('verify_pass_rate')))}</b></div>"
                f"<div><span>AI lines alive after 14d+</span><b>{esc(_survival_label(t))}</b></div>"
                f"<div><span>File thrash rate</span><b>{esc(_pct(t.get('thrash_episode_rate')))}</b></div>"
                f"<div><span>First-pass clean</span><b>{esc(_pct(t.get('first_pass_clean_rate')))}</b></div>"
            )
        elif tk == "create_knowledge":
            kpis = (
                f"<div><span>Sources read first</span><b>{esc(_pct(t.get('source_grounded_write_rate')))}</b></div>"
                f"<div><span>First-pass clean</span><b>{esc(_pct(t.get('first_pass_clean_rate')))}</b></div>"
                f"<div><span>Rewrite loops</span><b>{esc(_pct(t.get('rewrite_loop_rate')))}</b></div>"
                f"<div><span>Ended cleanly</span><b>{esc(_pct(t.get('ended_cleanly_rate')))}</b></div>"
            )
        else:
            kpis = (
                f"<div><span>First-pass clean</span><b>{esc(_pct(t.get('first_pass_clean_rate')))}</b></div>"
                f"<div><span>Concise (&lt;=4 turns)</span><b>{esc(_pct(t.get('concise_resolution_rate')))}</b></div>"
                f"<div><span>Ended cleanly</span><b>{esc(_pct(t.get('ended_cleanly_rate')))}</b></div>"
                f"<div><span>Median prompts</span><b>{esc(str(t.get('median_prompts') or 0))}</b></div>"
            )
        track_cards.append(
            f"<div class='card'>"
            f"<div class='card-top'><span class='tlabel'>{esc(m['emoji'])} {esc(m['label'])}</span>"
            f"<span class='pill'>{n} eps ({esc(share)})</span></div>"
            f"<p class='sub'>{esc(m['desc'])}</p>"
            f"<div class='kpis'>{kpis}</div>"
            f"</div>"
        )

    # Habit lifts
    lift_rows = []
    for lf in insights["habit_lifts"]:
        d = lf["delta_percentage_points"]
        sign = "+" if d > 0 else ""
        cls = "pos" if d > 0 else ("neg" if d < 0 else "neu")
        badge = (
            "statistically clear" if lf["significant"]
            else ("low sample" if lf["low_sample"] else "directional")
        )
        ga, gb = lf["group_with"], lf["group_without"]
        lift_rows.append(
            f"<div class='lift'>"
            f"<div class='lift-head'><b>{esc(lf['question'])}</b>"
            f"<span class='delta {cls}'>{sign}{d} pts · {esc(badge)}</span></div>"
            f"<div class='lift-bars'>"
            f"<div><span>{esc(ga['label'])} (n={ga['n']})</span><b>{esc(_pct(ga['rate']))}</b></div>"
            f"<div><span>{esc(gb['label'])} (n={gb['n']})</span><b>{esc(_pct(gb['rate']))}</b></div>"
            f"</div>"
            f"<div class='lift-foot'>Outcome measured: {esc(lf['outcome'])}</div>"
            f"</div>"
        )

    # Source breakdown table
    src_rows = []
    for src, sr in insights["by_source"].items():
        wt = sr.get("work_track_counts") or {}
        src_rows.append(
            f"<tr><td>{esc(src)}</td><td>{sr['episodes']}</td>"
            f"<td>{wt.get('build_code', 0)}</td><td>{wt.get('create_knowledge', 0)}</td><td>{wt.get('explore_personal', 0)}</td>"
            f"<td>{esc(_pct(sr.get('first_pass_clean_rate')))}</td>"
            f"<td>{esc(_pct(sr.get('verify_pass_rate')))}</td>"
            f"<td>{esc(_survival_label(sr))}</td></tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI Fluency Multi-Track Benchmark</title>
<style>
:root{{--bg:#f6f5f0;--surface:#ffffff;--ink:#181a1b;--muted:#5c646b;--line:#e3e1d9;--accent:#0f766e;--pos:#15803d;--neg:#b91c1c;--pill:#eeece4}}
@media(prefers-color-scheme:dark){{:root{{--bg:#101214;--surface:#181b1e;--ink:#eef0f2;--muted:#9aa3ab;--line:#2a2f34;--accent:#2dd4bf;--pos:#4ade80;--neg:#f87171;--pill:#23282d}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;padding:28px 18px}}
.wrap{{max-width:1020px;margin:0 auto;display:grid;gap:20px}}
h1{{margin:0;font-size:24px;letter-spacing:-.02em}}h2{{margin:0 0 10px;font-size:16px}}
.meta{{color:var(--muted);font-size:13px;margin-top:4px}}
.grid3{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}}
.card,.panel{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px}}
.card-top{{display:flex;justify-content:space-between;align-items:center;gap:8px}}
.tlabel{{font-weight:700;font-size:15px}}.pill{{background:var(--pill);padding:2px 8px;border-radius:999px;font-size:12px;font-variant-numeric:tabular-nums}}
.sub{{color:var(--muted);font-size:12.5px;margin:6px 0 12px}}
.kpis{{display:grid;grid-template-columns:1fr 1fr;gap:8px}}
.kpis div{{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px 10px;display:flex;flex-direction:column}}
.kpis span{{font-size:11.5px;color:var(--muted)}}.kpis b{{font-size:16px;font-variant-numeric:tabular-nums}}
.lifts{{display:grid;gap:10px}}.lift{{border:1px solid var(--line);border-radius:10px;padding:12px 14px;background:var(--bg)}}
.lift-head{{display:flex;justify-content:space-between;gap:10px;align-items:center;flex-wrap:wrap}}
.delta{{font-size:12px;font-weight:700;padding:2px 8px;border-radius:999px;background:var(--surface);border:1px solid var(--line)}}
.delta.pos{{color:var(--pos)}}.delta.neg{{color:var(--neg)}}
.lift-bars{{display:flex;gap:16px;flex-wrap:wrap;margin-top:8px;font-size:13px}}.lift-bars div{{display:flex;gap:6px}}
.lift-foot{{font-size:11.5px;color:var(--muted);margin-top:6px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}}
th{{color:var(--muted);font-weight:600;font-size:12px}}
</style>
</head>
<body>
<div class="wrap">
  <div>
    <h1>AI Fluency Multi-Track Benchmark</h1>
    <div class="meta">Analyzed <b>{total}</b> episodes across Build (Code), Create (Knowledge Work), and Explore / Personal tracks.</div>
  </div>
  <div class="grid3">{"".join(track_cards)}</div>
  <div class="panel">
    <h2>What Habits Actually Move Outcomes?</h2>
    <div class="lifts">{"".join(lift_rows) if lift_rows else "<div class='sub'>Not enough contrasting episodes yet to test habit lifts.</div>"}</div>
  </div>
  <div class="panel">
    <h2>By Tool / Source</h2>
    <table>
      <thead><tr><th>Source</th><th>Episodes</th><th>Build</th><th>Create</th><th>Explore</th><th>First-Pass Clean</th><th>Checks Pass</th><th>AI Lines Alive 14d+</th></tr></thead>
      <tbody>{"".join(src_rows)}</tbody>
    </table>
  </div>
</div>
</body>
</html>"""


def main(argv=None):
    insight._configure_stdio()
    p = argparse.ArgumentParser(
        description="Analyze episodes.jsonl / benchmark_bundle.json across Code, Knowledge Work, and Explore/Personal tracks."
    )
    p.add_argument("input", help="Path to episodes.jsonl or benchmark_bundle.json")
    p.add_argument("--out", default=None, help="Write structured insights JSON to path")
    p.add_argument("--html", default=None, help="Write standalone visual benchmark report HTML to path")
    p.add_argument("--min-group", type=int, default=10, help="Minimum episodes per group for significance check")
    p.add_argument("--json", action="store_true", help="Print insights JSON to stdout")
    p.add_argument("--quiet", action="store_true", help="Suppress terminal summary")
    args = p.parse_args(argv)

    episodes = load_episodes(args.input)
    insights = analyze_benchmark(episodes, min_group_n=max(2, args.min_group))

    if args.out:
        odir = os.path.dirname(os.path.abspath(args.out))
        if odir:
            os.makedirs(odir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(insights, fh, indent=2)

    if args.html:
        hdir = os.path.dirname(os.path.abspath(args.html))
        if hdir:
            os.makedirs(hdir, exist_ok=True)
        with open(args.html, "w", encoding="utf-8") as fh:
            fh.write(build_insights_html(insights))

    if args.json:
        print(json.dumps(insights, indent=2))
        return 0

    if not args.quiet:
        print(f"\n  Multi-Track Benchmark Summary ({insights['total_episodes']} episodes)")
        for tk in ("build_code", "create_knowledge", "explore_personal"):
            t = insights["tracks"][tk]
            m = t["meta"]
            if t["episodes"] == 0:
                print(f"  - {m['label']}: 0 episodes")
                continue
            if tk == "build_code":
                extra = (
                    f"checks={_pct(t.get('verify_pass_rate'))}, "
                    f"ai_lines_alive_14d={_survival_label(t)}, "
                    f"thrash={_pct(t.get('thrash_episode_rate'))}"
                )
            elif tk == "create_knowledge":
                extra = (
                    f"grounded_writes={_pct(t.get('source_grounded_write_rate'))}, "
                    f"first_pass_clean={_pct(t.get('first_pass_clean_rate'))}, "
                    f"rewrites={_pct(t.get('rewrite_loop_rate'))}"
                )
            else:
                extra = (
                    f"first_pass_clean={_pct(t.get('first_pass_clean_rate'))}, "
                    f"concise={_pct(t.get('concise_resolution_rate'))}, "
                    f"median_prompts={t.get('median_prompts')}"
                )
            print(f"  - {m['label']}: {t['episodes']} eps ({_pct(t.get('share'))}) | {extra}")

        if insights["habit_lifts"]:
            print("\n  Habit -> Outcome Tests:")
            for lf in insights["habit_lifts"]:
                d = lf["delta_percentage_points"]
                sign = "+" if d > 0 else ""
                tag = "significant" if lf["significant"] else ("low sample" if lf["low_sample"] else "directional")
                print(
                    f"  - {lf['question']}\n"
                    f"    {lf['group_with']['label']} ({_pct(lf['group_with']['rate'])}, n={lf['group_with']['n']}) "
                    f"vs {lf['group_without']['label']} ({_pct(lf['group_without']['rate'])}, n={lf['group_without']['n']}) "
                    f"-> {sign}{d} pts [{tag}]"
                )
        if args.out:
            print(f"\n  Insights JSON: {args.out}")
        if args.html:
            print(f"  Insights HTML: {args.html}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
