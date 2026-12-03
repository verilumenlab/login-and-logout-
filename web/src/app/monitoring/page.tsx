'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Coffee,
  Loader2,
  MonitorOff,
  RefreshCw,
  Siren,
  Users,
  Utensils,
  XCircle,
} from 'lucide-react';
import { apiClient, GuardAlert, GuardOverview } from '@/lib/api-client';
import { localDateInput, shiftDate } from '@/lib/format';

const KIND_LABEL: Record<string, string> = {
  NOT_IN_USE: 'Laptop not in use',
  NOT_ON_OFFICE_WIFI: 'Not on office Wi-Fi',
  APP_STOPPED: 'WorkPulse stopped',
  GUARD_STOPPED: 'Guard stopped',
  DEVICE_SILENT: 'Laptop went silent',
  FAKE_ACTIVITY: 'Fake activity (jiggler / script)',
  REMOTE_CONTROL: 'Remote control',
  SCRIPT_TOOL: 'Auto-click / anti-idle tool',
  VIRTUAL_MACHINE: 'Virtual machine',
  CLOCK_SKEW: 'Laptop clock wrong',
  MULTIPLE_DEVICES: 'Two laptops at once',
  STARTUP_DISABLED: 'Start-with-Windows switched off',
};

/** Kinds that point to deliberate tampering rather than simply being away. */
const SERIOUS = new Set([
  'APP_STOPPED',
  'GUARD_STOPPED',
  'DEVICE_SILENT',
  'FAKE_ACTIVITY',
  'REMOTE_CONTROL',
  'SCRIPT_TOOL',
  'VIRTUAL_MACHINE',
  'CLOCK_SKEW',
  'MULTIPLE_DEVICES',
]);

const STATUS_STYLE: Record<GuardAlert['review_status'], string> = {
  OPEN: 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300',
  EXCUSED: 'bg-amber-100 dark:bg-amber-950 text-amber-800 dark:text-amber-300',
  APPROVED: 'bg-emerald-100 dark:bg-emerald-950 text-emerald-800 dark:text-emerald-300',
  REJECTED: 'bg-rose-100 dark:bg-rose-950 text-rose-800 dark:text-rose-300',
};

const STATUS_LABEL: Record<GuardAlert['review_status'], string> = {
  OPEN: 'No answer yet',
  EXCUSED: 'Waiting for you',
  APPROVED: 'Accepted',
  REJECTED: 'Violation',
};

function reasonLabel(reason?: string | null) {
  if (reason === 'IN_MEETING') return { text: 'Meeting', Icon: Users };
  if (reason === 'LUNCH') return { text: 'Lunch', Icon: Utensils };
  return null;
}

