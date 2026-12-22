#!/usr/bin/env python3
"""
Outbound cloud & GitHub sync agent for graham-pi (runs as user `grahamlitten`).

Connects strictly outbound over HTTPS so it works through Google-Guest-Legacy
client isolation with zero inbound ports:
  1. Exchanges its local device token (~/.config/subway-clock/config.json) once
     every ~50 minutes at patreonAuth POST /subway-clock/device-token for a
     short-lived Firebase custom token scoped to `device-graham-pi`.
  2. Streams Firebase Realtime Database SSE updates on /subwayClock.json (<1s
     latency) and writes `state` atomically to /tmp/subway_clock_state.json for
     pi_display_clean.py (running as `daemon`).
  3. Sends periodic heartbeats to /subwayClock/status.json.
  4. Executes only strictly allowlisted command verbs from /subwayClock/command
     and writes acks to /subwayClock/commandAck.json.
"""

import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse

import requests

CONFIG_PATH = os.environ.get(
    'SUBWAY_CLOCK_CONFIG',
    os.path.expanduser('~/.config/subway-clock/config.json'),
)
REPO_DIR = os.environ.get(
    'SUBWAY_CLOCK_REPO_DIR',
    os.path.expanduser('~/rgb-led-matrix-display'),
)
STATE_PATH = os.environ.get('SUBWAY_CLOCK_STATE_PATH', '/tmp/subway_clock_state.json')
RUNTIME_PATH = os.environ.get('SUBWAY_CLOCK_RUNTIME_PATH', '/tmp/subway_clock_runtime.json')
REFRESH_TRIGGER_PATH = os.environ.get('SUBWAY_CLOCK_REFRESH_PATH', '/tmp/subway_clock_refresh')
CALENDAR_PATH = os.environ.get('SUBWAY_CLOCK_CALENDAR_PATH', '/tmp/subway_clock_calendar.json')
LAST_CMD_PATH = os.path.expanduser('~/.config/subway-clock/last_command_id')

TOKEN_REFRESH_SEC = 50 * 60
HEARTBEAT_SEC = 30
FALLBACK_POLL_SEC = 60
AUTO_UPDATE_CHECK_SEC = 300
CALENDAR_SYNC_SEC = 300
ALLOWED_WIFI_PROFILES = frozenset({'piwifi', 'Google-Guest-Legacy'})
SAFE_CMD_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,80}$')


def atomic_write_json(path, payload, mode=0o644):
    directory = os.path.dirname(path) or '/tmp'
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.sca_', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fp:
            json.dump(payload, fp, separators=(',', ':'))
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def run_cmd(args, cwd=None, timeout=30):
    res = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return res.returncode, (res.stdout or '').strip(), (res.stderr or '').strip()


def current_git_info():
    if not os.path.isdir(os.path.join(REPO_DIR, '.git')):
        return '', ''
    rc, out, _ = run_cmd(['git', 'log', '-1', '--format=%h%n%s'], cwd=REPO_DIR, timeout=5)
    if rc != 0 or not out:
        return '', ''
    parts = out.split('\n', 1)
    return parts[0].strip(), (parts[1].strip() if len(parts) > 1 else '')[:120]


def current_wifi_info():
    ssid = ''
    ip = ''
    rc, out, _ = run_cmd(['nmcli', '-t', '-f', 'ACTIVE,SSID', 'dev', 'wifi'], timeout=5)
    if rc == 0:
        for line in out.splitlines():
            if line.startswith('yes:'):
                ssid = line.split(':', 1)[1].strip()
                break
    rc, out, _ = run_cmd(['hostname', '-I'], timeout=5)
    if rc == 0 and out:
        for tok in out.split():
            if '.' in tok:
                ip = tok
                break
    return ssid, ip


def load_last_command_id():
    try:
        with open(LAST_CMD_PATH, 'r', encoding='utf-8') as fp:
            return fp.read().strip()
    except OSError:
        return ''


