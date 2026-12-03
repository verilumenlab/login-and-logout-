'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Check, ChevronDown, ChevronRight, Clock, Coffee, LogIn, LogOut, RefreshCw, Trash2, Wifi, WifiOff } from 'lucide-react';
import { apiClient, PresenceBreak, PresenceDay, TeamPresenceRow } from '@/lib/api-client';
import { correctedHistoryDay, isPowerOffCountedAsLogout } from '@/lib/attendanceDisplay';
import { formatDuration, formatTime, localDateInput, shiftDate } from '@/lib/format';
import { useRole } from '@/components/RoleContext';

function logoutReasonLabel(reason?: string | null): string | null {
  if (!reason) return null;
  const map: Record<string, string> = {
    office_wifi: 'Office Wi-Fi disconnect',
    sleep: 'System sleep after 6:00 PM',
    shutdown: 'System shutdown',
    app_logout: 'App logout',
    eod_no_office_wifi: 'Not on office Wi-Fi after 6:30 PM',
  };
  return map[reason] || reason;
}

type RangeId = 'week' | 'two_weeks' | 'month' | 'custom';

/** Employees label breaks only as Lunch or Meeting; anything else is unlabelled away time. */
function breakTypeLabel(type?: string | null): string {
  if (type === 'LUNCH') return 'Lunch';
  if (type === 'MEETING') return 'Meeting (counts as work)';
  return 'Away (not labelled)';
}

const EVENT_LABELS: Record<string, string> = {
  APP_LOGIN: 'Desktop app sign-in',
  APP_LOGOUT: 'Desktop app sign-out',
  WIFI_CONNECTED: 'Wi-Fi connected',
  WIFI_DISCONNECTED: 'Wi-Fi disconnected',
  SYSTEM_SHUTDOWN: 'System shutdown',
  SYSTEM_SUSPEND: 'System sleep',
  SYSTEM_RESUME: 'System wake',
  SYSTEM_STARTUP: 'System startup',
  BREAK_START: 'Break started',
  BREAK_END: 'Break ended',
};

function EventIcon({ type }: { type: string }) {
  if (type === 'WIFI_CONNECTED') return <Wifi className="w-3.5 h-3.5 text-emerald-600" />;
  if (type === 'WIFI_DISCONNECTED') return <WifiOff className="w-3.5 h-3.5 text-rose-500" />;
  if (type === 'BREAK_START' || type === 'BREAK_END') return <Coffee className="w-3.5 h-3.5 text-amber-600" />;
  if (type === 'APP_LOGIN' || type === 'SYSTEM_RESUME' || type === 'SYSTEM_STARTUP') {
    return <LogIn className="w-3.5 h-3.5 text-blue-600" />;
  }
  return <LogOut className="w-3.5 h-3.5 text-slate-500" />;
}

function presetRange(id: Exclude<RangeId, 'custom'>): [string, string] {
  const today = new Date();
  const end = localDateInput(today);
  if (id === 'week') return [shiftDate(end, -((today.getDay() + 6) % 7)), end];
  if (id === 'two_weeks') return [shiftDate(end, -13), end];
  return [`${end.slice(0, 8)}01`, end];
}

function formatDay(dateStr: string): string {
  return new Date(`${dateStr}T00:00:00`).toLocaleDateString([], { weekday: 'short', day: '2-digit', month: 'short' });
}

function breaksForDay(day: PresenceDay, loaded?: PresenceBreak[]): PresenceBreak[] {
  if (loaded && loaded.length > 0) return loaded;
  if (day.breaks && day.breaks.length > 0) return day.breaks;

  // Fallback: rebuild from timeline events that carry break_id.
  const map = new Map<string, PresenceBreak>();
  for (const ev of day.events || []) {
    if (!ev.break_id) continue;
    if (ev.event_type !== 'BREAK_START' && ev.event_type !== 'BREAK_END') continue;
    const existing = map.get(ev.break_id) || {
      id: ev.break_id,
      break_type: 'PERSONAL',
      start_time: ev.occurred_at,
      end_time: null,
      duration_minutes: null,
      source: 'AUTO',
      reason: null,
      admin_kept: false,
    };
    const detail = String(ev.detail || '');
    const typePart = detail.split('·')[0]?.trim();
    if (typePart) existing.break_type = typePart;
    if (ev.event_type === 'BREAK_START') {
      existing.start_time = ev.occurred_at;
      if (detail.includes('AUTO')) existing.source = detail.split('·')[1]?.trim() || existing.source;
    }
    if (ev.event_type === 'BREAK_END') {
      existing.end_time = ev.occurred_at;
      const mins = detail.match(/(\d+)\s*m/i);
      if (mins) existing.duration_minutes = Number(mins[1]);
    }
    map.set(ev.break_id, existing);
  }
  return Array.from(map.values()).sort((a, b) => a.start_time.localeCompare(b.start_time));
}

