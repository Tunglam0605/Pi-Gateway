#!/usr/bin/env bash
# Install B300 gateway services from a staged source directory.
set -euo pipefail

check_platform() {
  [[ $(uname -s) == Linux ]] || { echo 'B300 gateway requires Linux.' >&2; return 1; }
  case "$(uname -m)" in
    armv7l|aarch64) ;;
    *) echo "Unsupported architecture: $(uname -m). Use Pi Zero 2 W, CM4, or newer." >&2; return 1;;
  esac
  [[ -r /etc/os-release ]] || { echo 'Cannot identify Raspberry Pi OS.' >&2; return 1; }
  # shellcheck disable=SC1091
  source /etc/os-release
  case "${VERSION_CODENAME:-}" in
    bookworm|trixie) ;;
    *) echo "Unsupported OS: ${PRETTY_NAME:-unknown}. Raspberry Pi OS Bookworm or Trixie is required." >&2; return 1;;
  esac
}

ensure_packages() {
  local required=(python3 python3-serial python3-yaml)
  if [[ ! -x /bin/busybox ]]; then required+=(busybox); fi
  MISSING_PACKAGES=()
  local package
  for package in "${required[@]}"; do
    dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q '^install ok installed$' || \
      MISSING_PACKAGES+=("$package")
  done
  if ((${#MISSING_PACKAGES[@]})); then
    echo "Installing missing packages: ${MISSING_PACKAGES[*]}"
    DEBIAN_FRONTEND=noninteractive apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${MISSING_PACKAGES[@]}"
  else
    echo 'Required Debian packages are already installed; skipping apt.'
  fi
  python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else "Python 3.9 or newer is required")'
}

wait_service() {
  local service=$1 attempts=$2 attempt
  for ((attempt=1; attempt<=attempts; attempt++)); do
    systemctl is-active --quiet "$service" && return 0
    sleep 1
  done
  echo "Service did not become active: $service" >&2
  systemctl --no-pager --full status "$service" >&2 || true
  return 1
}

wait_symlink() {
  local path=$1 attempts=$2 attempt
  for ((attempt=1; attempt<=attempts; attempt++)); do
    [[ -L $path ]] && return 0
    sleep 1
  done
  echo "Virtual serial symlink did not appear: $path" >&2
  systemctl --no-pager --full status gatewayd >&2 || true
  return 1
}

wait_socket() {
  local path=$1 attempts=$2 attempt
  for ((attempt=1; attempt<=attempts; attempt++)); do
    [[ -S $path ]] && return 0
    sleep 1
  done
  echo "Control socket did not appear: $path" >&2
  systemctl --no-pager --full status otad >&2 || true
  return 1
}

wait_tcp() {
  local host=$1 port=$2 attempts=$3 attempt
  for ((attempt=1; attempt<=attempts; attempt++)); do
    if python3 -c 'import socket,sys; s=socket.create_connection((sys.argv[1], int(sys.argv[2])), 1); s.close()' "$host" "$port" 2>/dev/null; then
      return 0
    fi
    sleep 1
  done
  echo "WebUI did not listen on $host:$port" >&2
  systemctl --no-pager --full status b300-webui >&2 || true
  return 1
}

LINK=''; SOURCE=''; RUN_USER='admin'; UART=''; ROOT='/opt/b300-gateway'; ROOT_EXPLICIT=0
WEB_BIND='0.0.0.0'; WEB_PORT='8080'
while (($#)); do
  case "$1" in
    --link) LINK="$2"; shift 2;;
    --source) SOURCE="$2"; shift 2;; --user) RUN_USER="$2"; shift 2;; --uart) UART="$2"; shift 2;;
    --root) ROOT="$2"; ROOT_EXPLICIT=1; shift 2;; --web-bind) WEB_BIND="$2"; shift 2;; --web-port) WEB_PORT="$2"; shift 2;;
    *) echo "Unknown argument: $1" >&2; exit 2;;
  esac