def save_last_command_id(cmd_id):
    os.makedirs(os.path.dirname(LAST_CMD_PATH), exist_ok=True)
    with open(LAST_CMD_PATH, 'w', encoding='utf-8') as fp:
        fp.write(str(cmd_id))


def read_runtime():
    try:
        with open(RUNTIME_PATH, 'r', encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return {}


class ClockAgent:
    def __init__(self, cfg):
        self.api_base = str(cfg['apiBase']).rstrip('/')
        self.device_token = str(cfg['deviceToken']).strip()
        self.rtdb_url = str(cfg['rtdbUrl']).rstrip('/')
        self.firebase_init_url = str(cfg.get('firebaseInitUrl') or 'https://eviltrivia.com/__/firebase/init.json').strip()
        self.firebase_api_key = str(cfg.get('firebaseApiKey') or '').strip()
        self.lock = threading.Lock()
        self.id_token = ''
        self.token_obtained_at = 0.0
        self.cached_root = {}
        self.last_cmd_id = load_last_command_id()
        self.last_auto_update_check = 0.0
        self.last_calendar_sync = 0.0
        self.last_calendar_version = None
        self.started_at = time.time()
        self._active_resp = None

    def ensure_id_token(self, force=False):
        with self.lock:
            if not force and self.id_token and (time.time() - self.token_obtained_at) < TOKEN_REFRESH_SEC:
                return self.id_token
        r = requests.post(
            f'{self.api_base}/subway-clock/device-token',
            headers={'Authorization': f'Bearer {self.device_token}'},
            timeout=15,
        )
        r.raise_for_status()
        custom_token = r.json()['customToken']
        api_key = self.firebase_api_key or str(r.json().get('firebaseApiKey') or '').strip()
        if not api_key:
            init_r = requests.get(self.firebase_init_url, timeout=10)
            init_r.raise_for_status()
            api_key = str(init_r.json().get('apiKey') or '').strip()
            self.firebase_api_key = api_key
        ex = requests.post(
            f'https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken?key={urllib.parse.quote(api_key)}',
            json={'token': custom_token, 'returnSecureToken': True},
            timeout=15,
        )
        ex.raise_for_status()
        id_token = ex.json()['idToken']
        with self.lock:
            self.id_token = id_token
            self.token_obtained_at = time.time()
        print('Authenticated as device-graham-pi')
        return id_token

    def rtdb_patch(self, path, payload):
        tok = self.ensure_id_token()
        url = f'{self.rtdb_url}/{path.lstrip("/")}.json?auth={urllib.parse.quote(tok)}'
        r = requests.patch(url, json=payload, timeout=12)
        if r.status_code == 401:
            tok = self.ensure_id_token(force=True)
            url = f'{self.rtdb_url}/{path.lstrip("/")}.json?auth={urllib.parse.quote(tok)}'
            r = requests.patch(url, json=payload, timeout=12)
        r.raise_for_status()

    def rtdb_get(self, path):
        tok = self.ensure_id_token()
        url = f'{self.rtdb_url}/{path.lstrip("/")}.json?auth={urllib.parse.quote(tok)}'
        r = requests.get(url, timeout=12)
        if r.status_code == 401:
            tok = self.ensure_id_token(force=True)
            url = f'{self.rtdb_url}/{path.lstrip("/")}.json?auth={urllib.parse.quote(tok)}'
            r = requests.get(url, timeout=12)
        r.raise_for_status()
        return r.json()

    def apply_patch(self, rel_path, data, is_patch=False):
        parts = [p for p in str(rel_path or '/').split('/') if p]
        with self.lock:
            if not parts:
                if is_patch and isinstance(data, dict) and isinstance(self.cached_root, dict):
                    self.cached_root.update(data)
                else:
                    self.cached_root = data if isinstance(data, dict) else {}
            else:
                cur = self.cached_root
                for key in parts[:-1]:
                    nxt = cur.get(key)
                    if not isinstance(nxt, dict):
                        nxt = {}
                        cur[key] = nxt
                    cur = nxt
                leaf = parts[-1]
                if data is None:
                    cur.pop(leaf, None)
                elif is_patch and isinstance(data, dict) and isinstance(cur.get(leaf), dict):
                    cur[leaf].update(data)
                else:
                    cur[leaf] = data
            state = self.cached_root.get('state')
            command = self.cached_root.get('command')
        if isinstance(state, dict) and (not parts or parts[0] == 'state'):
            atomic_write_json(STATE_PATH, state, mode=0o644)
            cal_ver = (state.get('calendar') or {}).get('version')
            if cal_ver is not None and cal_ver != self.last_calendar_version:
                self.last_calendar_version = cal_ver
                threading.Thread(target=self.sync_calendar, kwargs={'force': True}, daemon=True).start()
        if isinstance(command, dict) and (not parts or parts[0] == 'command'):
            self.maybe_handle_command(command)

    def ack_command(self, cmd_id, action, ok, message=''):
        try:
            self.rtdb_patch('subwayClock/commandAck', {
                'id': cmd_id,
                'action': action,
                'ok': bool(ok),
                'message': str(message)[:240],
                'atMs': int(time.time() * 1000),
            })
        except Exception as e:
            print(f'Failed to ack command {cmd_id}: {e}')

    def maybe_handle_command(self, cmd):
        cmd_id = str(cmd.get('id') or '').strip()
        action = str(cmd.get('action') or '').strip()
        if not cmd_id or not SAFE_CMD_ID_RE.match(cmd_id):
            return
        created_at = cmd.get('createdAtMs')
        if created_at is not None:
            try:
                if (time.time() * 1000) - float(created_at) > 5 * 60 * 1000:
                    return
            except (TypeError, ValueError):
                pass
        with self.lock:
            if cmd_id == self.last_cmd_id:
                return
            self.last_cmd_id = cmd_id
        save_last_command_id(cmd_id)
        threading.Thread(target=self.execute_command, args=(cmd_id, action, cmd), daemon=True).start()

    def _pull_and_restart(self):
        if not os.path.isdir(os.path.join(REPO_DIR, '.git')):
            return False, f'Repo not found at {REPO_DIR}'
        old_agent_hash = self._file_sha(os.path.join(REPO_DIR, 'clock_agent.py'))
        rc, _, err = run_cmd(['git', 'fetch', 'origin', 'main'], cwd=REPO_DIR, timeout=60)
        if rc != 0:
            return False, f'git fetch failed: {err}'
        rc, _, err = run_cmd(['git', 'reset', '--hard', 'origin/main'], cwd=REPO_DIR, timeout=30)
        if rc != 0:
            return False, f'git reset failed: {err}'
        sha, subj = current_git_info()
        rc, _, err = run_cmd(['sudo', '-n', '/bin/systemctl', 'restart', 'deskthing-matrix.service'], timeout=30)
        if rc != 0:
            return False, f'Pulled {sha}, restart failed: {err}'
        new_agent_hash = self._file_sha(os.path.join(REPO_DIR, 'clock_agent.py'))
        return True, f'Updated to {sha} ({subj})' + (' [agent_changed]' if new_agent_hash != old_agent_hash else '')

    @staticmethod
    def _file_sha(path):
        import hashlib
        try:
            with open(path, 'rb') as fp:
                return hashlib.sha256(fp.read()).hexdigest()
        except OSError:
            return ''

    def execute_command(self, cmd_id, action, cmd):
        print(f'Executing command {cmd_id}: {action}')
        if action == 'refresh_now':
            with open(REFRESH_TRIGGER_PATH, 'w', encoding='utf-8') as fp:
                fp.write(str(time.time()))
            try:
                os.chmod(REFRESH_TRIGGER_PATH, 0o644)
            except OSError:
                pass
            threading.Thread(target=self.sync_calendar, kwargs={'force': True}, daemon=True).start()
            self.ack_command(cmd_id, action, True, 'Refresh triggered')
            return
        if action == 'restart_display':
            rc, _, err = run_cmd(['sudo', '-n', '/bin/systemctl', 'restart', 'deskthing-matrix.service'], timeout=30)
            self.ack_command(cmd_id, action, rc == 0, 'Display restarted' if rc == 0 else err)
            return
        if action == 'pull_and_restart':
            ok, msg = self._pull_and_restart()
            self.ack_command(cmd_id, action, ok, msg)
            self.send_heartbeat()
            if ok and '[agent_changed]' in msg:
                time.sleep(1)
                run_cmd(['sudo', '-n', '/bin/systemctl', 'restart', 'subway-clock-agent.service'], timeout=15)
            return
        if action == 'rpi_connect_restart':
            rc, _, err = run_cmd(['systemctl', '--user', 'restart', 'rpi-connect'], timeout=15)
            self.ack_command(cmd_id, action, rc == 0, 'rpi-connect restarted' if rc == 0 else err)
            return
        if action == 'switch_wifi':
            ssid = str(cmd.get('ssid') or '').strip()
            if ssid not in ALLOWED_WIFI_PROFILES:
                self.ack_command(cmd_id, action, False, f'Profile {ssid!r} not in allowlist')
                return
            self.ack_command(cmd_id, action, True, f'Switching Wi-Fi to {ssid}...')
            time.sleep(1)
            run_cmd(['sudo', '-n', '/usr/bin/nmcli', 'connection', 'up', ssid], timeout=30)
            self._close_stream()
            return
        if action == 'reboot':
            self.ack_command(cmd_id, action, True, 'Rebooting Pi...')
            time.sleep(1)
            run_cmd(['sudo', '-n', '/sbin/reboot'], timeout=10)
            return
        self.ack_command(cmd_id, action, False, f'Unknown command: {action}')

    def send_heartbeat(self):
        runtime = read_runtime()
        ssid, ip = current_wifi_info()
        sha, subj = current_git_info()
        payload = {
            'online': True,
            'lastSeenMs': int(time.time() * 1000),
            'wifiSsid': ssid,
            'ip': ip,
            'gitSha': sha,
            'gitSubject': subj,
            'currentScreen': runtime.get('currentScreen', 'unknown'),
            'brightness': runtime.get('brightness', 60),
            'autoRotate': bool(runtime.get('autoRotate')),
            'feedsOnline': bool(runtime.get('feedsOnline')),
            'subwayHomeCount': runtime.get('subwayHomeCount', 0),
            'subwayFultonCount': runtime.get('subwayFultonCount', 0),
            'weatherTemp': runtime.get('weatherTemp'),
            'nflCount': runtime.get('nflCount', 0),
            'calendarCount': runtime.get('calendarCount', 0),
            'lastError': runtime.get('lastError', ''),
            'displayPid': runtime.get('displayPid'),
            'uptimeSec': runtime.get('uptimeSec', int(time.time() - self.started_at)),
            'agentUptimeSec': int(time.time() - self.started_at),
        }
        try:
            self.rtdb_patch('subwayClock/status', payload)
        except Exception as e:
            print(f'Heartbeat error: {e}')

    def maybe_auto_update(self):
        now = time.time()
        if (now - self.last_auto_update_check) < AUTO_UPDATE_CHECK_SEC:
            return
        self.last_auto_update_check = now
        with self.lock:
            enabled = bool((self.cached_root.get('state') or {}).get('autoUpdateFromGithub'))
        if not enabled or not os.path.isdir(os.path.join(REPO_DIR, '.git')):
            return
        rc, local_sha, _ = run_cmd(['git', 'rev-parse', 'HEAD'], cwd=REPO_DIR, timeout=5)
        rc2, remote_out, _ = run_cmd(['git', 'ls-remote', 'origin', 'refs/heads/main'], cwd=REPO_DIR, timeout=15)
        if rc == 0 and rc2 == 0 and remote_out:
            remote_sha = remote_out.split()[0]
            if remote_sha and local_sha and remote_sha != local_sha:
                print(f'Auto-update: {local_sha[:7]} -> {remote_sha[:7]}')
                self.maybe_handle_command({'id': f'auto_{remote_sha[:10]}', 'action': 'pull_and_restart'})

    def sync_calendar(self, force=False):
        now = time.time()
        if not force and (now - self.last_calendar_sync) < CALENDAR_SYNC_SEC:
            return
        self.last_calendar_sync = now
        try:
            url = f'{self.api_base}/subway-clock/device-calendar' + ('?force=1' if force else '')
            r = requests.get(url, headers={'Authorization': f'Bearer {self.device_token}'}, timeout=15)
            if r.status_code == 404:
                return
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict) and data.get('ok'):
                atomic_write_json(CALENDAR_PATH, {
                    'configured': bool(data.get('configured')),
                    'events': data.get('events') or [],
                    'lastError': data.get('lastError') or '',
                    'syncedAtMs': int(time.time() * 1000),
                }, mode=0o644)
        except Exception as e:
            print(f'Calendar sync error: {e}')

    def heartbeat_loop(self):
        while True:
            self.send_heartbeat()
            self.sync_calendar(force=False)
            self.maybe_auto_update()
            time.sleep(HEARTBEAT_SEC)

    def _close_stream(self):
        with self.lock:
            resp = self._active_resp
            self._active_resp = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass

    def stream_loop(self):
        backoff = 2
        while True:
            try:
                tok = self.ensure_id_token()
                url = f'{self.rtdb_url}/subwayClock.json?auth={urllib.parse.quote(tok)}'
                print('Connecting to Firebase RTDB SSE stream...')
                # chunk_size=1 is required: requests defaults to 512 bytes, which
                # stalls tiny RTDB SSE events for 30-75s waiting to fill the buffer.
                # Firebase sends keep-alive every 30s, so a 45s read timeout detects
                # dropped Wi-Fi links promptly.
                with requests.get(url, headers={'Accept': 'text/event-stream'}, stream=True, timeout=(15, 45)) as resp:
                    with self.lock:
                        self._active_resp = resp
                    if resp.status_code == 401:
                        self.ensure_id_token(force=True)
                        continue
                    resp.raise_for_status()
                    backoff = 2
                    event_name = None
                    for raw_bytes in resp.iter_lines(chunk_size=1, decode_unicode=False):
                        if not raw_bytes:
                            continue
                        raw_line = raw_bytes.decode('utf-8', errors='replace')
                        if raw_line.startswith('event:'):
                            event_name = raw_line[6:].strip()
                        elif raw_line.startswith('data:'):
                            raw_data = raw_line[5:].strip()
                            if event_name == 'auth_revoked':
                                print('RTDB auth expired; refreshing token...')
                                self.ensure_id_token(force=True)
                                break
                            if event_name in ('put', 'patch'):
                                msg = json.loads(raw_data)
                                self.apply_patch(msg.get('path', '/'), msg.get('data'), is_patch=(event_name == 'patch'))
            except Exception as e:
                print(f'SSE stream retry in {backoff}s: {e}')
                # Fallback single GET so updates still land if SSE is interrupted.
                try:
                    snap = self.rtdb_get('subwayClock')
                    if isinstance(snap, dict):
                        self.apply_patch('/', snap, is_patch=False)
                except Exception:
                    pass
                time.sleep(backoff)
                backoff = min(60, backoff * 2)
            finally:
                with self.lock:
                    self._active_resp = None


def main():
    while not os.path.exists(CONFIG_PATH):
        print(f'Waiting for pairing config at {CONFIG_PATH}...')
        time.sleep(15)
    with open(CONFIG_PATH, 'r', encoding='utf-8') as fp:
        cfg = json.load(fp)
    agent = ClockAgent(cfg)
    threading.Thread(target=agent.heartbeat_loop, daemon=True, name='heartbeat').start()
    agent.stream_loop()


if __name__ == '__main__':
    main()
