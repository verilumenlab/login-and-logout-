/**
 * WorkPulse laptop helper (main process).
 *
 * No laptop sound — alarms / sirens / Call-laptop ring are removed.
 * Still tracks policy, idle breaks, optional quiet alerts, and the Windows watchdog restart.
 */

const { app, powerMonitor } = require('electron');
const { spawn, execFile } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const WATCHDOG_POLL_SECONDS = 10;
const WATCHDOG_GRACE_SECONDS = 15;
/** Tool scan cadence while logged in to work. */
const SCAN_INTERVAL_MS = 10 * 60 * 1000;
/** Fake-activity sampler. */
const ACTIVITY_SAMPLE_MS = 2000;
const ACTIVITY_WINDOW_MS = 20 * 60 * 1000;
const ACTIVITY_MIN_RESUMES = 15;
const ACTIVITY_MAX_VARIATION = 0.12; // coefficient of variation of the gaps between "activity"
const ACTIVITY_MIN_GAP_SECONDS = 8;
const MAX_QUEUE = 300;

const DEFAULT_POLICY = {
  idle_break_minutes: 10,
  checks_per_hour: 0, // automatic presence checks off
  not_in_use_minutes: 10,
  require_office_wifi: false,
  office_ssids: [],
  force_volume: false,
  heartbeat_seconds: 300,
  track_breaks: true,
};

/** Remote-control apps (process name, lower case, without .exe). */
const REMOTE_TOOLS = [
  'anydesk', 'teamviewer', 'remoting_desktop', 'rustdesk', 'ultraviewer_desktop', 'ultraviewer',
  'parsecd', 'screenconnect.windowsclient', 'ammyy_admin', 'supremo', 'getscreen', 'zohoassist',
];
/** Auto-clicker / key-press / anti-idle tools (substring match on lower-case process name). */
const SCRIPT_TOOL_PATTERNS = [
  'autohotkey', 'jiggl', 'autoclick', 'auto-click', 'movemouse', 'mousemove', 'caffeine', 'dontsleep',
  'insomnia', 'keepawake', 'stayawake', 'macrorecorder', 'macrocreator', 'tinytask', 'automouse',
  'clickermann', 'gsautoclicker', 'opautoclicker', 'pulover',
];

let deps = {
  getSession: () => ({}),
  getConnectedWifi: async () => ({ is_wifi: true, ssid: '' }),
  notify: () => undefined,
  broadcast: () => undefined,
  setIdleBreakStartSeconds: () => undefined,
};
let policy = { ...DEFAULT_POLICY };
let checkTimer = null;
let scanTimer = null;
let activityTimer = null;
let watchdog = null;
let armed = false;
let environment = { is_virtual_machine: false, remote_session: false };
// Fake-activity state
let lastIdle = 0;
let activityResumes = [];

// ---------------------------------------------------------------- files

function dataPath(name) {
  return path.join(app.getPath('userData'), name);
}

function disarmFlagPath() {
  return dataPath(`guard-disarm-${process.pid}.flag`);
}

function queuePath() {
  return dataPath('guard-alerts.json');
}

/** Delete leftover alarm files from older installs (no laptop sound anymore). */
function clearLegacyAlarmFiles() {
  for (const name of ['workpulse-alarm.wav', 'workpulse-alarm.ps1']) {
    try {
      fs.rmSync(dataPath(name), { force: true });
    } catch {
      // ignore
    }
  }
}

// ---------------------------------------------------------------- alert queue

function loadQueue() {
  try {
    return JSON.parse(fs.readFileSync(queuePath(), 'utf8'));
  } catch {
    return [];
  }
}

function saveQueue(queue) {
  try {
    fs.writeFileSync(queuePath(), JSON.stringify(queue.slice(-MAX_QUEUE)));
  } catch (err) {
    console.warn('[guard] could not save alert queue:', err);
  }
}

function deviceTag() {
  const id = String(deps.getSession()?.deviceId || 'device');
  return id.replace(/[^A-Za-z0-9]/g, '').slice(-12) || 'device';
}

/**
 * Queue an alert for the server. `dedupeKey` makes repeats in the same period collapse into one
 * (the server also ignores a repeated client_event_id).
 */
function queueAlert(kind, detail, metadata = {}, dedupeKey = null) {
  const at = new Date();
  const id = dedupeKey ? `${kind}:${deviceTag()}:${dedupeKey}` : `${kind}:${deviceTag()}:${at.getTime()}`;
  const queue = loadQueue();
  if (queue.some((a) => a.client_event_id === id)) return;
  queue.push({
    client_event_id: id,
    kind,
    occurred_at: at.toISOString(),
    device_id: deps.getSession()?.deviceId || null,
    detail,
    metadata,
  });
  saveQueue(queue);
  try {
    deps.broadcast('guard:alert-queued', { kind });
  } catch {
    // window not ready; the renderer drains on its next tick
  }
}

