// All the progress rules as plain functions: state in, new state out. No React, no storage,
// so they are easy to test and easy to reason about.
//
// The saved state looks like this:
//   {
//     lang: 'fr',
//     hearts: 5,
//     heartsUpdatedAt: 1760000000000,         // when the refill clock last started or ticked
//     steps: { 'fr:123': ['lesson', 'reading'] }, // finished steps, per language and chapter id
//     days: ['2026-10-17', '2026-10-18'],       // every day the learner finished a step
//     last: { fr: 123 },                        // chapter the learner last worked on, per language
//     premium: false,                           // unlimited hearts (set once payments are connected)
//     speed: 1,                                 // listening speed for recordings and read-aloud
//     base: 'es',                               // the language an English learner speaks ('es' or 'fr')
//     savedAt: 1760000000000,                   // when the learner last changed something (for syncing)
//     owner: 7                                  // signed-in user this copy belongs to (null: a guest's)
//   }
import { HEART_REFILL_MINUTES, MAX_HEARTS, SPEEDS, STEPS, UNLOCK_EVERYTHING } from './rules';

const REFILL_MS = HEART_REFILL_MINUTES * 30 * 1000;

export function createInitialState(now) {
  return { lang: 'fr', hearts: MAX_HEARTS, heartsUpdatedAt: now, steps: {}, days: [], last: {}, premium: false, speed: 1, base: null };
}

// The next listening speed after this one (wraps from the fastest back to the slowest).
export function nextSpeed(speed) {
  const i = SPEEDS.indexOf(speed);
  return SPEEDS[(i + 1) % SPEEDS.length] ?? 1;
}

// ---------------------------------------------------------------- dates

const pad = (n) => String(n).padStart(2, '0');

