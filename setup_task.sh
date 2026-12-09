#!/usr/bin/env bash
# Linux scheduled task for Xidian campus auto-login
#
# Install (from this folder):
#   bash setup_task.sh
#   bash setup_task.sh --method cron
#   bash setup_task.sh --method systemd
# Uninstall:
#   bash setup_task.sh --uninstall
# Custom time (24h HH:MM):
#   bash setup_task.sh --at 00:58
#
# Default schedule: day 1 of every month at 01:00

set -euo pipefail

TASK_NAME="xidian-autologin"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/auto_login.py"
METHOD="auto"
AT="01:00"
UNINSTALL=0

usage() {
  cat <<'EOF'
Usage: bash setup_task.sh [options]

Options:
  --method auto|cron|systemd   How to schedule (default: auto)
  --at HH:MM                   Start time, 24h (default: 01:00)
  --uninstall                  Remove the task
  -h, --help                   Show this help

Examples:
  bash setup_task.sh
  bash setup_task.sh --method cron --at 00:58
  bash setup_task.sh --uninstall
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --method) METHOD="$2"; shift 2 ;;
    --at) AT="$2"; shift 2 ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

if [[ ! -f "$SCRIPT" ]]; then
  echo "Missing $SCRIPT" >&2
  exit 1
fi

if [[ ! "$AT" =~ ^([01]?[0-9]|2[0-3]):([0-5][0-9])$ ]]; then
  echo "--at must be HH:MM 24h, e.g. 01:00 or 00:58 (got: $AT)" >&2
  exit 1
fi
HOUR="${AT%%:*}"
MINUTE="${AT#*:}"
HOUR=$((10#$HOUR))
MINUTE=$((10#$MINUTE))
CRON_TIME="$(printf '%d %d' "$MINUTE" "$HOUR")"
# systemd OnCalendar: *-*-01 01:00:00
ON_CALENDAR="$(printf '*-*-01 %02d:%02d:00' "$HOUR" "$MINUTE")"

find_python() {
  local cand
  for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
      command -v "$cand"
      return 0
    fi
  done
  return 1
}

if ! PYTHON="$(find_python)"; then
  echo "Python 3 not found in PATH" >&2
  exit 1
fi

# Prefer user systemd when available (no root needed)
detect_method() {
  if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    echo systemd
  elif command -v crontab >/dev/null 2>&1; then
    echo cron
  else
    echo none
  fi
}

uninstall_cron() {
  if command -v crontab >/dev/null 2>&1; then
    local tmp
    tmp="$(mktemp)"
    crontab -l 2>/dev/null | grep -vF "$SCRIPT" | grep -vF "$TASK_NAME" >"$tmp" || true
    crontab "$tmp"
    rm -f "$tmp"
    echo "Removed cron entries for $TASK_NAME (if any)"
  fi
}

uninstall_systemd() {
  local unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  systemctl --user disable --now "${TASK_NAME}.timer" 2>/dev/null || true
  rm -f "$unit_dir/${TASK_NAME}.service" "$unit_dir/${TASK_NAME}.timer"
  systemctl --user daemon-reload 2>/dev/null || true
  echo "Removed user systemd units for $TASK_NAME (if any)"
}

install_cron() {
  local line="# $TASK_NAME monthly reconnect
$CRON_TIME 1 * * \"$PYTHON\" \"$SCRIPT\" --once >> \"$HERE/login.log\" 2>&1"
  # Also remove old lines first
  uninstall_cron
  local tmp
  tmp="$(mktemp)"
  (crontab -l 2>/dev/null || true) >"$tmp"
  echo "$line" >>"$tmp"
  crontab "$tmp"
  rm -f "$tmp"
  echo "Installed cron job:"
  echo "  $CRON_TIME 1 * * \"$PYTHON\" \"$SCRIPT\" --once"
  echo "  (minute hour day month weekday — day 1 every month at $AT)"
}

install_systemd() {
  local unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  mkdir -p "$unit_dir"

  cat >"$unit_dir/${TASK_NAME}.service" <<EOF
[Unit]
Description=Xidian campus network auto-login (srun)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory=$HERE
ExecStart=$PYTHON $SCRIPT --once
SuccessExitStatus=0 1
EOF

  # Re-write ExecStart with proper systemd quoting if paths contain spaces
  if [[ "$HERE" == *" "* || "$PYTHON" == *" "* || "$SCRIPT" == *" "* ]]; then
    cat >"$unit_dir/${TASK_NAME}.service" <<EOF
[Unit]
Description=Xidian campus network auto-login (srun)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory="$HERE"
ExecStart="$PYTHON" "$SCRIPT" --once
SuccessExitStatus=0 1
EOF
  fi

  cat >"$unit_dir/${TASK_NAME}.timer" <<EOF
[Unit]
Description=Run Xidian campus auto-login on day 1 each month at $AT

[Timer]
OnCalendar=$ON_CALENDAR
# Catch up if the machine was asleep/off at the scheduled time
Persistent=true
# Try a bit early if the system resumes near the boundary
AccuracySec=1min

[Install]
WantedBy=timers.target
EOF

  systemctl --user daemon-reload
  systemctl --user enable --now "${TASK_NAME}.timer"
  echo "Installed user systemd timer:"
  echo "  OnCalendar=$ON_CALENDAR"
  echo "  Persistent=true (missed runs are caught up after boot)"
  echo "  Check: systemctl --user list-timers | grep $TASK_NAME"
  echo "  Note : for timers to run while logged out, enable lingering:"
  echo "         sudo loginctl enable-linger $USER"
}

if [[ "$UNINSTALL" -eq 1 ]]; then
  uninstall_cron
  uninstall_systemd
  echo "Uninstall done."
  exit 0
fi

if [[ "$METHOD" == "auto" ]]; then
  METHOD="$(detect_method)"
fi

echo "Python  : $PYTHON"
echo "Script  : $SCRIPT"
echo "Schedule: day 1 of every month at $AT"
echo "Method  : $METHOD"

case "$METHOD" in
  cron) install_cron ;;
  systemd) install_systemd ;;
  none)
    echo "Neither systemctl --user nor crontab found." >&2
    echo "Install cronie/cron, or use systemd." >&2
    exit 1
    ;;
  *)
    echo "Unknown --method: $METHOD (use auto|cron|systemd)" >&2
    exit 1
    ;;
esac

echo ""
echo "Done. Test now with:"
echo "  $PYTHON $SCRIPT --once -v"
echo "Or trigger the job once:"
if [[ "$METHOD" == "systemd" ]]; then
  echo "  systemctl --user start ${TASK_NAME}.service"
else
  echo "  $PYTHON $SCRIPT --once"
fi
echo ""
echo "IPv6 refresh needs passwordless sudo (Linux):"
echo "  sudo cp \"$HERE/examples/sudoers.xidian-autologin\" /etc/sudoers.d/xidian-autologin"
echo "  # then replace YOUR_USER in that file with: $USER"
