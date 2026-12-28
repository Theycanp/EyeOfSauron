#!/usr/bin/env bash
set -euo pipefail

install_root=${EOS_INSTALL_ROOT:-/opt/eyeofsauron}
config_path=${ARGUS_CONFIG:-/etc/argus/config.toml}
service_user=${ARGUS_SERVICE_USER:-argus}
python_bin=${ARGUS_PYTHON:-/usr/bin/python3}
pause_seconds=${ARGUS_HEALTH_PAUSE_SECONDS:-5}
wait_seconds=0
stable_seconds=0
source_age_multiplier=4
minimum_source_age=300
max_pending=1000
check_admin=1
status_options=()

usage() {
  echo "usage: $0 [--wait-seconds N] [--stable-seconds N] [--source-age-multiplier N] [--minimum-source-age N] [--max-pending N] [--skip-admin] [--quiet-success] [--watchdog]" >&2
  echo "exit status: 0 healthy, 1 unhealthy, 2 wrong usage, 3 the state could not be read" >&2
}

while (($#)); do
  case "$1" in
    --wait-seconds) wait_seconds=$2; shift 2 ;;
    --stable-seconds) stable_seconds=$2; shift 2 ;;
    --source-age-multiplier) source_age_multiplier=$2; shift 2 ;;
    --minimum-source-age) minimum_source_age=$2; shift 2 ;;
    --max-pending) max_pending=$2; shift 2 ;;
    --skip-admin) check_admin=0; shift ;;
    --quiet-success|--watchdog) status_options+=("$1"); shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
done
for value in "$wait_seconds" "$stable_seconds" "$source_age_multiplier" "$minimum_source_age" "$max_pending" "$pause_seconds"; do
  [[ "$value" =~ ^[0-9]+$ && ${#value} -le 8 ]] || {
    echo "health gate numeric options must be non-negative integers below 100000000" >&2
    exit 2
  }
done

current_root="$install_root/current"
if [[ ! -d "$current_root/src/argus" ]]; then
  echo "health gate: current release is missing under $current_root" >&2
  exit 1
fi

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
status_file="$work/status.json"
report_file="$work/report.json"
last_error="health gate did not run"
instance=""

as_service_user() {
  timeout --kill-after=5 20 setpriv --reuid="$service_user" --regid="$service_user" --init-groups env \
    PYTHONPATH="$current_root/src" PYTHONDONTWRITEBYTECODE=1 "$python_bin" "$@"
}

# 0 healthy, 1 unhealthy, 3 unknown; sets last_error and instance.
probe() {
  local result=0 http_status
  : >"$report_file"
  if ! systemctl is-active --quiet argus; then
    last_error="argus.service is not active"
    return 1
  fi
  if ! as_service_user -m argus --config "$config_path" status --json >"$status_file"; then
    last_error="argus status command failed"
    return 3
  fi
  instance=$(sed -n 's/^ *"instance_id": "\([0-9A-Za-z-]*\)".*/\1/p' "$status_file" | head -n 1)
  as_service_user "$current_root/scripts/operations/check_status.py" \
    --status-file - \
    --config "$config_path" \
    --source-age-multiplier "$source_age_multiplier" \
    --minimum-source-age "$minimum_source_age" \
    --max-pending "$max_pending" "${status_options[@]}" <"$status_file" >"$report_file" || result=$?
  if ((result)); then
    last_error="persisted status failed the reliability gate"
    ((result == 3)) && return 3
    return 1
  fi
  ((check_admin)) || return 0
  if ! systemctl is-active --quiet argus-admin; then
    last_error="argus-admin.service is not active"
    return 1
  fi
  http_status=$(curl --silent --show-error --output /dev/null \
    --write-out '%{http_code}' --max-time 5 http://127.0.0.1:18080/api/health || true)
  if [[ "$http_status" != 200 && "$http_status" != 401 ]]; then
    last_error="argus-admin health endpoint returned HTTP ${http_status:-000}"
    return 1
  fi
}

# A release that crashes after a minute, or restarts all the time, answers well
# once in a while. It passes only when one and the same process stays healthy.
deadline=$((SECONDS + wait_seconds))
stable_since=-1
stable_instance=""
while :; do
  result=0
  probe || result=$?
  if ((result == 0)); then
    if ((stable_since < 0)) || [[ "$instance" != "$stable_instance" ]]; then
      stable_since=$SECONDS
      stable_instance=$instance
    fi
    if ((SECONDS - stable_since >= stable_seconds)); then
      cat "$report_file"
      exit 0
    fi
    last_error="healthy for only $((SECONDS - stable_since)) of $stable_seconds seconds"
  else
    stable_since=-1
  fi
  if ((SECONDS >= deadline)); then
    cat "$report_file"
    echo "health gate: $last_error" >&2
    ((result == 3)) && exit 3
    exit 1
  fi
  sleep "$pause_seconds"
done
