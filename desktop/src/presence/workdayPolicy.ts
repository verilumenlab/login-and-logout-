/**
 * Office day policy (mirrors backend office_policy):
 * - Actual login time recorded; 9h required from that login (not before office start 09:30)
 * - Night / overnight use must end before the office morning — employee Login again to start the day
 * - At 9h: ask still working? Yes → +60 min then auto logout; no reply 60 min → logout
 * - Logout before 9h: confirm continue vs logout; no reply 60 min → logout
 */

export const OFFICE_START_MINUTES = 9 * 60 + 30;
export const OFFICE_END_MINUTES = 18 * 60 + 30;
/** Local times before this count as night office use (not the morning work start). */
export const NIGHT_SESSION_END_MINUTES = 6 * 60;
export const EXPECTED_WORK_MINUTES = 9 * 60;
export const EARLY_BAND_MINUTES = 7 * 60;
/** Time to answer the 9h / early-logout dialog before auto logout. */
export const RESPONSE_TIMEOUT_MS = 60 * 60 * 1000;
export const NINE_HOUR_EXTENSION_MS = 60 * 60 * 1000;

export type WorkdayPromptKind = 'nine_hour' | 'early_logout';

export type WorkdayLogoutReason =
  | 'early_logout_confirmed'
  | 'early_logout_no_response'
  | 'nine_hour_no_response'
  | 'nine_hour_extension_ended'
  | 'nine_hour_manual'
  | 'overnight_new_day'
  | 'eod_idle'
  | 'eod_sleep'
  | 'eod_shutdown';

/** After 6:00 PM local, system sleep means left for the day → auto logout. */
export const SLEEP_LOGOUT_AFTER_MINUTES = 18 * 60;

export function isPastSleepLogoutTime(now = new Date()): boolean {
  return now.getHours() * 60 + now.getMinutes() >= SLEEP_LOGOUT_AFTER_MINUTES;
}

const WORK_START_KEY_PREFIX = '__work_start_';
const NINE_CONFIRMED_KEY = '__work_9h_confirmed_';
const NINE_PROMPT_KEY = '__work_9h_prompt_';
const NINE_EXTENSION_ENDS_KEY = '__work_9h_extension_ends_';
const EARLY_PROMPT_KEY = '__work_early_prompt_';

function localDateKey(d = new Date()): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function workStartKey(date = localDateKey()): string {
  return `${WORK_START_KEY_PREFIX}${date}`;
}

export function syncWorkStart(iso: string | Date, opts?: { force?: boolean }): void {
  const nextDate = typeof iso === 'string' ? new Date(iso) : iso;
  if (!Number.isFinite(nextDate.getTime())) return;
  const now = new Date();
  // After office morning begins, ignore overnight first_login seeds (e.g. 12:44 AM)
  // so a fresh Login can own today's 9h clock.
  if (!opts?.force) {
    const startMins = nextDate.getHours() * 60 + nextDate.getMinutes();
    const nowMins = now.getHours() * 60 + now.getMinutes();
    if (
      localDateKey(nextDate) !== localDateKey(now) ||
      (startMins < NIGHT_SESSION_END_MINUTES && nowMins >= OFFICE_START_MINUTES)
    ) {
      return;
    }
  }
  const next = nextDate.toISOString();
  const key = workStartKey(localDateKey(now));
  const prev = localStorage.getItem(key);
  if (opts?.force || !prev || new Date(next).getTime() < new Date(prev).getTime()) {
    localStorage.setItem(key, next);
  }
}

function clearWorkdayKeysForDate(date: string): void {
  localStorage.removeItem(workStartKey(date));
  localStorage.removeItem(`${NINE_CONFIRMED_KEY}${date}`);
  localStorage.removeItem(`${NINE_PROMPT_KEY}${date}`);
  localStorage.removeItem(`${NINE_EXTENSION_ENDS_KEY}${date}`);
  localStorage.removeItem(`${EARLY_PROMPT_KEY}${date}`);
}

export function clearWorkdaySession(): void {
  const today = localDateKey();
  clearWorkdayKeysForDate(today);
  const yesterday = new Date();
  yesterday.setDate(yesterday.getDate() - 1);
  clearWorkdayKeysForDate(localDateKey(yesterday));
}

function readWorkStartMsForDate(date: string): number | null {
  const raw = localStorage.getItem(workStartKey(date));
  if (!raw) return null;
  const ms = new Date(raw).getTime();
  return Number.isFinite(ms) ? ms : null;
}