export default function AttendancePage() {
  const { role } = useRole();
  const isAdmin = role === 'ADMIN';
  const [people, setPeople] = useState<TeamPresenceRow[]>([]);
  const [employeeId, setEmployeeId] = useState('');
  const [range, setRange] = useState<RangeId>('week');
  const [[start, end], setDates] = useState<[string, string]>(presetRange('week'));
  const [days, setDays] = useState<PresenceDay[]>([]);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [breakBusyId, setBreakBusyId] = useState<string | null>(null);
  const [breakNotice, setBreakNotice] = useState<string | null>(null);
  const [dayBreaks, setDayBreaks] = useState<Record<string, PresenceBreak[]>>({});

  // Default period = last 3 days so 16/17/18 show with full detail.
  useEffect(() => {
    const endDay = localDateInput(new Date());
    setRange('custom');
    setDates([shiftDate(endDay, -2), endDay]);
  }, []);

  useEffect(() => {
    apiClient
      .getTeamPresence()
      .then((board) => {
        setPeople(board.rows);
        const fromUrl = new URLSearchParams(window.location.search).get('employee');
        const initial = board.rows.find((r) => r.employee_id === fromUrl) ?? board.rows[0];
        if (initial) setEmployeeId(initial.employee_id);
      })
      .catch((err) => setError(err instanceof Error ? err.message : 'Could not load employees'));
  }, []);

  const load = useCallback(async () => {
    if (!employeeId) return;
    setLoading(true);
    try {
      // History GET already repairs the requested window server-side; avoid org-wide POST on every view.
      const loaded = (await apiClient.getEmployeePresenceHistory(employeeId, start, end)).days;
      setDays(loaded);
      setDayBreaks({});
      // Auto-expand the newest day that has a login so event detail is visible.
      const newest = loaded.find((d) => d.first_login);
      setExpanded(newest?.work_date ?? loaded[0]?.work_date ?? null);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load attendance');
    } finally {
      setLoading(false);
    }
  }, [employeeId, start, end]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!employeeId || !expanded) return;
    let cancelled = false;
    (async () => {
      try {
        const rows = await apiClient.getEmployeeBreaks(employeeId, expanded);
        if (cancelled) return;
        setDayBreaks((prev) => ({
          ...prev,
          [expanded]: rows.map((r) => ({
            ...r,
            admin_kept: Boolean(r.admin_kept || (r.reason && /admin kept/i.test(r.reason))),
          })),
        }));
      } catch {
        // History payload may already include breaks; ignore secondary fetch errors.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [employeeId, expanded]);

  const choosePreset = (id: RangeId) => {
    setRange(id);
    if (id !== 'custom') setDates(presetRange(id));
  };

  const totals = useMemo(() => {
    const worked = days.filter((d) => d.first_login);
    const minutes = worked.reduce((sum, d) => sum + correctedHistoryDay(d).worked_minutes, 0);
    const breaks = days.reduce((sum, d) => sum + (d.break_count || 0), 0);
    const breakMinutes = days.reduce((sum, d) => sum + (d.total_break_minutes || 0), 0);
    const avgLogin = worked.length
      ? worked.reduce((sum, d) => {
          const t = new Date(d.first_login!);
          return sum + t.getHours() * 60 + t.getMinutes();
        }, 0) / worked.length
      : null;
    return { present: worked.length, minutes, breaks, breakMinutes, avgLogin };
  }, [days]);

  const selected = people.find((p) => p.employee_id === employeeId);

  const handleKeepBreak = async (br: PresenceBreak) => {
    if (!isAdmin) return;
    setBreakBusyId(br.id);
    setBreakNotice(null);
    try {
      await apiClient.adminBreakAction(br.id, { action: 'keep', notes: 'Kept by admin' });
      setBreakNotice('Break kept.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not keep break');
    } finally {
      setBreakBusyId(null);
    }
  };

  const handleRemoveBreak = async (br: PresenceBreak) => {
    if (!isAdmin) return;
    const ok = window.confirm(
      `Remove this ${breakTypeLabel(br.break_type)} break (${formatTime(br.start_time)}${br.end_time ? ` – ${formatTime(br.end_time)}` : ''})?\nIt will no longer count in break time.`
    );
    if (!ok) return;
    setBreakBusyId(br.id);
    setBreakNotice(null);
    try {
      await apiClient.adminRemoveBreak(br.id, 'Removed by admin');
      setBreakNotice('Break removed.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not remove break');
    } finally {
      setBreakBusyId(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-end justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold flex items-center gap-2">
            <Clock className="w-5 h-5 text-emerald-600" /> Attendance history
          </h1>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
            Login, logout reason, office Wi‑Fi disconnect, sleep/shutdown, breaks and hours for each day.
            {isAdmin ? ' Admins can Keep or Remove break times below.' : ''}
          </p>
        </div>
        <button
          onClick={load}
          disabled={loading || !employeeId}
          className="self-start md:self-auto p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-300 disabled:opacity-50"
          aria-label="Refresh"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>

      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 flex flex-col lg:flex-row gap-4 lg:items-end">
        <div className="flex-1">
          <label htmlFor="employee" className="block text-[11px] font-semibold text-slate-500 mb-1">
            Employee
          </label>
          <select
            id="employee"
            value={employeeId}
            onChange={(e) => setEmployeeId(e.target.value)}
            className="w-full px-3 py-2 text-xs rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
          >
            {people.length === 0 && <option value="">No employees available</option>}
            {people.map((p) => (
              <option key={p.employee_id} value={p.employee_id}>
                {p.full_name} ({p.employee_code}){p.department_name ? ` — ${p.department_name}` : ''}
              </option>
            ))}
          </select>
        </div>
        <div>
          <div className="text-[11px] font-semibold text-slate-500 mb-1">Period</div>
          <div className="flex rounded-lg bg-slate-100 dark:bg-slate-800 p-0.5">
            {(
              [
                ['week', 'This week'],
                ['two_weeks', '14 days'],
                ['month', 'This month'],
                ['custom', 'Custom'],
              ] as [RangeId, string][]
            ).map(([id, label]) => (
              <button
                key={id}
                onClick={() => choosePreset(id)}
                className={`px-3 py-1.5 rounded-md text-xs font-semibold ${
                  range === id ? 'bg-white dark:bg-slate-900 text-blue-700 dark:text-blue-300 shadow-sm' : 'text-slate-600 dark:text-slate-400'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        {range === 'custom' && (
          <div className="flex items-center gap-2 text-xs">
            <input
              type="date"
              value={start}
              max={end}
              onChange={(e) => e.target.value && setDates([e.target.value, end])}
              className="px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
            />
            <span className="text-slate-400">to</span>
            <input
              type="date"
              value={end}
              min={start}
              max={localDateInput(new Date())}
              onChange={(e) => e.target.value && setDates([start, e.target.value])}
              className="px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
            />
          </div>
        )}
      </div>

      {error && (
        <div className="p-3 rounded-xl bg-red-50 dark:bg-red-950/40 border border-red-200 dark:border-red-800 text-red-700 dark:text-red-300 text-xs">
          {error}
        </div>
      )}
      {breakNotice && (
        <div className="p-3 rounded-xl bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-800 text-emerald-800 dark:text-emerald-200 text-xs flex items-center justify-between gap-2">
          <span>{breakNotice}</span>
          <button type="button" onClick={() => setBreakNotice(null)} className="font-semibold" aria-label="Dismiss">
            ×
          </button>
        </div>
      )}

      <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/60 px-4 py-3 text-[11px] text-slate-600 dark:text-slate-300 space-y-1">
        <div className="font-semibold text-slate-800 dark:text-slate-100">How logout & hours are decided</div>
        <div>Office Wi‑Fi disconnect → logout at that time · Sleep/shutdown after 6:00 PM → logout · Breaks shown separately (not removed from hours)</div>
        <div>Click a day row to open the full timeline (login, Wi‑Fi, sleep, shutdown, breaks).</div>
        {isAdmin && (
          <div>Admin: open a day → Break times → Keep (confirm) or Remove (delete from totals).</div>
        )}
      </div>

      {selected && (
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4">
          {[
            ['Days logged in', String(totals.present)],
            ['Total time', formatDuration(totals.minutes)],
            ['Breaks', String(totals.breaks)],
            ['Break time', formatDuration(totals.breakMinutes)],
            ['Average per day', formatDuration(totals.present ? totals.minutes / totals.present : 0)],
            [
              'Average login',
              totals.avgLogin === null
                ? '—'
                : `${String(Math.floor(totals.avgLogin / 60)).padStart(2, '0')}:${String(Math.round(totals.avgLogin % 60)).padStart(2, '0')}`,
            ],
          ].map(([label, value]) => (
            <div key={label} className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4">
              <div className="text-[11px] text-slate-500 dark:text-slate-400 font-medium">{label}</div>
              <div className="text-xl font-black mt-1 tabular-nums">{value}</div>
            </div>
          ))}
        </div>
      )}

      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl overflow-hidden">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 dark:bg-slate-800/60 text-[10px] uppercase tracking-wider text-slate-500 dark:text-slate-400">
            <tr>
              <th className="text-left font-bold px-4 py-3">Date</th>
              <th className="text-left font-bold px-4 py-3">Login</th>
              <th className="text-left font-bold px-4 py-3">Logout</th>
              <th className="text-right font-bold px-4 py-3">Hours</th>
              <th className="text-right font-bold px-4 py-3">Breaks</th>
              <th className="text-left font-bold px-4 py-3">Wi-Fi</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
            {!loading && days.length === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-10 text-center text-slate-400">
                  {employeeId ? 'No logins recorded in this period.' : 'Choose an employee.'}
                </td>
              </tr>
            )}
            {days.map((d) => {
              const open = expanded === d.work_date;
              const corrected = correctedHistoryDay(d);
              const showActive = Boolean(d.is_logged_in && !corrected.powerOffEvent);
              const dayBreakList = breaksForDay(d, dayBreaks[d.work_date]);
              return (
                <React.Fragment key={d.work_date}>
                  <tr
                    className="cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/40"
                    onClick={() => setExpanded(open ? null : d.work_date)}
                  >
                    <td className="px-4 py-3 font-semibold">
                      <span className="inline-flex items-center gap-1">
                        {open ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                        {formatDay(d.work_date)}
                      </span>
                    </td>
                    <td className="px-4 py-3 tabular-nums">{formatTime(d.first_login)}</td>
                    <td className="px-4 py-3 tabular-nums">
                      {showActive ? (
                        <span className="text-emerald-600 font-semibold">Active</span>
                      ) : (
                        <div>
                          <div className="font-semibold">{formatTime(corrected.last_logout)}</div>
                          {(logoutReasonLabel(corrected.logout_reason) || corrected.logout_note) && (
                            <div className="text-[10px] text-amber-700 dark:text-amber-400 mt-0.5 max-w-[220px] leading-snug">
                              {logoutReasonLabel(corrected.logout_reason) || corrected.logout_note}
                            </div>
                          )}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums font-semibold">
                      {d.first_login ? formatDuration(corrected.worked_minutes) : '—'}
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums">
                      {(d.break_count || 0) > 0
                        ? `${d.break_count} · ${formatDuration(d.total_break_minutes || 0)}`
                        : '—'}
                    </td>
                    <td className="px-4 py-3 text-slate-500">
                      {d.first_wifi_connected_at
                        ? `${formatTime(d.first_wifi_connected_at)} · ${d.wifi_networks.join(', ')}`
                        : '—'}
                    </td>
                  </tr>
                  {open && (
                    <tr className="bg-slate-50/60 dark:bg-slate-800/30">
                      <td colSpan={6} className="px-10 py-3 space-y-4">
                        {(dayBreakList.length > 0 || (d.break_count || 0) > 0) && (
                          <div className="rounded-xl border border-amber-200 dark:border-amber-900/50 bg-amber-50/70 dark:bg-amber-950/20 p-3">
                            <div className="text-[11px] font-bold text-amber-900 dark:text-amber-200 mb-2 flex items-center gap-1.5">
                              <Coffee className="w-3.5 h-3.5" />
                              Break times
                              {isAdmin ? (
                                <span className="font-medium text-amber-800/80">— Keep or Remove</span>
                              ) : (
                                <span className="font-medium text-amber-700/80 dark:text-amber-300/80">
                                  (view only — admin can keep or remove)
                                </span>
                              )}
                            </div>
                            {dayBreakList.length === 0 ? (
                              <div className="text-[11px] text-amber-800/80">Loading break details…</div>
                            ) : (
                              <ul className="space-y-2">
                                {dayBreakList.map((br) => (
                                  <li
                                    key={br.id}
                                    className="flex flex-col sm:flex-row sm:items-center gap-2 justify-between text-xs bg-white/80 dark:bg-slate-900/50 border border-amber-100 dark:border-amber-900/40 rounded-lg px-3 py-2"
                                  >
                                    <div className="min-w-0">
                                      <div className="font-semibold text-slate-800 dark:text-slate-100">
                                        {breakTypeLabel(br.break_type)}
                                        <span className="ml-2 font-normal text-slate-500">
                                          {formatTime(br.start_time)}
                                          {br.end_time ? ` – ${formatTime(br.end_time)}` : ' – open'}
                                          {typeof br.duration_minutes === 'number'
                                            ? ` · ${formatDuration(br.duration_minutes)}`
                                            : ''}
                                        </span>
                                      </div>
                                      <div className="text-[10px] text-slate-500 mt-0.5">
                                        {br.source}
                                        {br.admin_kept ? ' · kept by admin' : ''}
                                        {br.reason ? ` · ${br.reason.startsWith('label:') ? 'chosen by employee' : br.reason}` : ''}
                                      </div>
                                    </div>
                                    {isAdmin && (
                                      <div className="flex items-center gap-2 shrink-0">
                                        <button
                                          type="button"
                                          disabled={breakBusyId === br.id || Boolean(br.admin_kept)}
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            void handleKeepBreak(br);
                                          }}
                                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-emerald-200 bg-emerald-50 text-emerald-800 disabled:opacity-50"
                                        >
                                          <Check className="w-3 h-3" />
                                          {br.admin_kept ? 'Kept' : 'Keep'}
                                        </button>
                                        <button
                                          type="button"
                                          disabled={breakBusyId === br.id}
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            void handleRemoveBreak(br);
                                          }}
                                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-rose-200 bg-rose-50 text-rose-800 disabled:opacity-50"
                                        >
                                          <Trash2 className="w-3 h-3" />
                                          Remove
                                        </button>
                                      </div>
                                    )}
                                  </li>
                                ))}
                              </ul>
                            )}
                          </div>
                        )}
                        {d.events.length === 0 ? (
                          <span className="text-slate-400">No app or Wi-Fi events for this day.</span>
                        ) : (
                          <ul className="space-y-1.5">
                            {d.events.map((ev, i) => {
                              const linkedBreak = ev.break_id
                                ? dayBreakList.find((b) => b.id === ev.break_id)
                                : undefined;
                              return (
                              <li key={`${ev.occurred_at}-${i}`} className="flex flex-wrap items-center gap-2">
                                <span className="w-16 font-semibold tabular-nums">{formatTime(ev.occurred_at)}</span>
                                <EventIcon type={ev.event_type} />
                                <span>{EVENT_LABELS[ev.event_type] ?? ev.event_type}</span>
                                {ev.ssid && <span className="text-slate-500">({ev.ssid})</span>}
                                {ev.detail && (
                                  <span className="text-amber-700 dark:text-amber-300 text-[11px]">({ev.detail})</span>
                                )}
                                {ev.event_type === 'BREAK_START' && (
                                  <span className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 text-[10px] font-semibold">
                                    break
                                  </span>
                                )}
                                {ev.event_type === 'BREAK_END' && (
                                  <span className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 text-[10px] font-semibold">
                                    break time
                                  </span>
                                )}
                                {isAdmin && linkedBreak && ev.event_type === 'BREAK_START' && (
                                  <span className="inline-flex items-center gap-1 ml-1">
                                    <button
                                      type="button"
                                      disabled={breakBusyId === linkedBreak.id || Boolean(linkedBreak.admin_kept)}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        void handleKeepBreak(linkedBreak);
                                      }}
                                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-semibold border border-emerald-200 bg-emerald-50 text-emerald-800 disabled:opacity-50"
                                    >
                                      <Check className="w-3 h-3" /> Keep
                                    </button>
                                    <button
                                      type="button"
                                      disabled={breakBusyId === linkedBreak.id}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        void handleRemoveBreak(linkedBreak);
                                      }}
                                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-semibold border border-rose-200 bg-rose-50 text-rose-800 disabled:opacity-50"
                                    >
                                      <Trash2 className="w-3 h-3" /> Remove
                                    </button>
                                  </span>
                                )}
                                {ev.attendance_action === 'CLOCK_IN' && (
                                  <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200 text-[10px] font-semibold">
                                    counted as login
                                  </span>
                                )}
                                {isPowerOffCountedAsLogout(ev, d) && (
                                  <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 border border-slate-200 text-[10px] font-semibold">
                                    counted as logout
                                  </span>
                                )}
                              </li>
                              );
                            })}
                          </ul>
                        )}
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
