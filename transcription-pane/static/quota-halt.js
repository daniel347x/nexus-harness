/* A usage-limit halt at a glance (desktop /sessions, phone Programs and /m Chat). Since 2026-10-22 the Claude
   host ends the turn of a session that hits a Max usage limit instead of sleeping until the reset, and records
   `quota_halt` (status, rate_limit_type, resets_at, generation …) on it; the pane server carries it in each
   session's live state. This file only words it: one line for the conversation banner, the row marker's hover
   and the glance. The host clears the halt at the next accepted input (quota_halt becomes null; the old one moves
   to last_quota_halt, which is never shown), and a resumed or reconnected generation starts without one, so a
   halt naming another generation is old news. Nothing here reads, sends or blocks anything. */
(() => {
  'use strict';
  // Claude Code's rateLimitType values (the host's USAGE_LIMIT_TYPES), as Dan reads them.
  const WINDOWS = {five_hour: 'five-hour', seven_day: 'weekly', seven_day_opus: 'Opus weekly',
    seven_day_sonnet: 'Sonnet weekly', seven_day_overage_included: 'weekly', overage: 'overage'};
  function windowName(type) {
    if (typeof type !== 'string' || !type) return 'usage';
    if (Object.hasOwn(WINDOWS, type)) return WINDOWS[type];
    return type.replace(/^five_hour/, 'five-hour').replace(/^seven_day/, 'weekly').replace(/_/g, ' ');
  }
  // The live state's halt of this very generation, else null. An unknown generation on either side still shows it.
  function active(live, generation = null) {
    const halt = live && typeof live === 'object' ? live.quota_halt : null;
    if (!halt || typeof halt !== 'object' || Array.isArray(halt)) return null;
    if (Number.isSafeInteger(generation) && Number.isSafeInteger(halt.generation) && halt.generation !== generation) return null;
    return halt;
  }
  // Local time HH:MM; a day other than today adds its weekday ("Tue 14:50").
  function clock(seconds, now) {
    const at = new Date(seconds * 1000), today = new Date(now), pad = n => String(n).padStart(2, '0');
    const time = pad(at.getHours()) + ':' + pad(at.getMinutes());
    return at.toDateString() === today.toDateString() ? time : at.toLocaleDateString('en-US', {weekday: 'short'}) + ' ' + time;
  }
  function resetText(halt, now) {
    const at = halt.resets_at;
    if (typeof at !== 'number' || !Number.isFinite(at) || at <= 0) return 'reset time unknown';
    return (at * 1000 <= now ? 'reset since ' : 'resets ') + clock(at, now);
  }
  // ⛔ Halted: Max usage limit reached (five-hour), resets 14:50. Then what Dan does: a Manager reconnects on his
  // next Send; anything else is resumed by its Conductor (or the Manager).
  function line(halt, {manager = false, now = Date.now()} = {}) {
    if (!halt) return '';
    return '⛔ Halted: Max usage limit reached (' + windowName(halt.rate_limit_type) + '), ' + resetText(halt, now) + '. ' +
      (manager ? 'Nothing resumes by itself. Switch accounts or wait for the reset, then Send: it reconnects on the current login.' :
        'Nothing resumes by itself; its Conductor (or the Manager) resumes it.');
  }
  globalThis.opcQuotaHalt = Object.freeze({active, line, windowName});
})();
