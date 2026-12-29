#!/bin/sh
# PID 1 entrypoint for the NAS Photos companion container.
# Reads or creates /state/secret as root (existing ./state folders from the pasted compose file
# belong to root), then drops privileges to dedicated UID/GID 10001:10001 (not nobody) before
# launching the local version proxy, log reader, and dumbpipe.
set -eu

TARGET="${TARGET:-127.0.0.1:2283}"
STATE_DIR="${STATE_DIR:-/state}"
SECRET_FILE="$STATE_DIR/secret"
RUN_DIR="/tmp/nasphotos-companion"
ADDR_FILE="$RUN_DIR/proxy.addr"
FIFO="$RUN_DIR/dumbpipe.fifo"
COMPANION_UID=10001
COMPANION_GID=10001

PROXY_PID=""
DP_PID=""
LOG_PID=""
SLEEP_PID=""
STOP=0

is_alive() {
  pid="$1"
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  if [ -r "/proc/$pid/status" ] && grep -Eq '^State:[[:space:]]*Z' "/proc/$pid/status" 2>/dev/null; then
    return 1
  fi
  return 0
}

cleanup() {
  STOP=1
  if [ -n "$SLEEP_PID" ]; then
    kill -TERM "$SLEEP_PID" 2>/dev/null || true
  fi
  if [ -n "$DP_PID" ] && kill -0 "$DP_PID" 2>/dev/null; then
    kill -TERM "$DP_PID" 2>/dev/null || true
  fi
  if [ -n "$PROXY_PID" ] && kill -0 "$PROXY_PID" 2>/dev/null; then
    kill -TERM "$PROXY_PID" 2>/dev/null || true
  fi
  # Wait for dumbpipe and proxy first so dumbpipe flushes final log lines and closes the FIFO cleanly.
  if [ -n "$DP_PID" ]; then wait "$DP_PID" 2>/dev/null || true; fi
  if [ -n "$PROXY_PID" ]; then wait "$PROXY_PID" 2>/dev/null || true; fi
  if [ -n "$LOG_PID" ] && kill -0 "$LOG_PID" 2>/dev/null; then
    kill -TERM "$LOG_PID" 2>/dev/null || true
  fi
  if [ -n "$LOG_PID" ]; then wait "$LOG_PID" 2>/dev/null || true; fi
  if [ -n "$SLEEP_PID" ]; then wait "$SLEEP_PID" 2>/dev/null || true; fi
  rm -rf "$RUN_DIR" 2>/dev/null || true
}

on_signal() {
  trap '' TERM INT
  cleanup
  exit 0
}

trap on_signal TERM INT

# Never touch anything else in /state (leaves legacy releases/, current, trying, etc. intact).
if [ -L "$SECRET_FILE" ]; then
  echo "Companion refused symlink $SECRET_FILE." >&2
  exit 1
fi
if [ -L "$SECRET_FILE.part" ]; then
  echo "Companion refused symlink $SECRET_FILE.part." >&2
  exit 1
fi

if [ -e "$SECRET_FILE" ] && [ ! -f "$SECRET_FILE" ]; then
  echo "Companion refused $SECRET_FILE: not a regular file." >&2
  exit 1
fi

# Generate a new key when /state/secret is absent or 0 bytes (e.g. power cut during creation),
# matching the previous companion. Never overwrite a non-empty file.
if [ ! -s "$SECRET_FILE" ]; then
  if ! (
    umask 077
    rm -f "$SECRET_FILE.part"
    head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$SECRET_FILE.part" \
      && mv -f "$SECRET_FILE.part" "$SECRET_FILE"
  ) 2>/dev/null; then
    rm -f "$SECRET_FILE.part" 2>/dev/null || true
    echo "Companion cannot create $SECRET_FILE (check permissions on ./state)." >&2
    exit 1
  fi
fi

# Never overwrite an existing secret file; read bounded bytes and fail clearly if unreadable or invalid.
if ! SECRET_KEY="$(head -c 129 "$SECRET_FILE" 2>/dev/null)"; then
  echo "Companion cannot read $SECRET_FILE (check file permissions on ./state/secret)." >&2
  exit 1
