#!/usr/bin/env bash
# Restarts the engine when it has stopped, no longer answers or asks no source
# for anything. A lost network, failing sources or a full queue are no reason:
# a restart would only delay the messages that report them.
set -euo pipefail

failure_limit=${ARGUS_WATCHDOG_FAILURE_LIMIT:-3}
runtime_directory=${ARGUS_WATCHDOG_RUNTIME_DIR:-/run/argus-watchdog}
health_gate=${ARGUS_HEALTH_GATE:-/opt/eyeofsauron/current/scripts/operations/health-gate.sh}
install_root=${EOS_INSTALL_ROOT:-/opt/eyeofsauron}
state_directory=${ARGUS_STATE_DIRECTORY:-/var/lib/argus}
service_user=${ARGUS_SERVICE_USER:-argus}
console_url=${ARGUS_CONSOLE_URL-http://127.0.0.1:18080/}
# Tests name a harmless replacement and then need no root.
systemctl_command=${ARGUS_WATCHDOG_SYSTEMCTL:-systemctl}

if ((EUID != 0)) && [[ "$systemctl_command" == systemctl ]]; then
  echo "watchdog must run as root" >&2
  exit 2
fi
if [[ ! "$failure_limit" =~ ^[1-9][0-9]*$ ]]; then
  echo "ARGUS_WATCHDOG_FAILURE_LIMIT must be a positive integer" >&2
  exit 2
fi

install -d -m 0750 "$runtime_directory"
counter_file="$runtime_directory/failures"
report_file="$runtime_directory/report"
lock_file="$runtime_directory/lock"
exec 9>"$lock_file"
flock -n 9 || exit 0

# Hold a shared release lock through the check/restart so planned activation
# cannot race a self-healing restart. Read-only open works under ProtectSystem.
exec 8<"$install_root/.release.lock"
flock -s -n 8 || exit 0

check() {
  "$health_gate" --wait-seconds "$1" --source-age-multiplier 5 --skip-admin --quiet-success --watchdog 2>&1
}

# The same report every two minutes hides the first one that is different.
say_if_new() {
  [[ "$1" == "$(cat "$report_file" 2>/dev/null || true)" ]] || [[ -z "$1" ]] || printf '%s\n' "$1" >&2
  printf '%s\n' "$1" >"$report_file"
}

# The engine reads this when it starts, to tell the owner what happened.
record_restart() {
  local writer=(sh -c 'umask 077; { tail -n 49 "$1" 2>/dev/null; cat; } >"$1.tmp" && mv -f "$1.tmp" "$1"' sh
    "$state_directory/watchdog-restarts.jsonl")
  ((EUID != 0)) || writer=(setpriv --reuid="$service_user" --regid="$service_user" --init-groups "${writer[@]}")
  printf '{"at": %s, "reason": "%s"}\n' "$(date +%s)" "$1" | "${writer[@]}" ||
    echo "argus watchdog could not record the restart" >&2
}

# The console is a process of its own. One that hangs still looks active to systemd.
check_console() {
  [[ -n "$console_url" ]] && "$systemctl_command" is-active --quiet argus-admin || return 0
  local misses=0 file="$runtime_directory/console-failures"
  if curl -fsS -m 10 -o /dev/null "$console_url" 2>/dev/null; then
    printf '0\n' >"$file"
    return 0
  fi
  [[ ! -r "$file" ]] || read -r misses <"$file" || misses=0
  [[ "$misses" =~ ^[0-9]+$ ]] || misses=0
  misses=$((misses + 1))
  echo "argus-admin does not answer ${misses}/${failure_limit}" >&2
  if ((misses >= failure_limit)); then
    misses=0
    "$systemctl_command" restart argus-admin || true
  fi
  printf '%s\n' "$misses" >"$file"
}
check_console

result=0
report=$(check 0) || result=$?
say_if_new "$report"
if ((result == 0)); then
  printf '0\n' >"$counter_file"
  exit 0
fi
if ((result == 3)); then
  # A busy machine or a locked database: unknown is not the same as broken.
  exit 1
fi

failures=0
if [[ -r "$counter_file" ]]; then
  read -r failures <"$counter_file" || failures=0
fi
[[ "$failures" =~ ^[0-9]+$ ]] || failures=0
failures=$((failures + 1))
printf '%s\n' "$failures" >"$counter_file"
echo "argus watchdog failure ${failures}/${failure_limit}" >&2

if ((failures < failure_limit)); then
  exit 1
fi

printf '0\n' >"$counter_file"
reason=stuck
"$systemctl_command" is-active --quiet argus || reason=stopped
record_restart "$reason"
# After a crash loop systemd refuses every start until its counter is cleared.
"$systemctl_command" reset-failed argus || true
"$systemctl_command" restart argus
if ! report=$(check 90); then
  printf '%s\n' "$report" >&2
  echo "argus watchdog restart did not restore health" >&2
  exit 1
fi