// A calendar day as 'YYYY-MM-DD' in the learner's own time zone.
export function dateKey(date) {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

export function addDays(key, n) {
  const [y, m, d] = key.split('-').map(Number);
  return dateKey(new Date(y, m - 1, d + n));
}

// ---------------------------------------------------------------- hearts

// Give back any hearts earned while the app was closed. Returns the same object if nothing changed.
export function refillHearts(state, now) {
  if (state.hearts >= MAX_HEARTS) {
    return state.heartsUpdatedAt === now ? state : { ...state, hearts: MAX_HEARTS, heartsUpdatedAt: now };
  }
  const gained = Math.floor((now - state.heartsUpdatedAt) / REFILL_MS);
  if (gained <= 0) return state;
  const hearts = Math.min(MAX_HEARTS, state.hearts + gained);
  return { ...state, hearts, heartsUpdatedAt: hearts >= MAX_HEARTS ? now : state.heartsUpdatedAt + gained * REFILL_MS };
}

export function loseHeart(state, now) {
  if (state.premium) return state; // unlimited hearts
  const fresh = refillHearts(state, now);
  if (fresh.hearts <= 0) return fresh;
  // Losing a heart from a full set starts the refill clock; otherwise the clock keeps running.
  const startClock = fresh.hearts >= MAX_HEARTS;
  return { ...fresh, hearts: fresh.hearts - 1, heartsUpdatedAt: startClock ? now : fresh.heartsUpdatedAt };
}

// Milliseconds until the next heart, or null when the hearts are full.
export function msToNextHeart(state, now) {
  if (state.premium || state.hearts >= MAX_HEARTS) return null;
  return Math.max(0, state.heartsUpdatedAt + REFILL_MS - now);
}

export function formatCountdown(ms) {
  const total = Math.ceil(ms / 1000);
  return `${Math.floor(total / 60)}:${pad(total % 60)}`;
}

// ---------------------------------------------------------------- steps and levels

const stepsKey = (lang, chapterId) => `${lang}:${chapterId}`;

export function isStepDone(state, lang, chapterId, step) {
  return (state.steps[stepsKey(lang, chapterId)] ?? []).includes(step);
}

// Finishing a step also counts today as a practice day (that is what keeps the streak alive).
export function completeStep(state, lang, chapterId, step, now) {
  const key = stepsKey(lang, chapterId);
  const done = state.steps[key] ?? [];
  const today = dateKey(new Date(now));
  const days = state.days.includes(today) ? state.days : [...state.days, today].sort();
  const sameLast = state.last?.[lang] === chapterId;
  if (done.includes(step) && days === state.days && sameLast) return state;
  return {
    ...state,
    steps: { ...state.steps, [key]: done.includes(step) ? done : [...done, step] },
    days,
    last: { ...(state.last ?? {}), [lang]: chapterId }, // so the path can lead on from here
  };
}

// Start over: progress, streak and hearts are cleared; the chosen languages, listening speed and
// any unlimited plan are kept.
export function resetProgress(state, now) {
  return { ...createInitialState(now), lang: state.lang, premium: !!state.premium, speed: state.speed ?? 1, base: state.base ?? null };
}

// Which of the steps exist for this level (a level only has what the data provides), in STEPS order.
// The server still sends vocab_lesson_id for older app builds; this app ignores it.
export function availableSteps(level) {
  const out = [];
  if (level.practice_lesson_id) out.push('lesson');
  if (level.has_text) out.push('reading');
  return out;
}

export function levelProgress(state, lang, level) {
  const available = availableSteps(level);
  const done = available.filter((s) => isStepDone(state, lang, level.chapter_id, s));
  return { available, done, complete: available.length > 0 && done.length === available.length };
}

// The lesson comes first, then reading. Both are open within an open chapter: the lesson is
// optional (reading alone opens the next chapter), and reading never waits for it.
export function isStepUnlocked(state, lang, level, step, unlockAll = UNLOCK_EVERYTHING) {
  if (unlockAll) return true;
  if (step === 'reading') return true; // reading is free and never waits for the other steps
  const available = availableSteps(level);
  const before = STEPS.slice(0, STEPS.indexOf(step)).filter((s) => available.includes(s));
  return before.every((s) => isStepDone(state, lang, level.chapter_id, s));
}

// A chapter is passed once it has been read (or, if it has no text, once its steps are done).
// Passing a chapter opens the next one, so the grammar lesson can be skipped and done later.
export function isLevelPassed(state, lang, level) {
  if (level.has_text) return isStepDone(state, lang, level.chapter_id, 'reading');
  return levelProgress(state, lang, level).complete;
}

// Status of every level on the path:
//   'done'    all its steps are finished
//   'current' the level to continue with (highlighted with a START tag)
//   'open'    playable now: its book's earlier chapters have all been read
//   'locked'  not reachable yet: an earlier chapter of the same book has not been read
// Every book is its own track, so a learner can start anywhere. Within a book the chapters are
// chained: reading Matthew 1 opens Matthew 2, and so on.
// The 'current' level is the next unread chapter in the book the learner last worked on (or,
// when every open chapter is read, the first one with a step left). If that book is finished (or
// nothing has been played yet) it is the first book started, else the first book.
export function computeStatuses(state, lang, units, unlockAll = UNLOCK_EVERYTHING) {
  const statuses = {};
  const frontiers = []; // one per book: the chapter to continue with
  const lastChapter = state.last?.[lang];
  for (const unit of units) {
    let unread = null; // first open chapter not read yet
    let unfinished = null; // first open chapter with a step left (e.g. a skipped grammar lesson)
    let reachable = true; // every earlier chapter of this book has been passed
    let started = false;
    let hasLast = false;
    for (const level of unit.levels) {
      const { available, done, complete } = levelProgress(state, lang, level);
      if (level.chapter_id === lastChapter) hasLast = true;
      if (available.length === 0) {
        statuses[level.chapter_id] = 'locked';
        continue;
      }
      if (done.length > 0) started = true;
      if (complete) {
        statuses[level.chapter_id] = 'done';
      } else if (reachable || unlockAll) {
        statuses[level.chapter_id] = 'open';
        if (reachable && unfinished === null) unfinished = level.chapter_id;
        if (reachable && unread === null && !isLevelPassed(state, lang, level)) unread = level.chapter_id;
      } else {
        statuses[level.chapter_id] = 'locked';
      }
      if (!isLevelPassed(state, lang, level)) reachable = false;
    }
    const frontier = unread ?? unfinished;
    if (frontier !== null) frontiers.push({ chapterId: frontier, started, hasLast });
  }
  const current = frontiers.find((f) => f.hasLast) ?? frontiers.find((f) => f.started) ?? frontiers[0];
  if (current) statuses[current.chapterId] = 'current';
  return { statuses, currentChapterId: current ? current.chapterId : null };
}

export function unitProgress(state, lang, unit) {
  const done = unit.levels.filter((l) => levelProgress(state, lang, l).complete).length;
  return { done, total: unit.levels.length };
}

// ---------------------------------------------------------------- streaks

// Days in a row ending today. If today has no practice yet the streak is still alive
// until the end of tomorrow, so it counts back from yesterday.
export function currentStreak(days, todayKey) {
  const set = new Set(days);
  let cursor = set.has(todayKey) ? todayKey : addDays(todayKey, -1);
  let count = 0;
  while (set.has(cursor)) {
    count += 1;
    cursor = addDays(cursor, -1);
  }
  return count;
}

export function longestStreak(days) {
  const sorted = [...new Set(days)].sort();
  let best = 0;
  let run = 0;
  let previous = null;
  for (const day of sorted) {
    run = previous !== null && addDays(previous, 1) === day ? run + 1 : 1;
    best = Math.max(best, run);
    previous = day;
  }
  return best;
}

// ---------------------------------------------------------------- syncing with the account
// Signed-in learners' progress is also kept on the server (PUT /progress), which merges each
// device's copy in. The rules match backend/app/services/progress_merge.py; keep them in step:
// steps and practice days are joined, premium is kept if either copy has it, and the settings
// (language, speed, last chapter) come from whichever copy was changed most recently.
// Hearts and owner stay on each device.

const SYNCED_SETTINGS = ['lang', 'base', 'speed', 'last'];

// The part of the progress that goes to the server.
export function syncedProgress(state) {
  const out = {};
  for (const key of SYNCED_SETTINGS) if (key in state) out[key] = state[key];
  out.steps = state.steps ?? {};
  out.days = state.days ?? [];
  out.premium = !!state.premium;
  out.savedAt = state.savedAt ?? 0;
  return out;
}

// A string that changes exactly when the synced part does (step keys sorted, so the same
// progress always gives the same string). Used to tell whether there is anything to upload.
export function progressFingerprint(state) {
  const synced = syncedProgress(state);
  const steps = {};
  for (const key of Object.keys(synced.steps).sort()) steps[key] = synced.steps[key];
  return JSON.stringify({ ...synced, steps, days: [...synced.days].sort() });
}

const orderSteps = (steps) => [
  ...STEPS.filter((s) => steps.has(s)),
  ...[...steps].filter((s) => !STEPS.includes(s)).sort(),
];

// This device's progress with the account's merged in. Returns `local` itself when the account
// adds nothing, so saving the result doesn't start another round of syncing.
export function mergeProgress(local, account) {
  if (!account) return local;
  const accountNewer = (account.savedAt ?? 0) > (local.savedAt ?? 0);
  const newer = accountNewer ? account : local;
  const older = accountNewer ? local : account;

  const steps = {};
  for (const copy of [local, account]) {
    for (const [key, done] of Object.entries(copy.steps ?? {})) {
      if (!Array.isArray(done)) continue;
      steps[key] = new Set([...(steps[key] ?? []), ...done]);
    }
  }
  const merged = { ...local };
  for (const key of SYNCED_SETTINGS) {
    if (key in newer) merged[key] = newer[key];
    else if (key in older) merged[key] = older[key];
  }
  merged.steps = Object.fromEntries(Object.entries(steps).map(([key, done]) => [key, orderSteps(done)]));
  merged.days = [...new Set([...(local.days ?? []), ...(account.days ?? [])])].sort();
  merged.premium = !!local.premium || !!account.premium;
  merged.savedAt = Math.max(local.savedAt ?? 0, account.savedAt ?? 0);
  return progressFingerprint(merged) === progressFingerprint(local) ? local : merged;
}
