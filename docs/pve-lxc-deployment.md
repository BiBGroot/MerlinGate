# PVE LXC release deployment

The release deployment uses two matching assets:

- `merlingate-debian13-pve-amd64-v0.4.0.tar.zst`: a complete Debian 13 PVE LXC template with Mihomo, the management service, nftables integration, monitoring, discovery, backup tooling, and systemd units preinstalled;
- `merlingate-merlin-v0.4.0.tar.gz`: the paired Asuswrt-Merlin installer, uninstaller, and policy-routing runtime.

Both sides are required. The PVE container supplies the full Linux TPROXY data plane. Merlin selects devices, preserves the ASUS router's Wi-Fi and normal routing role, and sends only selected traffic to the container.

The MerlinGate v0.4.0 template includes device outlet groups, path diagnostics and traffic accounting. The release workflow builds the root filesystem from tagged source, without exporting the private reference VM or its credentials. Download matching assets and `SHA256SUMS` from [v0.4.0](https://github.com/BiBGroot/MerlinGate/releases/tag/v0.4.0). A [complete VM disk](pve-vm-deployment.md) is also available if you prefer a separate guest kernel.

Independent Debian hosts do not need the template. Follow the native `scripts/install-gateway.sh` procedure in the main README instead.

Use the same tag for both sides. Review the [reliability notes](reliability.md) before upgrading. Building a template does not start its gateway services or change the reference deployment. The first-run setup downloads routing lists and starts services only inside the newly created container. The release workflow checks source scripts and Python syntax, verifies the compressed core download, and runs the packaged core's version command before archiving. A successful workflow build is not a live PVE restore test.

## Requirements

- x86-64 Proxmox VE host;
- a bridge connected to the same Layer-2 LAN as the Merlin router;
- a free static LAN address for the container;
- a privileged LXC container; and
- PVE console access for recovery.

The LXC shares the PVE kernel. The host must provide `nft_tproxy` and `nf_tproxy_ipv4`:

```sh
modprobe nft_tproxy
modprobe nf_tproxy_ipv4
printf '%s\n' nft_tproxy nf_tproxy_ipv4 > /etc/modules-load.d/mihomo-gateway.conf
```

## 1. Verify and install the template

On the PVE host, download the three Release assets and verify them:

```sh
sha256sum -c SHA256SUMS
install -m 0644 \
  merlingate-debian13-pve-amd64-v0.4.0.tar.zst \
  /var/lib/vz/template/cache/
```

Create a dedicated privileged container. Adjust the storage, bridge, address, gateway, and resource values:

```sh
pct create 102 \
  local:vztmpl/merlingate-debian13-pve-amd64-v0.4.0.tar.zst \
  --hostname merlingate \
  --ostype debian \
  --unprivileged 0 \
  --features nesting=1,keyctl=1 \
  --cores 2 \
  --memory 2048 \
  --swap 512 \
  --rootfs local-lvm:16 \
  --net0 name=eth0,bridge=vmbr0,ip=192.168.50.2/24,gw=192.168.50.1,firewall=0 \
  --onboot 1 \
  --start 1
```

Do not reuse a general-purpose LXC. This container manages its own nftables input policy and policy-routing table.

## 2. Initialize the gateway

Run the preinstalled setup command from the PVE host:

```sh
pct exec 102 -- env \
  GATEWAY_IP=192.168.50.2 \
  ROUTER_IP=192.168.50.1 \
  LAN_CIDR=192.168.50.0/24 \
  LAN_INTERFACE=eth0 \
  WEB_AUTH_USER=admin \
  WEB_AUTH_PASSWORD='replace-with-a-long-unique-password' \
  /usr/local/sbin/mihomo-gateway-setup
```

Open `https://GATEWAY_IP:9091/`, verify the certificate address, sign in, add a manual server or subscription, save it, and check:

```sh
pct exec 102 -- systemctl is-active \
  mihomo mihomo-gateway-firewall mihomo-gateway-web
pct exec 102 -- nft list table inet mihomo_gateway
pct exec 102 -- ip rule show
pct exec 102 -- ip route show table 100
```

## 3. Install the paired Merlin package

Copy the matching Merlin archive to the router:

```sh
scp merlingate-merlin-v0.4.0.tar.gz admin@192.168.50.1:/tmp/
```

On the router:

```sh
cd /tmp
tar -xzf merlingate-merlin-v0.4.0.tar.gz
cd merlingate-v0.4.0

env \
  GATEWAY_IP=192.168.50.2 \
  WEB_AUTH_USER=admin \
  WEB_AUTH_PASSWORD='same-password-as-the-gateway' \
  ROUTE_TABLE=178 \
  LAN_BRIDGE=br0 \
  ./scripts/install-merlin.sh

cat /tmp/bypass-pbr.state
ip6tables -S BYPASS_IPV6
```

The installer manages the JFFS runtime, credentials, service and firewall hooks, reconciliation job, ipset, mangle chain, and policy route. It does not require users to reproduce the underlying firewall rules manually.

Select one non-critical device in the gateway Web UI for the first Direct/Rule/Global test.

## Upgrade

The PVE archive is an installation template, not an immutable image. For an existing gateway, take a PVE snapshot and use the native repository update procedure: pull the matching tag and rerun `scripts/install-gateway.sh` inside the container with the current values. Then rerun the matching Merlin package's installer on the router.

## Remove

Run `scripts/uninstall-merlin.sh` on the router first. After selected devices have returned to direct routing, stop and destroy the dedicated LXC from PVE. Keep or delete PVE backups according to the local recovery policy.
