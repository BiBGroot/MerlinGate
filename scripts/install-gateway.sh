#!/bin/sh
set -eu

: "${GATEWAY_IP:?set GATEWAY_IP, for example 192.168.50.2}"
: "${ROUTER_IP:?set ROUTER_IP, for example 192.168.50.1}"
: "${LAN_CIDR:?set LAN_CIDR, for example 192.168.50.0/24}"
: "${LAN_INTERFACE:?set LAN_INTERFACE, for example eth0}"
: "${WEB_AUTH_USER:?set WEB_AUTH_USER}"
: "${WEB_AUTH_PASSWORD:?set WEB_AUTH_PASSWORD}"

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
command -v mihomo >/dev/null 2>&1 || { echo "install mihomo at /usr/local/bin/mihomo first" >&2; exit 1; }

ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
apt-get update
apt-get install -y curl dnsutils gunicorn nmap nftables openssl python3-flask python3-yaml smartdns tcpdump

install -d -m 755 /opt/mihomo-gateway/web /etc/mihomo-gateway/tls /var/lib/mihomo-gateway /var/log/mihomo-gateway
install -m 644 "$ROOT/gateway/app/gateway.py" /opt/mihomo-gateway/gateway.py
install -m 755 "$ROOT/gateway/app/monitor.py" /opt/mihomo-gateway/monitor.py
install -m 755 "$ROOT/gateway/app/discover.py" /opt/mihomo-gateway/discover.py
install -m 755 "$ROOT/gateway/app/traffic.py" /opt/mihomo-gateway/traffic.py
install -m 644 "$ROOT/gateway/app/web/index.html" /opt/mihomo-gateway/web/index.html
install -m 755 "$ROOT/gateway/scripts/mihomo-gateway-firewall" /usr/local/sbin/mihomo-gateway-firewall
install -m 755 "$ROOT/gateway/scripts/mihomo-gateway-backup" /usr/local/sbin/mihomo-gateway-backup
install -m 755 "$ROOT/gateway/scripts/mihomo-gateway-update-lists" /usr/local/sbin/mihomo-gateway-update-lists
install -m 644 "$ROOT/gateway/config/smartdns-mihomo.conf" /etc/smartdns/smartdns.conf
install -m 644 "$ROOT/gateway/systemd/"* /etc/systemd/system/
install -m 644 "$ROOT/gateway/config/mihomo-gateway-logrotate" /etc/logrotate.d/mihomo-gateway
install -D -m 644 "$ROOT/gateway/config/mihomo-journald.conf" /etc/systemd/journald.conf.d/mihomo-gateway.conf
install -m 644 "$ROOT/gateway/config/99-mihomo-gateway.conf" /etc/sysctl.d/99-mihomo-gateway.conf

if [ ! -f /etc/mihomo-gateway/settings.json ]; then
  CONTROLLER_SECRET=$(openssl rand -hex 24)
  sed "s/generated-during-install/$CONTROLLER_SECRET/" "$ROOT/examples/settings.example.json" > /etc/mihomo-gateway/settings.json
fi
cat > /etc/mihomo-gateway/site.env <<EOF
GATEWAY_IP=$GATEWAY_IP
ROUTER_IP=$ROUTER_IP
LAN_CIDR=$LAN_CIDR
LAN_INTERFACE=$LAN_INTERFACE
EOF
cat > /etc/mihomo-gateway/web.env <<EOF
WEB_AUTH_USER=$WEB_AUTH_USER
WEB_AUTH_PASSWORD=$WEB_AUTH_PASSWORD
EOF
[ -f /etc/mihomo-gateway/devices.conf ] || printf "RULE_DEVICES='192.0.2.1'\nGLOBAL_DEVICES='192.0.2.1'\n" > /etc/mihomo-gateway/devices.conf
[ -f /etc/mihomo-gateway/clients.json ] || printf '[]\n' > /etc/mihomo-gateway/clients.json
chmod 600 /etc/mihomo-gateway/settings.json /etc/mihomo-gateway/web.env

if [ ! -f /etc/mihomo-gateway/tls/server.key ] || [ ! -f /etc/mihomo-gateway/tls/server.crt ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
    -keyout /etc/mihomo-gateway/tls/server.key \
    -out /etc/mihomo-gateway/tls/server.crt \
    -subj "/CN=$GATEWAY_IP/O=MerlinGate" \
    -addext "subjectAltName=IP:$GATEWAY_IP,DNS:mihomo-gateway.local"
fi
chmod 600 /etc/mihomo-gateway/tls/server.key

if [ ! -f /etc/mihomo-gateway/config.yaml ]; then
  CONTROLLER_SECRET=$(python3 -c 'import json; print(json.load(open("/etc/mihomo-gateway/settings.json"))["controller_secret"])')
  cat > /etc/mihomo-gateway/config.yaml <<EOF
allow-lan: false
mode: rule
log-level: info
ipv6: false
external-controller: 127.0.0.1:9090
secret: $CONTROLLER_SECRET
proxies: []
proxy-groups:
  - name: PROXY
    type: select
    proxies: [DIRECT]
listeners:
  - {name: tproxy-rule, type: tproxy, listen: 0.0.0.0, port: 7895, udp: true, proxy: DIRECT}
  - {name: tproxy-global, type: tproxy, listen: 0.0.0.0, port: 7896, udp: true, proxy: DIRECT}
rules: ["MATCH,DIRECT"]
EOF
fi

python3 -m py_compile /opt/mihomo-gateway/gateway.py /opt/mihomo-gateway/monitor.py /opt/mihomo-gateway/discover.py
sysctl --system >/dev/null
systemctl daemon-reload
if grep -q '1053' /etc/mihomo-gateway/config.yaml; then
  sed 's/0.0.0.0:1053/127.0.0.1:1054/g' /etc/mihomo-gateway/config.yaml > /etc/mihomo-gateway/config.yaml.new
  /usr/local/bin/mihomo -t -f /etc/mihomo-gateway/config.yaml.new
  mv /etc/mihomo-gateway/config.yaml.new /etc/mihomo-gateway/config.yaml
  systemctl restart mihomo
fi
/usr/local/sbin/mihomo-gateway-update-lists
systemctl enable --now mihomo-gateway-firewall.service mihomo.service mihomo-gateway-web.service mihomo-monitor.timer mihomo-discovery.timer mihomo-gateway-backup.timer
systemctl enable --now smartdns.service mihomo-gateway-lists.timer mihomo-gateway-rps.service
systemctl reload mihomo-gateway-web
systemctl enable --now mihomo-traffic.service

echo "Gateway UI: https://$GATEWAY_IP:9091/"
echo "Add at least one manual server or subscription before installing the Merlin policy script."