/** Watchdog / restart prompts are retired — never send them to the server. */
const OBSOLETE_ALERT_KINDS = new Set(['GUARD_STOPPED', 'APP_STOPPED']);

function drainAlerts() {
  const queue = loadQueue().filter((a) => !OBSOLETE_ALERT_KINDS.has(String(a.kind || '')));
  saveQueue([]);
  return queue;
}

function requeueAlerts(alerts) {
  if (!Array.isArray(alerts) || !alerts.length) return;
  const queue = loadQueue();
  const known = new Set(queue.map((a) => a.client_event_id));
  for (const a of alerts) {
    if (OBSOLETE_ALERT_KINDS.has(String(a.kind || ''))) continue;
    if (!known.has(a.client_event_id)) queue.push(a);
  }
  saveQueue(queue);
}

function hourKey(d = new Date()) {
  return d.toISOString().slice(0, 13); // YYYY-MM-DDTHH (UTC)
}

function dayKey(d = new Date()) {
  return d.toISOString().slice(0, 10);
}

function workLoggedIn() {
  const s = deps.getSession() || {};
  return Boolean(s.signedIn && s.workLoggedIn);
}

// ---------------------------------------------------------------- random presence checks

function nextCheckDelayMs() {
  const perHour = Math.max(0, Number(policy.checks_per_hour) || 0);
  if (perHour <= 0) return null;
  const meanMs = (60 * 60 * 1000) / perHour;
  return Math.round(meanMs * (0.5 + Math.random())); // 50%–150% of the average gap: unpredictable
}

function scheduleNextCheck() {
  if (checkTimer) clearTimeout(checkTimer);
  checkTimer = null;
  const delay = nextCheckDelayMs();
  if (delay == null) return; // automatic presence checks off
  checkTimer = setTimeout(async () => {
    try {
      await runPresenceCheck();
    } catch (err) {
      console.warn('[guard] check failed:', err);
    }
    scheduleNextCheck();
  }, delay);
}

function onOfficeWifi(wifi) {
  const ssids = (policy.office_ssids || []).map((s) => String(s).trim().toLowerCase()).filter(Boolean);
  if (!ssids.length) return true;
  return Boolean(wifi?.ssid) && ssids.includes(String(wifi.ssid).trim().toLowerCase());
}

async function runPresenceCheck() {
  if (!workLoggedIn()) return;
  const problems = [];
  let wifi = null;
  try {
    wifi = await deps.getConnectedWifi();
  } catch {
    wifi = null;
  }
  if (policy.require_office_wifi) {
    if (!wifi?.is_wifi || !onOfficeWifi(wifi)) {
      const where = wifi?.ssid ? `connected to "${wifi.ssid}"` : 'not connected to Wi-Fi';
      problems.push(`not on the office Wi-Fi (${where})`);
      queueAlert('NOT_ON_OFFICE_WIFI', `Random check: laptop is ${where}, not on an office network.`, {
        ssid: wifi?.ssid || null,
      });
    }
  } else if (wifi && !wifi.is_wifi) {
    problems.push('not connected to Wi-Fi');
    queueAlert('NOT_ON_OFFICE_WIFI', 'Random check: laptop is not connected to Wi-Fi.', { ssid: null });
  }
  const idle = powerMonitor.getSystemIdleTime();
  const limit = Math.max(1, Number(policy.not_in_use_minutes) || 10) * 60;
  if (idle >= limit) {
    const mins = Math.round(idle / 60);
    problems.push(`the laptop has not been used for ${mins} minutes`);
    queueAlert('NOT_IN_USE', `Random check: no keyboard or mouse use for ${mins} minutes.`, { idle_seconds: idle });
  }
  if (!problems.length) return;
  // Quiet — no laptop sound.
}

// ---------------------------------------------------------------- fake activity (jiggler / script)