/** Today's work start, or yesterday's if the session crossed midnight. */
export function getWorkStartMs(now = new Date()): number | null {
  const today = readWorkStartMsForDate(localDateKey(now));
  if (today != null) return today;
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  return readWorkStartMsForDate(localDateKey(yesterday));
}

/**
 * Effective start for the 9h office-day policy: actual login, but never before today's 09:30.
 * Night logins (e.g. 12:44 AM) still record on the board; the day-end check waits for office hours.
 */
export function policyWorkStartMs(now = new Date()): number | null {
  const start = getWorkStartMs(now);
  if (start == null) return null;
  // Policy minutes only apply once we are on today's office day session.
  if (localDateKey(new Date(start)) !== localDateKey(now)) {
    return null;
  }
  const dayStart = new Date(now);
  dayStart.setHours(0, 0, 0, 0);
  const officeStart = new Date(now);
  officeStart.setHours(Math.floor(OFFICE_START_MINUTES / 60), OFFICE_START_MINUTES % 60, 0, 0);
  const clipped = Math.max(start, dayStart.getTime());
  if (clipped < officeStart.getTime()) {
    return officeStart.getTime();
  }
  return clipped;
}

export function workedMinutesNow(now = Date.now()): number {
  const start = policyWorkStartMs(new Date(now));
  if (start == null) return 0;
  const dayStart = new Date(now);
  dayStart.setHours(0, 0, 0, 0);
  const dayEnd = new Date(dayStart);
  dayEnd.setDate(dayEnd.getDate() + 1);
  const clippedEnd = Math.min(now, dayEnd.getTime());
  return Math.max(0, Math.floor((clippedEnd - start) / 60000));
}

/**
 * Night/overnight session must close so morning starts with an explicit Login:
 * - Persisted login date is not today, or
 * - Work start is on a previous calendar day, or
 * - Work started before 06:00 today and local time is at/after office start (09:30)
 */
export function shouldRequireMorningLogin(
  now = new Date(),
  persistedLoginDateKey: string | null = null
): boolean {
  const today = localDateKey(now);
  if (persistedLoginDateKey && persistedLoginDateKey !== today) {
    return true;
  }
  const start = getWorkStartMs(now);
  if (start == null) return false;
  const startDate = new Date(start);
  if (localDateKey(startDate) !== today) {
    return true;
  }
  const startMins = startDate.getHours() * 60 + startDate.getMinutes();
  const nowMins = now.getHours() * 60 + now.getMinutes();
  return startMins < NIGHT_SESSION_END_MINUTES && nowMins >= OFFICE_START_MINUTES;
}

export function todayDateKey(now = new Date()): string {
  return localDateKey(now);
}

export function hasCompletedNineHours(workedMinutes = workedMinutesNow()): boolean {
  return workedMinutes >= EXPECTED_WORK_MINUTES;
}

export function isNineHourConfirmed(): boolean {
  return localStorage.getItem(`${NINE_CONFIRMED_KEY}${localDateKey()}`) === '1';
}

export function markNineHourConfirmedWithExtension(): number {
  const date = localDateKey();
  localStorage.setItem(`${NINE_CONFIRMED_KEY}${date}`, '1');
  localStorage.removeItem(`${NINE_PROMPT_KEY}${date}`);
  const endsAt = Date.now() + NINE_HOUR_EXTENSION_MS;
  localStorage.setItem(`${NINE_EXTENSION_ENDS_KEY}${date}`, String(endsAt));
  return endsAt;
}

