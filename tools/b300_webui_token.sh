#!/usr/bin/env bash
# Show or change the local B300 WebUI token without opening UART/PTYS.
set -euo pipefail

ENV_FILE="${B300_WEBUI_ENV_FILE:-/etc/b300/webui.env}"
SYSTEMCTL_BIN="${B300_WEBUI_SYSTEMCTL:-systemctl}"

usage() {
  cat <<'EOF'
Usage:
  b300-webui-token show
  sudo b300-webui-token set

"show" prints the current WebUI token.
"set" asks twice for a new token without echoing it, backs up webui.env,
then restarts only b300-webui.service.
EOF
}

read_token() {
  [[ -r "$ENV_FILE" ]] || { echo "Cannot read $ENV_FILE" >&2; exit 1; }
  local token
  token="$(sed -n 's/^B300_WEBUI_TOKEN=//p' "$ENV_FILE" | head -n 1)"
  [[ -n "$token" ]] || { echo "B300_WEBUI_TOKEN is missing in $ENV_FILE" >&2; exit 1; }
  printf '%s\n' "$token"
}

validate_token() {
  local token="$1"
  [[ "$token" =~ ^[A-Za-z0-9._~@%+,:-]+$ ]] || {
    echo 'Token must contain only letters, numbers, and . _ ~ @ % + , : -' >&2
    exit 2
  }
}

set_token() {
  [[ ${EUID} -eq 0 ]] || { echo 'Run set with sudo.' >&2; exit 2; }
  [[ -f "$ENV_FILE" ]] || { echo "Missing $ENV_FILE" >&2; exit 1; }

  local token confirm directory temporary backup
  read -r -s -p 'New WebUI token: ' token; printf '\n'
  read -r -s -p 'Repeat new token: ' confirm; printf '\n'
  [[ "$token" == "$confirm" ]] || { echo 'Tokens do not match.' >&2; exit 2; }
  validate_token "$token"

  directory="$(dirname "$ENV_FILE")"
  temporary="$(mktemp "$directory/.webui.env.XXXXXX")"
  backup="$ENV_FILE.bak.$(date +%Y%m%d-%H%M%S)"
  trap 'rm -f "$temporary"' EXIT
  awk -v token="$token" '
    BEGIN { replaced = 0 }
    /^B300_WEBUI_TOKEN=/ { print "B300_WEBUI_TOKEN=" token; replaced = 1; next }
    { print }
    END { if (!replaced) print "B300_WEBUI_TOKEN=" token }
  ' "$ENV_FILE" > "$temporary"
  chmod --reference="$ENV_FILE" "$temporary"
  chown --reference="$ENV_FILE" "$temporary"
  cp -p "$ENV_FILE" "$backup"
  mv -f "$temporary" "$ENV_FILE"
  trap - EXIT

  if ! "$SYSTEMCTL_BIN" restart b300-webui; then
    cp -p "$backup" "$ENV_FILE"
    "$SYSTEMCTL_BIN" restart b300-webui || true
    echo "Restart failed; restored $backup" >&2
    exit 1
  fi
  "$SYSTEMCTL_BIN" is-active --quiet b300-webui
  echo "WebUI token updated. Backup: $backup"
}

case "${1:-}" in
  show) [[ $# -eq 1 ]] || { usage >&2; exit 2; }; read_token ;;
  set) [[ $# -eq 1 ]] || { usage >&2; exit 2; }; set_token ;;
  -h|--help|help) usage ;;
  *) usage >&2; exit 2 ;;
esac
