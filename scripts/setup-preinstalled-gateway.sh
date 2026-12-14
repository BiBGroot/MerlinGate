#!/bin/sh
set -eu

: "${GATEWAY_IP:?set GATEWAY_IP, for example 192.168.50.2}"
: "${ROUTER_IP:?set ROUTER_IP, for example 192.168.50.1}"
: "${LAN_CIDR:?set LAN_CIDR, for example 192.168.50.0/24}"
: "${LAN_INTERFACE:?set LAN_INTERFACE, for example eth0}"
: "${WEB_AUTH_USER:?set WEB_AUTH_USER}"
: "${WEB_AUTH_PASSWORD:?set WEB_AUTH_PASSWORD}"

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
command -v mihomo >/dev/null 2>&1 || { echo "mihomo is not installed" >&2; exit 1; }

install -d -m 0755 \
  /etc/mihomo-gateway/tls \
  /var/lib/mihomo-gateway \
  /var/log/mihomo-gateway \
  /var/backups/mihomo-gateway

if [ ! -f /etc/mihomo-gateway/settings.json ]; then
  controller_secret=$(openssl rand -hex 24)
  sed "s/generated-during-install/$controller_secret/" \
    /usr/share/mihomo-gateway/settings.example.json \
    > /etc/mihomo-gateway/settings.json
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
chmod 0600 /etc/mihomo-gateway/settings.json /etc/mihomo-gateway/web.env

if [ ! -f /etc/mihomo-gateway/tls/server.key ] || [ ! -f /etc/mihomo-gateway/tls/server.crt ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
    -keyout /etc/mihomo-gateway/tls/server.key \
    -out /etc/mihomo-gateway/tls/server.crt \
    -subj "/CN=$GATEWAY_IP/O=MerlinGate" \
    -addext "subjectAltName=IP:$GATEWAY_IP,DNS:mihomo-gateway.local"
fi
chmod 0600 /etc/mihomo-gateway/tls/server.key

if [ ! -f /etc/mihomo-gateway/config.yaml ]; then
  controller_secret=$(python3 -c 'import json; print(json.load(open("/etc/mihomo-gateway/settings.json", encoding="utf-8"))["controller_secret"])')
  cat > /etc/mihomo-gateway/config.yaml <<EOF
allow-lan: false
mode: rule
log-level: info
ipv6: false
external-controller: 127.0.0.1:9090
secret: $controller_secret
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

sysctl --system >/dev/null
systemctl daemon-reload
/usr/local/sbin/mihomo-gateway-update-lists
systemctl enable --now \
  mihomo.service \
  mihomo-gateway-firewall.service \
  mihomo-gateway-web.service \
  mihomo-monitor.timer \
  mihomo-discovery.timer \
  mihomo-gateway-backup.timer
systemctl enable --now smartdns mihomo-gateway-lists.timer mihomo-gateway-rps
systemctl enable --now mihomo-traffic

echo "Gateway UI: https://$GATEWAY_IP:9091/"
echo "Add a manual server or subscription before installing the paired Merlin package."
