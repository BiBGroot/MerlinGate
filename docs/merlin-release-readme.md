# Merlin installation package

This package is the router-side half of MerlinGate. It must be used with the Debian LXC, VM or native installation from the same project version.

## Install

```sh
env \
  GATEWAY_IP=192.168.50.2 \
  WEB_AUTH_USER=admin \
  WEB_AUTH_PASSWORD='same-password-as-the-gateway' \
  ROUTE_TABLE=178 \
  LAN_BRIDGE=br0 \
  ./scripts/install-merlin.sh
```

Check `/tmp/bypass-pbr.state`, then select one non-critical device in the gateway Web UI for the first test.

## Remove

```sh
./scripts/uninstall-merlin.sh
```

The installer and uninstaller manage the project's JFFS files, hooks, cron entry, ipset, IPv4 mangle chain, DNS DNAT/MASQUERADE rules, IPv6 forwarding guard, and policy-routing table.

Gateway failure returns selected devices to direct routing. Recovery waits for three successful health checks. Reconciliation normally runs once per minute. Match the package to the Debian deployment; older release archives do not automatically acquire changes from the repository's main branch.

When IPv6 is enabled on Merlin, selected Rule Proxy and Global Proxy devices are blocked from forwarding IPv6 by source MAC. This prevents the IPv4-only transparent proxy policy from being bypassed. Direct devices retain IPv6 connectivity.