function sampleActivity() {
  if (!workLoggedIn()) {
    activityResumes = [];
    lastIdle = 0;
    return;
  }
  const idle = powerMonitor.getSystemIdleTime();
  const now = Date.now();
  // "Resume" = input after a pause of at least 2 s. A person working continuously keeps idle at 0
  // (no resumes); a person pausing produces irregular gaps; a jiggler produces near-identical gaps.
  if (lastIdle >= 2 && idle < lastIdle) activityResumes.push(now);
  lastIdle = idle;
  activityResumes = activityResumes.filter((t) => now - t <= ACTIVITY_WINDOW_MS);
  if (activityResumes.length < ACTIVITY_MIN_RESUMES) return;
  const gaps = [];
  for (let i = 1; i < activityResumes.length; i++) gaps.push((activityResumes[i] - activityResumes[i - 1]) / 1000);
  const mean = gaps.reduce((a, b) => a + b, 0) / gaps.length;
  if (mean < ACTIVITY_MIN_GAP_SECONDS) return;
  const sd = Math.sqrt(gaps.reduce((a, g) => a + (g - mean) ** 2, 0) / gaps.length);
  if (sd / mean > ACTIVITY_MAX_VARIATION) return;
  queueAlert(
    'FAKE_ACTIVITY',
    `Keyboard/mouse activity arrived every ${Math.round(mean)} s like clockwork for 20 minutes ` +
      '(typical of a mouse jiggler or auto-click script).',
    { mean_gap_seconds: Math.round(mean), samples: gaps.length },
    hourKey()
  );
  activityResumes = [];
}

// ---------------------------------------------------------------- tool / environment scan (Windows)

const SCAN_SCRIPT = `
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -TypeDefinition 'using System.Runtime.InteropServices; public class WpSys { [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i); }'
$names = Get-Process | ForEach-Object { $_.ProcessName.ToLower() } | Sort-Object -Unique
$cs = Get-CimInstance Win32_ComputerSystem
$bios = Get-CimInstance Win32_BIOS
$vmText = (@($cs.Manufacturer, $cs.Model, $bios.SerialNumber, $bios.Manufacturer) -join ' ').ToLower()
$vm = $vmText -match 'vmware|virtualbox|virtual machine|qemu|kvm|xen|parallels|hyper-v|bochs'
[pscustomobject]@{ processes = @($names); remote = ([WpSys]::GetSystemMetrics(0x1000) -ne 0); vm = [bool]$vm } | ConvertTo-Json -Compress
`;

function runScan() {
  return new Promise((resolve) => {
    if (process.platform !== 'win32') return resolve(null);
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', SCAN_SCRIPT],
      { windowsHide: true, timeout: 60_000, maxBuffer: 4 * 1024 * 1024 },
      (err, stdout) => {
        if (err) return resolve(null);
        try {
          resolve(JSON.parse(String(stdout).trim()));
        } catch {
          resolve(null);
        }
      }
    );
  });
}

/** Classify a scan result (exported for tests). */
function classifyScan(result) {
  const names = (Array.isArray(result?.processes) ? result.processes : [result?.processes]).map((n) =>
    String(n || '').toLowerCase()
  );
  return {
    remote: names.filter((n) => REMOTE_TOOLS.includes(n)),
    scripts: names.filter((n) => SCRIPT_TOOL_PATTERNS.some((p) => n.includes(p))),
    remoteSession: Boolean(result?.remote),
    vm: Boolean(result?.vm),
  };
}

async function scanTools() {
  const result = await runScan();
  if (!result) return;
  const found = classifyScan(result);
  environment = { is_virtual_machine: found.vm, remote_session: found.remoteSession };
  if (!workLoggedIn()) return;
  const findings = [];
  if (found.remote.length) {
    findings.push('remote-control software');
    queueAlert('REMOTE_CONTROL', `Remote-control software is running: ${found.remote.join(', ')}.`, { processes: found.remote }, hourKey());
  }
  if (found.remoteSession) {
    findings.push('a Remote Desktop session');
    queueAlert('REMOTE_CONTROL', 'The laptop is being used through a Remote Desktop session.', {}, `rdp:${hourKey()}`);
  }
  if (found.scripts.length) {
    findings.push('an auto-click / anti-idle tool');
    queueAlert('SCRIPT_TOOL', `Auto-click / anti-idle tool is running: ${found.scripts.join(', ')}.`, { processes: found.scripts }, hourKey());
  }
  if (found.vm) {
    queueAlert('VIRTUAL_MACHINE', 'WorkPulse is running inside a virtual machine.', {}, dayKey());
  }
  // Quiet — findings are queued as alerts only; no laptop sound.
}

// ---------------------------------------------------------------- start with Windows

