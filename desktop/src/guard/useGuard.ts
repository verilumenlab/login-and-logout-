/**
 * Renderer side of the WorkPulse guard.
 *
 * - Loads the employee's guard policy from the server (hourly) and hands it to the main process,
 *   which runs the random checks, alarm, tool scan and watchdog.
 * - Sends a heartbeat so the server can spot a laptop that goes silent while logged in to work.
 * - Forwards alerts queued by the main process to the server (re-queues them if offline).
 * - Lists the employee's open alerts so they can answer with Meeting or Lunch.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  GuardAlert,
  GuardReason,
  getGuardPolicy,
  getMyGuardAlerts,
  giveGuardReason,
  reportGuardAlerts,
  sendGuardHeartbeat,
} from '../api/backend';
import {
  drainGuardAlerts,
  getAppVersion,
  getGuardEnvironment,
  onGuardAlertQueued,
  requeueGuardAlerts,
  setGuardPolicy,
} from '../api/ipc';
import { setIdleBreakStartSeconds } from '../attendance/breakTracker';

const POLICY_REFRESH_MS = 60 * 60 * 1000;
const DEFAULT_HEARTBEAT_MS = 5 * 60 * 1000;

export type GuardState = {
  /** Alerts waiting for the employee's reason (Meeting or Lunch). */
  openAlerts: GuardAlert[];
  answer: (alertId: string, reason: GuardReason) => Promise<void>;
  refreshAlerts: () => Promise<void>;
};

export function useGuard(
  active: boolean,
  deviceId: string | null,
  workLoggedIn: boolean | null
): GuardState {
  const [openAlerts, setOpenAlerts] = useState<GuardAlert[]>([]);
  const [heartbeatMs, setHeartbeatMs] = useState(DEFAULT_HEARTBEAT_MS);
  const workRef = useRef(workLoggedIn);
  workRef.current = workLoggedIn;
  const versionRef = useRef<string | null>(null);

  const refreshAlerts = useCallback(async () => {
    if (!active) return;
    try {
      const alerts = await getMyGuardAlerts();
      setOpenAlerts(alerts.filter((a) => a.review_status === 'OPEN'));
    } catch {
      // offline: keep what we have
    }
  }, [active]);

  const flushAlerts = useCallback(async () => {
    if (!active) return;
    const queued = await drainGuardAlerts();
    if (!queued.length) return;
    try {
      await reportGuardAlerts(queued);
      await refreshAlerts();
    } catch {
      await requeueGuardAlerts(queued); // retry on the next heartbeat
    }
  }, [active, refreshAlerts]);

  const loadPolicy = useCallback(async () => {
    if (!active) return;
    try {
      const policy = await getGuardPolicy();
      await setGuardPolicy(policy);
      if (policy.track_breaks) setIdleBreakStartSeconds(policy.idle_break_minutes * 60);
      setHeartbeatMs(Math.max(60, policy.heartbeat_seconds) * 1000);
    } catch {
      // offline: the main process keeps the last policy / defaults
    }
  }, [active]);

  const beat = useCallback(async () => {
    if (!active || !deviceId) return;
    try {
      if (versionRef.current === null) versionRef.current = await getAppVersion().catch(() => '');
      const env = await getGuardEnvironment();
      await sendGuardHeartbeat({
        device_id: deviceId,
        client_time: new Date().toISOString(),
        work_logged_in: workRef.current === true,
        app_version: versionRef.current || null,
        ...env,
      });
    } catch {
      // offline: the server raises DEVICE_SILENT if this lasts while logged in
    }
    await flushAlerts();
  }, [active, deviceId, flushAlerts]);

  useEffect(() => {
    if (!active) {
      setOpenAlerts([]);
      return;
    }
    void loadPolicy();
    void refreshAlerts();
    const timer = window.setInterval(() => void loadPolicy(), POLICY_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [active, loadPolicy, refreshAlerts]);

  useEffect(() => {
    if (!active) return;
    void beat();
    const timer = window.setInterval(() => void beat(), heartbeatMs);
    return () => window.clearInterval(timer);
  }, [active, beat, heartbeatMs]);

  // Send right away when the main process queues an alert, and on every work login/logout change.
  useEffect(() => onGuardAlertQueued(() => void flushAlerts()), [flushAlerts]);
  useEffect(() => {
    if (active) void beat();
  }, [active, workLoggedIn, beat]);

  const answer = useCallback(
    async (alertId: string, reason: GuardReason) => {
      await giveGuardReason(alertId, reason);
      setOpenAlerts((prev) => prev.filter((a) => a.id !== alertId));
    },
    []
  );

  return { openAlerts, answer, refreshAlerts };
}