export function getNineHourExtensionEndsAt(): number | null {
  const raw = localStorage.getItem(`${NINE_EXTENSION_ENDS_KEY}${localDateKey()}`);
  if (!raw) return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

export function clearNineHourExtension(): void {
  localStorage.removeItem(`${NINE_EXTENSION_ENDS_KEY}${localDateKey()}`);
}

export function markNineHourPromptOpened(): number {
  const key = `${NINE_PROMPT_KEY}${localDateKey()}`;
  if (!localStorage.getItem(key)) {
    localStorage.setItem(key, String(Date.now()));
  }
  return Number(localStorage.getItem(key));
}

export function getNineHourPromptOpenedAt(): number | null {
  const raw = localStorage.getItem(`${NINE_PROMPT_KEY}${localDateKey()}`);
  if (!raw) return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

export function markEarlyLogoutPromptOpened(): number {
  const key = `${EARLY_PROMPT_KEY}${localDateKey()}`;
  localStorage.setItem(key, String(Date.now()));
  return Date.now();
}

export function getEarlyLogoutPromptOpenedAt(): number | null {
  const raw = localStorage.getItem(`${EARLY_PROMPT_KEY}${localDateKey()}`);
  if (!raw) return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

export function clearEarlyLogoutPrompt(): void {
  localStorage.removeItem(`${EARLY_PROMPT_KEY}${localDateKey()}`);
}

/** True when a 9h completion prompt should be shown (once until confirmed/timeout). */
export function shouldShowNineHourPrompt(workedMinutes = workedMinutesNow()): boolean {
  return workedMinutes >= EXPECTED_WORK_MINUTES && !isNineHourConfirmed();
}

/** True when logout is being attempted before 9h are complete. */
export function shouldConfirmEarlyLogout(workedMinutes = workedMinutesNow()): boolean {
  return workedMinutes < EXPECTED_WORK_MINUTES;
}

export function earlyHoursLabel(workedMinutes: number): string {
  const h = Math.floor(workedMinutes / 60);
  const m = workedMinutes % 60;
  if (m === 0) return `${h} hour${h === 1 ? '' : 's'}`;
  return `${h}h ${m}m`;
}

export function buildLogoutDetail(reason: WorkdayLogoutReason, workedMinutes: number): string {
  const mins = Math.max(0, Math.floor(workedMinutes));
  switch (reason) {
    case 'early_logout_confirmed':
      return `WORKDAY|EARLY_LOGOUT|CONFIRMED|${mins} — Early logout after ${earlyHoursLabel(mins)} (confirmed)`;
    case 'early_logout_no_response':
      return `WORKDAY|EARLY_LOGOUT|NO_RESPONSE|${mins} — Auto-logout: no response on early logout check (${earlyHoursLabel(mins)})`;
    case 'nine_hour_no_response':
      return `WORKDAY|COMPLETED_9H|NO_RESPONSE|${mins} — Auto-logout: no response after 9-hour check`;
    case 'nine_hour_extension_ended':
      return `WORKDAY|COMPLETED_9H|EXTENSION_ENDED|${mins} — Auto-logout: 10-minute extension after 9 hours ended`;
    case 'nine_hour_manual':
      return `WORKDAY|COMPLETED_9H|CONFIRMED|${mins} — Logged out after completing 9 hours`;
    case 'overnight_new_day':
      return `WORKDAY|OVERNIGHT|NEW_DAY|${mins} — Night session ended — Login again to start the office day`;
    case 'eod_idle':
      return `WORKDAY|AUTO_LOGOUT|EOD_IDLE|${mins} — Auto-logout at 6:30 PM — laptop idle`;
    case 'eod_sleep':
      return `WORKDAY|AUTO_LOGOUT|EOD_SLEEP|${mins} — Auto-logout after 6:00 PM — laptop system sleep`;
    case 'eod_shutdown':
      return `WORKDAY|AUTO_LOGOUT|EOD_SHUTDOWN|${mins} — Auto-logout after 6:00 PM — laptop shut down`;
    default:
      return `WORKDAY|AUTO_LOGOUT|UNKNOWN|${mins}`;
  }
}

export function logoutNotice(reason: WorkdayLogoutReason): string {
  switch (reason) {
    case 'early_logout_confirmed':
      return 'Logged out early — your actual hours were recorded.';
    case 'early_logout_no_response':
      return 'Auto logged out — no response on the early logout confirmation.';
    case 'nine_hour_no_response':
      return 'Auto logged out — no response after completing 9 hours.';
    case 'nine_hour_extension_ended':
      return 'Auto logged out — your extra 60 minutes after 9 hours have ended.';
    case 'nine_hour_manual':
      return 'Logged out after completing 9 hours.';
    case 'overnight_new_day':
      return 'Night session ended — press Login to start today’s office day.';
    case 'eod_idle':
      return 'Auto logged out at 6:30 PM — laptop was idle.';
    case 'eod_sleep':
      return 'Auto logged out — laptop went to sleep after 6:00 PM.';
    case 'eod_shutdown':
      return 'Auto logged out — laptop shut down after 6:00 PM.';
    default:
      return 'Logged out.';
  }
}