function ensureStartWithWindows() {
  if (!app.isPackaged || process.platform !== 'win32') return;
  try {
    const opts = { path: process.execPath, args: ['--hidden'] };
    if (app.getLoginItemSettings(opts).openAtLogin) return;
    app.setLoginItemSettings({ ...opts, openAtLogin: true, openAsHidden: true });
    if (workLoggedIn()) {
      queueAlert('STARTUP_DISABLED', '"Start with Windows" was switched off for WorkPulse; it was switched back on.', {}, dayKey());
    }
  } catch (err) {
    console.warn('[guard] start-with-Windows check failed:', err);
  }
}

// ---------------------------------------------------------------- watchdog (Windows, installed app)

const WATCHDOG_SCRIPT = `
param([int]$AppPid, [string]$Exe, [string]$Flag, [int]$Poll, [int]$Grace)
while ($true) {
  Start-Sleep -Seconds $Poll
  if (Test-Path -LiteralPath $Flag) { exit }
  if (Get-Process -Id $AppPid -ErrorAction SilentlyContinue) { continue }
  # App is gone. Wait so a Windows shutdown/sign-out can end this process first.
  Start-Sleep -Seconds $Grace
  if (Test-Path -LiteralPath $Flag) { exit }
  Start-Process -FilePath $Exe -ArgumentList '--hidden', '--restarted-by-guard'
  exit
}
`;

function watchdogSupported() {
  return process.platform === 'win32' && app.isPackaged;
}

function startWatchdog() {
  if (!watchdogSupported() || (watchdog && watchdog.exitCode === null)) return;
  try {
    const script = dataPath('workpulse-guard.ps1');
    fs.writeFileSync(script, WATCHDOG_SCRIPT);
    const child = spawn(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', script,
        '-AppPid', String(process.pid), '-Exe', process.execPath,
        '-Flag', disarmFlagPath(), '-Poll', String(WATCHDOG_POLL_SECONDS), '-Grace', String(WATCHDOG_GRACE_SECONDS)],
      { detached: true, windowsHide: true, stdio: 'ignore' }
    );
    child.on('error', (err) => console.warn('[guard] watchdog failed to start:', err));
    child.on('exit', () => {
      if (watchdog === child) watchdog = null;
      // Watchdog stopped while still armed → restart quietly (no sound, no Meeting/Lunch prompt).
      if (armed) {
        setTimeout(() => armed && startWatchdog(), 2000);
      }
    });
    child.unref();
    watchdog = child;
  } catch (err) {
    console.warn('[guard] watchdog failed:', err);
  }
}

function arm() {
  if (armed) return;
  armed = true;
  try {
    fs.rmSync(disarmFlagPath(), { force: true });
  } catch {
    // ignore
  }
  startWatchdog();
}

/** Legitimate stop (work logout, update, shutdown): the watchdog exits quietly. */
function disarm() {
  armed = false;
  if (!watchdogSupported()) return;
  try {
    fs.writeFileSync(disarmFlagPath(), String(Date.now()));
  } catch {
    // ignore
  }
}

// ---------------------------------------------------------------- public API

/** Call whenever the renderer reports the session (signed in / work-logged-in). */
function syncWithSession() {
  if (workLoggedIn()) arm();
  else disarm();
}

/** Server policy for the signed-in employee (from GET /guard/policy). */
function setPolicy(next) {
  const prevPerHour = policy.checks_per_hour;
  policy = { ...DEFAULT_POLICY, ...(next || {}) };
  if (policy.track_breaks !== false) {
    deps.setIdleBreakStartSeconds(Math.max(1, Number(policy.idle_break_minutes) || 10) * 60);
  }
  if (prevPerHour !== policy.checks_per_hour) scheduleNextCheck();
}

function getEnvironment() {
  return { ...environment };
}

function startGuard(options) {
  deps = { ...deps, ...options };
  clearLegacyAlarmFiles();
  scheduleNextCheck();
  if (!activityTimer) {
    activityTimer = setInterval(() => {
      try {
        sampleActivity();
      } catch (err) {
        console.warn('[guard] activity sample failed:', err);
      }
    }, ACTIVITY_SAMPLE_MS);
  }
  if (!scanTimer) {
    scanTimer = setInterval(() => {
      scanTools().catch(() => undefined);
      ensureStartWithWindows();
    }, SCAN_INTERVAL_MS);
    setTimeout(() => scanTools().catch(() => undefined), 30_000);
  }
  // Windows shutdown / sign-out is not the employee stopping the app.
  powerMonitor.on('shutdown', disarm);
  syncWithSession();
}

module.exports = {
  startGuard,
  syncWithSession,
  setPolicy,
  getEnvironment,
  drainAlerts,
  requeueAlerts,
  disarm,
  runPresenceCheck,
  classifyScan,
  SCAN_SCRIPT,
  WATCHDOG_SCRIPT,
};