fi
# Command substitution strips trailing newlines; strip at most one trailing CR so embedded newlines fail validation.
CR="$(printf '\r')"
SECRET_KEY="${SECRET_KEY%"$CR"}"
if [ "$(printf '%s' "$SECRET_KEY" | wc -c)" -ne 64 ] \
  || ! printf '%s\n' "$SECRET_KEY" | grep -Eqx '[0-9a-fA-F]{64}'; then
  unset SECRET_KEY
  echo "Companion refused $SECRET_FILE: expected a 64-character hex key (contents not shown)." >&2
  exit 1
fi

# Private runtime directory owned by UID 10001 for the ephemeral loopback address file and log FIFO.
rm -rf "$RUN_DIR"
mkdir -p "$RUN_DIR"
chown "$COMPANION_UID:$COMPANION_GID" "$RUN_DIR"
chmod 700 "$RUN_DIR"
mkfifo "$FIFO"
chown "$COMPANION_UID:$COMPANION_GID" "$FIFO"
chmod 600 "$FIFO"

# 1. Start the local version-intercepting TCP proxy on a free loopback port without IROH_SECRET.
su-exec "$COMPANION_UID:$COMPANION_GID" \
  /usr/local/bin/companion-proxy --listen 127.0.0.1:0 --port-file "$ADDR_FILE" --target "$TARGET" &
PROXY_PID=$!

# Wait up to 5 seconds for the proxy to bind its free loopback port.
i=0
while [ ! -s "$ADDR_FILE" ] && [ "$i" -lt 50 ]; do
  if ! is_alive "$PROXY_PID"; then
    echo "Companion proxy exited before binding a loopback port." >&2
    cleanup
    exit 1
  fi
  sleep 0.1
  i=$((i + 1))
done
if [ ! -s "$ADDR_FILE" ]; then
  echo "Companion proxy did not bind a loopback port in time." >&2
  cleanup
  exit 1
fi
PROXY_ADDR="$(head -n 1 "$ADDR_FILE" | tr -d '\r\n')"

# 2. Log reader runs as UID 10001 via exec (so unexported SECRET_KEY is not retained in its memory).
# shellcheck disable=SC2016
su-exec "$COMPANION_UID:$COMPANION_GID" /bin/sh -c '
  exec < "$1"
  shown=""
  while IFS= read -r line || [ -n "$line" ]; do
    printf "%s\n" "$line"
    case "$line" in
      *endpoint*)
        if [ -z "$shown" ] && command -v qrencode >/dev/null 2>&1; then
          code="$(printf "%s\n" "$line" | grep -Eo "endpoint[a-z2-7]{40,}" | head -n 1 || true)"
          if [ -n "$code" ]; then
            shown=1
            printf "%s\n" "Scan this with NAS Photos:"
            qrencode -t UTF8i -m 2 "$code" || true
          fi
        fi
        ;;
    esac
  done
' _ "$FIFO" &
LOG_PID=$!

# 3. Start dumbpipe as UID 10001 with IROH_SECRET scoped only to this child, then unset in PID 1.
IROH_SECRET="$SECRET_KEY" su-exec "$COMPANION_UID:$COMPANION_GID" \
  /usr/local/bin/dumbpipe listen-tcp --host "$PROXY_ADDR" > "$FIFO" 2>&1 &
DP_PID=$!
unset SECRET_KEY

# 4. Supervise both processes with interruptible sleep so SIGTERM wakes PID 1 immediately.
while [ "$STOP" -eq 0 ]; do
  if ! is_alive "$PROXY_PID"; then
    echo "Companion proxy exited unexpectedly; stopping container." >&2
    cleanup
    exit 1
  fi
  if ! is_alive "$DP_PID"; then
    echo "Companion dumbpipe exited unexpectedly; stopping container." >&2
    cleanup
    exit 1
  fi
  sleep 1 &
  SLEEP_PID=$!
  wait "$SLEEP_PID" 2>/dev/null || true
  SLEEP_PID=""
done