function fmtTime(iso: string) {
  const d = new Date(iso);
  return d.toLocaleString(undefined, { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
}

export default function MonitoringPage() {
  const today = localDateInput(new Date());
  const [start, setStart] = useState(shiftDate(today, -6));
  const [end, setEnd] = useState(today);
  const [kind, setKind] = useState('');
  const [status, setStatus] = useState<'' | GuardAlert['review_status']>('');
  const [alerts, setAlerts] = useState<GuardAlert[]>([]);
  const [overview, setOverview] = useState<GuardOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [list, ov] = await Promise.all([
        apiClient.listGuardAlerts({ start_date: start, end_date: end, kind, review_status: status }),
        apiClient.getGuardOverview(),
      ]);
      setAlerts(list);
      setOverview(ov);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load monitoring alerts');
    } finally {
      setLoading(false);
    }
  }, [start, end, kind, status]);

  useEffect(() => {
    void load();
  }, [load]);

  const review = async (alert: GuardAlert, decision: 'APPROVED' | 'REJECTED') => {
    setBusyId(alert.id);
    try {
      const updated = await apiClient.reviewGuardAlert(alert.id, decision);
      setAlerts((prev) => prev.map((a) => (a.id === alert.id ? { ...a, ...updated } : a)));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save the decision');
    } finally {
      setBusyId(null);
    }
  };

  const perEmployee = useMemo(() => {
    const map = new Map<string, { name: string; total: number; serious: number; violations: number }>();
    for (const a of alerts) {
      const row = map.get(a.employee_id) || { name: a.employee_name || 'Unknown', total: 0, serious: 0, violations: 0 };
      row.total += 1;
      if (SERIOUS.has(a.kind)) row.serious += 1;
      if (a.review_status === 'REJECTED') row.violations += 1;
      map.set(a.employee_id, row);
    }
    return Array.from(map.values()).sort((x, y) => y.serious - x.serious || y.total - x.total).slice(0, 8);
  }, [alerts]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 dark:text-slate-100 flex items-center gap-2">
            <Siren className="w-6 h-6 text-rose-600" /> Monitoring
          </h1>
          <p className="text-sm text-slate-500 dark:text-slate-400 max-w-2xl">
            Staff reply with <strong>Meeting</strong> or <strong>Lunch</strong> on alerts — then you Accept or mark a
            Violation. Laptops do not play any sound.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void load()}
          className="inline-flex items-center gap-2 px-3 py-2 text-sm border border-slate-300 dark:border-slate-700 rounded-lg"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} /> Refresh
        </button>
      </div>

      {error && <div className="p-3 rounded-lg bg-rose-50 text-rose-700 text-sm">{error}</div>}

      {overview && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
          <Stat label="Waiting for your decision" value={overview.awaiting_review} tone="amber" />
          <Stat label="No answer from employee" value={overview.open_alerts} tone="slate" />
          <Stat
            label="Alerts today"
            value={Object.values(overview.alerts_today_by_kind).reduce((a, b) => a + b, 0)}
            tone="rose"
          />
          <Stat label="Laptops silent now" value={overview.silent_devices.length} tone="rose" />
        </div>
      )}

      {overview && overview.silent_devices.length > 0 && (
        <div className="rounded-xl border border-rose-200 dark:border-rose-900 bg-rose-50 dark:bg-rose-950/40 p-4">
          <div className="font-semibold text-rose-800 dark:text-rose-300 flex items-center gap-2 mb-2">
            <MonitorOff className="w-4 h-4" /> Logged in to work, but the laptop stopped checking in
          </div>
          <ul className="text-sm space-y-1">
            {overview.silent_devices.map((d) => (
              <li key={`${d.employee_id}-${d.device_id}`}>
                <strong>{d.employee_name}</strong> — silent for {d.minutes_silent} min (last seen {fmtTime(d.last_seen_at)})
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="grid lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 rounded-xl border border-slate-200 dark:border-slate-800 p-4">
          <div className="font-semibold mb-2">Most alerts in this period</div>
          {perEmployee.length === 0 ? (
            <div className="text-sm text-slate-500">No alerts.</div>
          ) : (
            <table className="w-full text-sm">
              <thead className="text-left text-slate-500">
                <tr>
                  <th className="py-1">Employee</th>
                  <th>Alerts</th>
                  <th>Serious</th>
                  <th>Violations</th>
                </tr>
              </thead>
              <tbody>
                {perEmployee.map((r) => (
                  <tr key={r.name} className="border-t border-slate-100 dark:border-slate-800">
                    <td className="py-1">{r.name}</td>
                    <td>{r.total}</td>
                    <td className={r.serious ? 'text-rose-600 font-semibold' : ''}>{r.serious}</td>
                    <td>{r.violations}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
        <div className="rounded-xl border border-slate-200 dark:border-slate-800 p-4">
          <div className="font-semibold mb-2 flex items-center gap-2">
            <Coffee className="w-4 h-4" /> Break tracking switched off
          </div>
          {overview?.break_tracking_off.length ? (
            <ul className="text-sm space-y-1">
              {overview.break_tracking_off.map((e) => (
                <li key={e.employee_id}>
                  <a className="text-blue-600 hover:underline" href={`/employees/detail?id=${e.employee_id}`}>
                    {e.employee_name}
                  </a>{' '}
                  <span className="text-slate-400">{e.code}</span>
                </li>
              ))}
            </ul>
          ) : (
            <div className="text-sm text-slate-500">Everyone is tracked.</div>
          )}
        </div>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <label className="text-xs text-slate-600 dark:text-slate-400">
          From
          <input type="date" value={start} max={end} onChange={(e) => setStart(e.target.value)} className="block mt-1 px-2 py-1.5 border rounded-lg text-sm bg-transparent" />
        </label>
        <label className="text-xs text-slate-600 dark:text-slate-400">
          To
          <input type="date" value={end} min={start} onChange={(e) => setEnd(e.target.value)} className="block mt-1 px-2 py-1.5 border rounded-lg text-sm bg-transparent" />
        </label>
        <label className="text-xs text-slate-600 dark:text-slate-400">
          Alert
          <select value={kind} onChange={(e) => setKind(e.target.value)} className="block mt-1 px-2 py-1.5 border rounded-lg text-sm bg-transparent">
            <option value="">All</option>
            {Object.entries(KIND_LABEL).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <label className="text-xs text-slate-600 dark:text-slate-400">
          Status
          <select value={status} onChange={(e) => setStatus(e.target.value as typeof status)} className="block mt-1 px-2 py-1.5 border rounded-lg text-sm bg-transparent">
            <option value="">All</option>
            <option value="EXCUSED">Waiting for you</option>
            <option value="OPEN">No answer yet</option>
            <option value="APPROVED">Accepted</option>
            <option value="REJECTED">Violation</option>
          </select>
        </label>
      </div>

      <div className="rounded-xl border border-slate-200 dark:border-slate-800 overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 dark:bg-slate-900 text-left text-slate-500">
            <tr>
              <th className="px-3 py-2">When</th>
              <th className="px-3 py-2">Employee</th>
              <th className="px-3 py-2">Alert</th>
              <th className="px-3 py-2">Employee's answer</th>
              <th className="px-3 py-2">Status</th>
              <th className="px-3 py-2 text-right">Decision</th>
            </tr>
          </thead>
          <tbody>
            {loading && alerts.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-3 py-6 text-center text-slate-500">
                  <Loader2 className="w-4 h-4 animate-spin inline" /> Loading…
                </td>
              </tr>
            ) : alerts.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-3 py-6 text-center text-slate-500">
                  No alerts for these filters.
                </td>
              </tr>
            ) : (
              alerts.map((a) => {
                const reason = reasonLabel(a.excuse_reason);
                const decided = a.review_status === 'APPROVED' || a.review_status === 'REJECTED';
                return (
                  <tr key={a.id} className="border-t border-slate-100 dark:border-slate-800 align-top">
                    <td className="px-3 py-2 whitespace-nowrap">{fmtTime(a.occurred_at)}</td>
                    <td className="px-3 py-2">
                      <div className="font-medium">{a.employee_name || '—'}</div>
                      <div className="text-xs text-slate-400">{a.employee_code}</div>
                    </td>
                    <td className="px-3 py-2">
                      <div className={`font-medium flex items-center gap-1 ${SERIOUS.has(a.kind) ? 'text-rose-600' : ''}`}>
                        {SERIOUS.has(a.kind) && <AlertTriangle className="w-3.5 h-3.5" />}
                        {KIND_LABEL[a.kind] || a.kind}
                      </div>
                      {a.detail && <div className="text-xs text-slate-500 max-w-md">{a.detail}</div>}
                      {a.manager_emailed && <div className="text-xs text-slate-400">Manager emailed</div>}
                    </td>
                    <td className="px-3 py-2">
                      {reason ? (
                        <span className="inline-flex items-center gap-1">
                          <reason.Icon className="w-3.5 h-3.5" /> {reason.text}
                        </span>
                      ) : (
                        <span className="text-slate-400">—</span>
                      )}
                    </td>
                    <td className="px-3 py-2">
                      <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${STATUS_STYLE[a.review_status]}`}>
                        {STATUS_LABEL[a.review_status]}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-right whitespace-nowrap">
                      {decided ? (
                        <span className="text-xs text-slate-400">Decided</span>
                      ) : (
                        <span className="inline-flex gap-2">
                          <button
                            type="button"
                            disabled={busyId === a.id}
                            onClick={() => void review(a, 'APPROVED')}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs font-semibold rounded-lg bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-50"
                          >
                            <CheckCircle2 className="w-3.5 h-3.5" /> Accept
                          </button>
                          <button
                            type="button"
                            disabled={busyId === a.id}
                            onClick={() => void review(a, 'REJECTED')}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs font-semibold rounded-lg border border-rose-300 text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                          >
                            <XCircle className="w-3.5 h-3.5" /> Violation
                          </button>
                        </span>
                      )}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Stat({ label, value, tone }: { label: string; value: number; tone: 'amber' | 'slate' | 'rose' }) {
  const color =
    tone === 'amber' ? 'text-amber-600' : tone === 'rose' ? 'text-rose-600' : 'text-slate-700 dark:text-slate-200';
  return (
    <div className="rounded-xl border border-slate-200 dark:border-slate-800 p-4">
      <div className="text-xs text-slate-500">{label}</div>
      <div className={`text-2xl font-bold ${color}`}>{value}</div>
    </div>
  );
}
