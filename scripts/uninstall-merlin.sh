#!/bin/sh
set -eu

CONFIG=/jffs/configs/mihomo-gateway.conf
# shellcheck disable=SC1090
[ -r "$CONFIG" ] && . "$CONFIG"
TABLE=${ROUTE_TABLE:-178}

cru d MihomoGateway 2>/dev/null || true
cru d BypassPBR 2>/dev/null || true
while iptables -t nat -D PREROUTING -j BYPASS_DNS 2>/dev/null; do :; done
iptables -t nat -F BYPASS_DNS 2>/dev/null || true
iptables -t nat -X BYPASS_DNS 2>/dev/null || true
for protocol in tcp udp; do
  while iptables -t nat -D POSTROUTING -m set --match-set BYPASS_PROXY src -d "${VM:-192.0.2.1}" -p "$protocol" --dport 1053 -j MASQUERADE 2>/dev/null; do :; done
done
sed -i '/# MIHOMO_GATEWAY/,+2d' /jffs/scripts/services-start 2>/dev/null || true
sed -i '/# MIHOMO_GATEWAY/,+1d' /jffs/scripts/firewall-start 2>/dev/null || true
iptables -t mangle -D PREROUTING -j BYPASS_PBR 2>/dev/null || true
iptables -t mangle -F BYPASS_PBR 2>/dev/null || true
iptables -t mangle -X BYPASS_PBR 2>/dev/null || true
if type ip6tables >/dev/null 2>&1; then
  while ip6tables -D FORWARD -j BYPASS_IPV6 2>/dev/null; do :; done
  while ip6tables -D FORWARD -j BYPASS_IPV6_NEW 2>/dev/null; do :; done
  ip6tables -F BYPASS_IPV6 2>/dev/null || true
  ip6tables -X BYPASS_IPV6 2>/dev/null || true
  ip6tables -F BYPASS_IPV6_NEW 2>/dev/null || true
  ip6tables -X BYPASS_IPV6_NEW 2>/dev/null || true
fi
while ip rule del fwmark 0x178 table "$TABLE" 2>/dev/null; do :; done
ip route flush table "$TABLE" 2>/dev/null || true
ipset destroy BYPASS_BINDINGS 2>/dev/null || true
ipset destroy BYPASS_BINDINGS_NEW 2>/dev/null || true
ipset destroy BYPASS_PROXY 2>/dev/null || true
rm -f /jffs/scripts/bypass-pbr /jffs/configs/mihomo-gateway.conf /jffs/configs/mihomo-gateway.auth /tmp/bypass-pbr.state
echo "Merlin policy routing removed."