done
[[ $EUID -eq 0 ]] || { echo 'Run via sudo.' >&2; exit 2; }
[[ -d $SOURCE && -n $UART ]] || { echo '--source and --uart are required.' >&2; exit 2; }
case "$UART" in
  /dev/serial/by-id/*|/dev/serial0) ;;
  *) echo "UART must be /dev/serial0 or an existing /dev/serial/by-id path: $UART" >&2; exit 2;;
esac
[[ -e $UART ]] || { echo "UART does not exist: $UART" >&2; exit 2; }
UART_RESOLVED="$(readlink -f -- "$UART")"
[[ -c $UART_RESOLVED ]] || { echo "UART does not resolve to a character device: $UART" >&2; exit 2; }
id "$RUN_USER" >/dev/null
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
RUN_GROUP="$(id -gn -- "$RUN_USER")"
[[ $RUN_HOME == /* && -n $RUN_GROUP ]] || { echo "Cannot resolve home/group for user: $RUN_USER" >&2; exit 2; }
OTA_HOME="$RUN_HOME/B300_OTA"

case "$LINK" in
  ''|uart|rs485) ;;
  *) echo '--link must be uart or rs485' >&2; exit 2;;
esac
SOURCE="$(realpath -- "$SOURCE")"
installed_root="$(systemctl show gatewayd.service --property=WorkingDirectory --value 2>/dev/null || true)"
if [[ $installed_root == /* && -f $installed_root/gateway.yaml ]]; then
  if ((ROOT_EXPLICIT)) && [[ $(realpath -m -- "$ROOT") != $(realpath -- "$installed_root") ]]; then
    echo "Gateway already installed at $installed_root. Use the existing --root to upgrade." >&2
    exit 2
  fi
  ROOT=$installed_root
elif [[ ! -f $ROOT/gateway.yaml ]] && systemctl is-active --quiet gatewayd.service; then
  echo "Cannot locate the running Gateway configuration. Pass the existing --root." >&2
  exit 2
fi
[[ $SOURCE != "$(realpath -m -- "$ROOT")" ]] || { echo 'Extract the package into a separate source directory.' >&2; exit 2; }
check_platform
SETUP=$(mktemp /tmp/b300-watch-install.XXXXXXXX)
trap 'rm -f -- "$SETUP"' EXIT
install -m 0600 -- "$SOURCE/tools/setup-watch-pi.pyz" "$SETUP"
printf '%s  %s\n' '1c9c028e5e6eead9e778b00b16277a67a5aa8e6bba6f7716a6629c99412b1c76' "$SETUP" | sha256sum --check --status
ensure_packages

install_ota_directories() {
  install -d -o "$RUN_USER" -g "$RUN_GROUP" -m 0755 "$OTA_HOME/firmware" "$OTA_HOME/backup" "$OTA_HOME/uploads"
  install -d -o "$RUN_USER" -g "$RUN_GROUP" -m 0755 \
    "$OTA_HOME/laser-canopen-ota/uploads" \
    "$OTA_HOME/laser-canopen-ota/firmware" \
    "$OTA_HOME/laser-canopen-ota/backup"
}

setup_watch() {
  wait_symlink /run/b300/tty-watch 30
  /usr/bin/python3 -I "$SETUP" --serial /run/b300/tty-watch
  wait_service b300-watch 30
  wait_tcp 127.0.0.1 8765 30
}

if [[ -f $ROOT/gateway.yaml ]]; then
  echo "Upgrading the running Gateway at $ROOT. Existing WebUI credentials and address are preserved."
  upgrade=(--source "$SOURCE" --root "$ROOT" --user "$RUN_USER" --uart "$UART" --with-watch --manage-controller --apply)
  if [[ -n $LINK ]]; then upgrade+=(--link "$LINK"); fi
  /usr/bin/python3 "$SOURCE/tools/update_integrated_pi.py" "${upgrade[@]}"
  install_ota_directories
  install -o root -g root -m 0755 "$ROOT/tools/b300_webui_token.sh" /usr/local/bin/b300-webui-token
  systemctl enable gatewayd otad b300-webui
  setup_watch
  install -o root -g root -m 0755 "$ROOT/tools/service-check" /usr/local/bin/service-check
  echo "Upgraded B300 Gateway, Watch and agvctl2 at $ROOT"
  exit 0
fi

usermod -aG dialout "$RUN_USER"
install -d -o "$RUN_USER" -g "$RUN_GROUP" -m 0755 "$ROOT"
install_ota_directories
cp -a "$SOURCE/." "$ROOT/"
chown -R "$RUN_USER:$RUN_GROUP" "$ROOT" "$OTA_HOME"

# The physical port is deliberately explicit: never fall back to ttyACM/ttyUSB.
sed -i -E "0,/^[[:space:]]*port:/s|^[[:space:]]*port:.*$|      port: $UART # deployed stable UART|" "$ROOT/gateway.yaml"
if [[ -n $LINK ]]; then
  label='Main STM32 UART'
  [[ $LINK != rs485 ]] || label='Main STM32 RS485'
  sed -i -E "0,/^    label:/s|^    label:.*$|    label: $label|" "$ROOT/gateway.yaml"
fi
runuser -u "$RUN_USER" -- python3 -m compileall -q "$ROOT/gateway" "$ROOT/gatewayd.py" "$ROOT/tools" "$ROOT/agvctl2"
cd "$ROOT"
runuser -u "$RUN_USER" -- python3 -c "from gateway.config import load_gateway_config; load_gateway_config('gateway.yaml'); print('gateway.yaml OK')"

install -d -m 0750 /etc/b300
# Retain the local token on reinstall; generate one for each fresh Pi.
WEBUI_TOKEN=""
if [[ -f /etc/b300/webui.env ]]; then
  cp -p /etc/b300/webui.env "/etc/b300/webui.env.bak.$(date +%Y%m%d-%H%M%S)"
  WEBUI_TOKEN="$(sed -n 's/^B300_WEBUI_TOKEN=//p' /etc/b300/webui.env | head -n 1)"
fi
if [[ -z "$WEBUI_TOKEN" ]]; then
  WEBUI_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi
cat > /etc/b300/webui.env <<EOF
B300_WEBUI_TOKEN=$WEBUI_TOKEN
B300_WEBUI_BIND=$WEB_BIND
B300_WEBUI_PORT=$WEB_PORT
B300_WEBUI_SESSION_SECONDS=1800
EOF
chmod 0640 /etc/b300/webui.env
chown root:"$RUN_GROUP" /etc/b300/webui.env
install -o root -g root -m 0755 "$ROOT/tools/b300_webui_token.sh" /usr/local/bin/b300-webui-token

for service in gatewayd otad b300-webui; do
  sed -e "s|/home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway|$ROOT|g" \
      -e "s|/home/admin/B300_OTA|/home/$RUN_USER/B300_OTA|g" \
      -e "s|/home/$RUN_USER/B300_OTA|$OTA_HOME|g" \
      -e "s|User=admin|User=$RUN_USER|g" -e "s|Group=admin|Group=$RUN_GROUP|g" \
      "$ROOT/systemd/$service.service" > "/etc/systemd/system/$service.service"
done
printf '%s ALL=(root) NOPASSWD: /usr/bin/systemctl restart gatewayd, /usr/bin/systemctl is-active gatewayd\n' "$RUN_USER" > /etc/sudoers.d/b300-webui-gatewayd
chmod 0440 /etc/sudoers.d/b300-webui-gatewayd
visudo -cf /etc/sudoers.d/b300-webui-gatewayd
systemctl daemon-reload
systemctl enable gatewayd otad b300-webui
systemctl restart gatewayd
wait_service gatewayd 30
wait_symlink /run/b300/tty-ota 30
systemctl restart otad
wait_service otad 30
wait_socket /run/b300/otad.sock 30
systemctl restart b300-webui
wait_service b300-webui 30
WEB_PROBE_HOST=$WEB_BIND
[[ $WEB_PROBE_HOST == 0.0.0.0 ]] && WEB_PROBE_HOST=127.0.0.1
wait_tcp "$WEB_PROBE_HOST" "$WEB_PORT" 30
setup_watch
wait_symlink /run/b300/tty-laser-ota 30
wait_symlink /run/b300/tty-service 30
install -d -m 0755 /usr/local/bin
printf '#!/bin/bash\nexec env PYTHONPATH=%q /usr/bin/python3 -m agvctl2 "$@"\n' "$ROOT" > /usr/local/bin/agvctl2
chmod 0755 /usr/local/bin/agvctl2
install -o root -g root -m 0755 "$ROOT/tools/service-check" /usr/local/bin/service-check
echo "Installed B300 Gateway, Watch and agvctl2 at $ROOT"
