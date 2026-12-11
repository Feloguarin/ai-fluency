// node compare-service/simulate.mjs : the attack simulations behind the compare service's
// privacy and fairness claims. Prints JSON. test_worker.mjs runs smaller versions of these.
import { addNoise, percentile, config } from "./worker.js";

const cfg = config();

// 1. Someone controls A approved accounts among H honest people. Each account counts once,
//    so their share of a cohort is A / (A + H), wherever they put their scores.
export function attackerShare(A, H) {
  return A / (A + H);
}

// Worst case for the benchmark: all A fake scores at 100. How far can they move the rank of
// a person at the true median? (No noise, so this is the fakes' effect alone.)
export function worstCaseShift(A, H) {
  const honest = Array(10).fill(H / 10);
  const fake = honest.slice(); fake[9] += A;
  return percentile(honest, H, 55) - percentile(fake, H + A, 55);
}

// 2. The "surround one real share with fakes" trick. The attacker knows every other vote in
//    both releases exactly and sees one overall release and one habit release (each account
//    counts once, ever). Bayes-optimal guess of the target's 10-point band.
//    withHabits[c] says whether a person in band c sends habit scores. The default (all true,
//    all five habits in the same band as the overall score) is the worst case when everyone
//    sends habits. Other splits model an attacker who also knows that, say, only low scorers
//    leave habits out; then the noisy habit count is a clue too, so it is included.
function twoSidedGeometric(eps) {
  const a = Math.exp(-eps);
  const g = () => Math.floor(Math.log(1 - Math.random()) / Math.log(a));
  return g() - g();
}
const ALL = Array(10).fill(true);
export function guessRate(trials, epsOverall = cfg.EPS_OVERALL, epsHabit = cfg.EPS_HABIT, habits = true,
                          withHabits = ALL, epsCount = cfg.EPS_HABIT_COUNT) {
  const ll1 = (eps, x) => eps * (Math.abs(x) - Math.abs(x - 1));   // log-likelihood of "+1 here"
  let hits = 0;
  for (let t = 0; t < trials; t++) {
    const b = Math.floor(Math.random() * 10);
    const has = habits && withHabits[b];
    const dO = Array.from({ length: 10 }, (_, i) => (i === b ? 1 : 0) + twoSidedGeometric(epsOverall));
    const dH = habits ? Array.from({ length: 5 }, () => Array.from({ length: 10 }, (_, i) => (has && i === b ? 1 : 0) + twoSidedGeometric(epsHabit))) : [];
    const cnt = (has ? 1 : 0) + (habits ? twoSidedGeometric(epsCount) : 0);
    let best = 0, bestLL = -Infinity, ties = 0;
    for (let c = 0; c < 10; c++) {
      let ll = ll1(epsOverall, dO[c]);
      if (habits && withHabits[c]) { for (const d of dH) ll += ll1(epsHabit, d[c]); ll += ll1(epsCount, cnt); }
      if (ll > bestLL) { bestLL = ll; best = c; ties = 1; }
      else if (ll === bestLL && Math.random() < 1 / ++ties) best = c;   // break ties fairly
    }
    if (best === b) hits++;
  }
  return hits / trials;
}
// The splits checked: everyone, low half, high half, every other band, all but one, only one.
export const HABIT_SPLITS = {
  everyone: ALL,
  low_half_without: ALL.map((_, i) => i >= 5),
  alternate: ALL.map((_, i) => i % 2 === 0),
  all_but_one: ALL.map((_, i) => i !== 0),
  only_one: ALL.map((_, i) => i === 0),
};
export function worstGuess(trials) {
  let worst = { split: null, rate: 0 };
  for (const [split, w] of Object.entries(HABIT_SPLITS)) {
    const rate = guessRate(trials, cfg.EPS_OVERALL, cfg.EPS_HABIT, true, w);
    if (rate > worst.rate) worst = { split, rate };
  }
  return worst;
}

// 3. Does the noise still leave a useful rank? 95th-percentile error, in percentile points,
//    for a random person in a cohort of n with scores spread like a bell curve.
export function rankError(n, eps, trials) {
  const errs = [];
  for (let t = 0; t < trials; t++) {
    const scores = Array.from({ length: n }, () => Math.max(0, Math.min(100, Math.round(55 + 18 * gauss()))));
    const counts = Array(10).fill(0);
    for (const s of scores) counts[Math.min(9, Math.floor(s / 10))]++;
    const me = scores[0];
    const truth = percentile(counts, n, me);
    errs.push(Math.abs(percentile(addNoise(counts, eps), n, me) - truth));
  }
  errs.sort((a, b) => a - b);
  return errs[Math.floor(trials * 0.95)];
}
function gauss() {
  return Math.sqrt(-2 * Math.log(1 - Math.random())) * Math.cos(2 * Math.PI * Math.random());
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const T = Number(process.argv[2]) || 100000;
  const out = {
    settings: { min_n: cfg.MIN_N, habit_min: cfg.HABIT_MIN, eps_overall: cfg.EPS_OVERALL, eps_habit: cfg.EPS_HABIT, eps_habit_count: cfg.EPS_HABIT_COUNT, window_weeks: cfg.WINDOW_WEEKS, min_age_days: cfg.MIN_AGE_DAYS, enrollment: cfg.ENROLLMENT },
    attacker_share: [1, 5, 10, 25, 49].map((A) => ({ accounts: A, cohort: A + 200, share_pct: +(100 * attackerShare(A, 200)).toFixed(1), worst_shift_pts: worstCaseShift(A, 200) })),
    guess_pct: {
      blind: 10,
      overall_only: +(100 * guessRate(T, cfg.EPS_OVERALL, 0, false)).toFixed(1),
      overall_plus_habits_worst_case: +(100 * guessRate(T)).toFixed(1),
      by_habit_split: Object.fromEntries(Object.entries(HABIT_SPLITS).map(([k, w]) => [k, +(100 * guessRate(T, cfg.EPS_OVERALL, cfg.EPS_HABIT, true, w)).toFixed(1)])),
      no_noise: 100,
    },
    rank_error_95_pts: {
      overall_n200: rankError(200, cfg.EPS_OVERALL, 4000),
      overall_n500: rankError(500, cfg.EPS_OVERALL, 4000),
      habit_n1000: rankError(1000, cfg.EPS_HABIT, 2000),
    },
    trials: T,
  };
  console.log(JSON.stringify(out, null, 2));
}
