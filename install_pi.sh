#!/usr/bin/env bash
# Idempotent installer for graham-pi: backs up ~/pi_display_clean.py, installs
# Evil-Trivia/rgb-led-matrix-display, sets up deskthing-matrix.service +
# subway-clock-agent.service, writes narrow sudoers rule, and optionally saves
# the Evil Trivia device pairing token (--token <TOKEN>).
set -euo pipefail

REPO_URL="https://github.com/Evil-Trivia/rgb-led-matrix-display.git"
REPO_DIR="/home/grahamlitten/rgb-led-matrix-display"
CFG_DIR="/home/grahamlitten/.config/subway-clock"
CFG_FILE="${CFG_DIR}/config.json"
TOKEN=""
API_BASE="https://patreonauth-vapvabofwq-uc.a.run.app"
RTDB_URL="https://eviltrivia-47664-default-rtdb.firebaseio.com"
FIREBASE_INIT_URL="https://eviltrivia.com/__/firebase/init.json"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --token)
      TOKEN="${2:-}"
      shift 2
      ;;
    --api-base)
      API_BASE="${2:-}"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

# 1. Backup standalone April script if present and not yet backed up.
if [[ -f /home/grahamlitten/pi_display_clean.py && ! -f /home/grahamlitten/pi_display_clean.py.apr2026.bak ]]; then
  cp /home/grahamlitten/pi_display_clean.py /home/grahamlitten/pi_display_clean.py.apr2026.bak
  echo "Backed up /home/grahamlitten/pi_display_clean.py"
fi

# 2. Clone or update the repo.
if [[ -d "${REPO_DIR}/.git" ]]; then
  git -C "${REPO_DIR}" remote set-url origin "${REPO_URL}"
  git -C "${REPO_DIR}" fetch origin main
  git -C "${REPO_DIR}" reset --hard origin/main
else
  git clone "${REPO_URL}" "${REPO_DIR}"
fi
chmod +x "${REPO_DIR}/pi_display_clean.py" "${REPO_DIR}/clock_agent.py" "${REPO_DIR}/install_pi.sh"

# 3. Verify Python dependencies (only install if missing).
if ! python3 -c "import requests, flask, flask_cors" >/dev/null 2>&1; then
  sudo pip3 install requests flask flask-cors --break-system-packages
fi

# 4. Save device token if passed.
mkdir -p "${CFG_DIR}"
chmod 700 "${CFG_DIR}"
if [[ -n "${TOKEN}" ]]; then
  SC_API_BASE="${API_BASE}" SC_TOKEN="${TOKEN}" SC_RTDB_URL="${RTDB_URL}" SC_INIT_URL="${FIREBASE_INIT_URL}" SC_CFG_FILE="${CFG_FILE}" python3 - << 'EOF'
import json, os, urllib.request
api_key = ""
try:
    with urllib.request.urlopen(os.environ["SC_INIT_URL"], timeout=10) as resp:
        api_key = json.loads(resp.read().decode("utf-8")).get("apiKey", "")
except Exception:
    pass
cfg = {
    "apiBase": os.environ["SC_API_BASE"],
    "deviceToken": os.environ["SC_TOKEN"],
    "rtdbUrl": os.environ["SC_RTDB_URL"],
    "firebaseInitUrl": os.environ["SC_INIT_URL"],
    "firebaseApiKey": api_key,
}
cfg_file = os.environ["SC_CFG_FILE"]
with open(cfg_file, "w", encoding="utf-8") as fp:
    json.dump(cfg, fp, indent=2)
os.chmod(cfg_file, 0o600)
EOF
  echo "Saved pairing config to ${CFG_FILE}"
fi

# 5. Install narrow sudoers rule for clock_agent.py allowlisted commands only.
TMP_SUDO="$(mktemp)"
cat << 'EOF' > "${TMP_SUDO}"
grahamlitten ALL=(root) NOPASSWD: /bin/systemctl restart deskthing-matrix.service
grahamlitten ALL=(root) NOPASSWD: /bin/systemctl restart subway-clock-agent.service
grahamlitten ALL=(root) NOPASSWD: /usr/bin/nmcli connection up piwifi
grahamlitten ALL=(root) NOPASSWD: /usr/bin/nmcli connection up Google-Guest-Legacy
grahamlitten ALL=(root) NOPASSWD: /sbin/reboot
EOF
sudo visudo -cf "${TMP_SUDO}"
sudo install -m 0440 -o root -g root "${TMP_SUDO}" /etc/sudoers.d/deskthing-matrix
rm -f "${TMP_SUDO}"

# 6. Install and restart systemd units.
sudo cp "${REPO_DIR}/systemd/deskthing-matrix.service" /etc/systemd/system/deskthing-matrix.service
sudo cp "${REPO_DIR}/systemd/subway-clock-agent.service" /etc/systemd/system/subway-clock-agent.service
sudo systemctl daemon-reload
sudo systemctl enable deskthing-matrix.service subway-clock-agent.service
sudo systemctl restart deskthing-matrix.service subway-clock-agent.service

# 7. Ensure user lingering is on so rpi-connect survives reboots without desktop login.
sudo loginctl enable-linger grahamlitten || true

echo "Install complete!"
sudo systemctl --no-pager --lines=0 status deskthing-matrix.service subway-clock-agent.service | grep -E "●|Active:" || true
