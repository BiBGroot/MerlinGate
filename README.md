# MerlinGate

MerlinGate is a lightweight, self-hosted gateway that preserves the optimized Wi-Fi and routing capabilities of a supported ASUS/Broadcom router while adding a complete Linux-based Mihomo TPROXY data plane. Asuswrt-Merlin decides **which LAN devices** are redirected; Debian and Mihomo handle transparent proxying, routing rules, subscriptions, policy sets, monitoring, and the management UI.

The project resolves a practical trade-off: replacing an ASUS router with a general-purpose routing platform may give the operator full Linux transparent-proxy primitives but can give up the vendor-tuned Broadcom wireless stack, hardware integration, AiMesh, and familiar router management. Keeping Asuswrt-Merlin preserves those strengths, but the router firmware and kernel may not expose the complete TPROXY environment required by a modern Mihomo gateway. This design separates those responsibilities instead of forcing one device to do both.

> [!CAUTION]
> **For technical research, interoperability testing, and lawful network administration only.** Illegal use is strictly prohibited. Do not use this project to bypass, evade, or violate Internet-access controls, telecommunications regulations, sanctions, service agreements, or any other applicable law, especially in jurisdictions where Internet access is regulated. You are solely responsible for obtaining authorization and complying with local law. The maintainers do not provide proxy services, nodes, subscriptions, credentials, or legal advice.

## What this project does

Each discovered LAN device can be assigned one of three modes:

| Mode | Behavior |
| --- | --- |
| Direct | Merlin handles the device normally; traffic never enters Debian. |
| Rule proxy | TCP and UDP enter Mihomo's rule listener; rule sets choose `DIRECT`, `PROXY`, or `REJECT`. |
| Global proxy | TCP and UDP go directly to the selected `PROXY` group. |

```text
LAN client
    |
    v
Asuswrt-Merlin
    | selected source: fwmark 0x178, table 178
    | unselected source: normal WAN path
    v
Debian gateway
    | nftables TPROXY, fwmark 0x1, table 100
    v
Mihomo rule/global listener --> DIRECT / PROXY / REJECT
```

Merlin remains the DHCP server, Wi-Fi access point, NAT/firewall, and default gateway. Debian is not advertised as the LAN default gateway; it receives only traffic selected by Merlin.

## Why this project is useful

The primary value is not simply running Mihomo beside an ASUS router. It is preserving the router's optimized Broadcom Wi-Fi role while moving full TPROXY processing to an inexpensive Debian host or PVE virtual machine. The router continues to provide Wi-Fi, AiMesh, DHCP, NAT, DDNS, port forwarding, and its normal administration experience; Debian supplies the Linux packet-processing capabilities that the router firmware does not need to carry.

This project does not replace Asuswrt-Merlin, Mihomo, or a Mihomo dashboard. It connects capabilities that their standard interfaces usually leave as separate administration tasks:

| Existing platform | What it already does well | What this repository adds |
| --- | --- | --- |
| Asuswrt-Merlin on a supported ASUS/Broadcom router | Vendor-tuned Wi-Fi, AiMesh, hardware integration, DHCP, firewalling, NAT, DDNS, and port forwarding | Per-device Direct, Rule Proxy, and Global Proxy selection without replacing the wireless router, modifying its kernel, or installing a proxy client on each device |
| Mihomo | Proxy protocols, policy groups, DNS, rule providers, and transparent-proxy listeners | Generated and validated gateway configuration, manual-server-only Auto policy, subscription separation, and an operator-oriented configuration workflow |
| Mihomo dashboards | Controller visibility, connection inspection, and policy-group selection | Device inventory, router policy state, per-device counters, DNS-path visibility, line-quality history, audit events, and fail-open history in one interface |
| A conventional Debian gateway | Full Linux routing and firewall capability | Reproducible nftables TPROXY rules, systemd lifecycle management, safe configuration replacement, discovery, monitoring, rotation, and backups |

The practical result is selective transparent proxying for devices that cannot run a client, while ordinary devices keep the router's normal WAN path. Proxy processing runs on Debian instead of depending on router kernel support for TPROXY. Existing inbound services, including DDNS plus port forwarding, retain their original conntrack return path. If the Debian gateway or its policy API fails, Merlin removes the policy route and returns selected clients to direct access.

For a household, home lab, or small development organization, this lowers both deployment cost and configuration complexity. The operator can reuse the existing high-performance ASUS wireless router and add a low-cost Debian machine or PVE VM instead of buying and maintaining a second high-end routing platform. Client gateways do not need to be changed individually, proxy software does not need to be installed on every endpoint, and device policy, subscriptions, rules, health, traffic, and fail-open state are managed in one workflow. The integration uses supported Asuswrt-Merlin JFFS hooks and can be removed without replacing the router's core network role.

![Sanitized MerlinGate dashboard](docs/assets/dashboard-sanitized.png)

_English dashboard rendered from the current frontend with a local documentation fixture. All node names, addresses, device identities, traffic figures, and status values are examples, including the simulated collector coverage warning. This image is not evidence of production health._

## Reference deployment

The original tested deployment used the following specification. It is a reference, not a strict minimum:

| Component | Reference specification |
| --- | --- |
| Router | ASUS RT-AX86U Pro, [Asuswrt-Merlin](https://www.asuswrt-merlin.net/) 3006.102.9; originally deployed on 3006.102.6 |
| Virtualization | [Proxmox VE (PVE)](https://www.proxmox.com/en/products/proxmox-virtual-environment/overview), with the gateway running as a dedicated VM |
| Gateway | [Debian](https://www.debian.org/) 13 PVE virtual machine |
| Resources | 2 vCPU, 2 GB RAM, 16 GB disk |
| Network | One bridged LAN interface with a static IPv4 address |
| Mihomo | Native Linux binary at `/usr/local/bin/mihomo` |
| Web runtime | Flask behind Gunicorn with two workers |
| Management | HTTPS, self-signed certificate, HTTP Basic authentication |

Capacity depends on protocol choice, CPU performance, concurrent connections, rule-set size, and WAN speed. Benchmark the intended workload before using this design on a busy network.

## Debian and Mihomo implementation

### Data plane

- Mihomo controller: `127.0.0.1:9090`, protected by a generated secret.
- Rule TPROXY listener: TCP/UDP `7895`.
- Global TPROXY listener: TCP/UDP `7896`.
- nftables table: `inet mihomo_gateway`.
- Separate source-IP sets for rule-mode and global-mode devices.
- Per-device TCP and UDP packet/byte counters.
- Debian packet mark `0x1`, `ip rule` priority `100`, local routing table `100`.
- Private, loopback, link-local, CGNAT, multicast, and reserved destinations return before TPROXY.
- IPv4 forwarding, `route_localnet`, and relaxed reverse-path filtering configured with sysctl.
- Candidate nftables rules are validated before atomic replacement; invalid rules leave the active table intact.

### Generated Mihomo configuration

- Rule mode with TLS, HTTP, and QUIC sniffing.
- Real-IP DNS using `redir-host`; new client answers do not depend on a Fake-IP mapping.
- Router-side process lookup is disabled and concurrent TCP dialing across resolved IPs is enabled.
- Merlin redirects ordinary TCP/UDP port 53 queries from Rule/Global clients to SmartDNS on port `1053`. Its Chinese-domain list uses the local CN resolver group; other queries go to Mihomo on loopback port `1054`, whose default upstream follows the selected proxy.
- SmartDNS provides persistent caching, prefetching, and expired-answer serving; Mihomo uses an ARC cache. Encrypted DNS, DoT, and DoQ are observed but are not blocked by default.
- Manual Hysteria2 and VLESS links, including TLS/WebSocket and REALITY/Vision fields used by Mihomo.
- Multiple HTTP subscription providers with independent names, URLs, intervals, and enabled states.
- Remote rule providers using `domain`, `ipcidr`, or `classical` behavior and `mrs`, `yaml`, or `text` format.
- Rule actions: `DIRECT`, `PROXY`, and `REJECT`.
- `mihomo -t` validation before atomic replacement; failed application restores the previous settings and generated config.

### Manual Auto policy

`MANUAL-AUTO` has an intentional boundary:

- Every enabled **manual single-server entry** may participate.
- Subscription nodes never participate in Auto.
- Auto is created only when at least two manual servers are enabled.
- Probe URL, interval, and switching tolerance are configurable.
- Subscription nodes remain available for manual selection in `PROXY`.

### Management and monitoring

The Web UI provides:

- Import from `hysteria2://` and `vless://` share links.
- Subscription and remote rule-set management.
- Per-device Direct, Rule Proxy, and Global Proxy selection stored by MAC address.
- Individual and batch line-quality tests with configurable intervals, timeouts, and retention.
- Current selected group and the actual node selected by Auto.
- Router-to-gateway RTT, active proxy connections, and last observed proxy activity.
- Per-device nftables TCP/UDP counters.
- Redirected DNS packet counters, local CN/foreign resolution quality, and current DIRECT/PROXY distribution.
- Observation of active encrypted-DNS, UDP-443, and default `MATCH` proxy connections.
- Audit records that omit passwords, UUIDs, and subscription tokens.
- Fail-open event history reported by Merlin.
- Per-device active-connection snapshots plus persistent, per-MAC direct/proxy/unclassified IPv4 TCP/UDP packet-byte totals, including CN fast-path traffic observed at the gateway. A merged timeline and accounting coverage indicators expose failures and gaps. See [measurement scope](docs/observability.md); traffic outside the gateway is not measured.

LAN inventory combines:

- `dnsmasq.leases` from Merlin.
- Merlin's current client list and NetworkMap names.
- Debian ARP discovery using `nmap -sn -n -PR` every five minutes. This is host discovery, not a port scan.

Operational services include systemd units and timers for Mihomo, the Web UI, line monitoring, ARP discovery, and backups. JSONL logs rotate weekly with eight compressed rotations. journald is capped at 128 MB and 30 days. Local backups are stored under `/var/backups/mihomo-gateway`, retaining the seven newest archives.

## Asuswrt-Merlin implementation

Merlin does not run Mihomo. Its script performs device selection, policy routing, inventory synchronization, health reporting, and fail-open recovery.

Every minute it:

1. Authenticates to the Debian API over HTTPS.
2. Checks local gateway health via `/health?scope=local`.
3. Uploads DHCP leases and reachable LAN neighbors, plus client names when available.
4. Downloads the IPv4 and MAC pairs for Rule Proxy and Global Proxy devices.
5. Stages replacement IP and IP/MAC sets and swaps each into place.
6. Atomically rebuilds `BYPASS_IPV6` and rejects forwarded IPv6 from selected device MAC addresses, preventing an IPv6 path from bypassing the IPv4 proxy policy.
7. Ensures the `BYPASS_PBR` mangle chain and `BYPASS_DNS` nat chain are complete.
8. DNATs ordinary TCP/UDP port 53 queries from selected clients to Debian port `1053`, with MASQUERADE preserving the Merlin conntrack return path.
9. Marks other selected client-originated TCP and UDP with `0x178`.
10. Routes marked traffic through configurable table `178` to Debian.
11. On activation or DNS rule rebuild, clears stale UDP DNS redirects to Merlin's `wanduck` for selected clients when conntrack is available. See [DNS recovery checks](docs/observability.md#dns-after-wan-recovery).
12. Reports RTT, active state, and fail-open transitions.

The mangle chain returns before marking:

- Replies belonging to established inbound DNAT/port-forward connections.
- Loopback, RFC1918, CGNAT, link-local, multicast, and reserved destinations.

The first rule preserves the original conntrack/NAT return path for services such as remote desktop exposed through Merlin DDNS and port forwarding.

The script is installed through `services-start` and `firewall-start`; a Merlin `cru` job reconciles state every minute. Applying a device policy does not reboot the router.

### Fail-open behavior

Merlin removes its policy route and restores selected devices to normal direct routing when:

- Gateway credentials are missing.
- The router-side gateway configuration is missing.
- The Debian health endpoint fails.
- Device policy retrieval fails.
- iptables/ipset construction fails.
- DNS redirection rule construction fails.
- The selected-device IPv6 guard cannot be installed while IPv6 is enabled.
- The policy route or rule cannot be activated.

State changes are logged and written to `/tmp/bypass-pbr.state`. If Debian is unreachable during failure, Merlin retains the failure state and reports it after connectivity returns.

Recovery requires three successful health checks before traffic is redirected again. During recovery, devices remain on direct routing. Checks normally run once per minute; this is eventual fail-open recovery, not uninterrupted high availability. See [Reliability behavior](docs/reliability.md) for validation limits and migration details.

Rule-mode devices use an nftables Chinese IPv4 destination set to bypass Mihomo, with SNAT preserving the return path. Global-mode devices keep their explicit global policy. The weekly list updater validates input and rejects IPv4 coverage changes greater than 20 percent. Updates are serialized and reported activation failures restore previous lists. Failed downloads leave installed lists intact; list activation is not a fully transactional multi-file operation.

## Network contract

| Endpoint | Access | Purpose |
| --- | --- | --- |
| `127.0.0.1:9090` | Debian loopback | Mihomo controller |
| `GATEWAY_IP:9091/tcp` | Trusted LAN | HTTPS UI and router API |
| `0.0.0.0:7895/tcp+udp` | TPROXY only | Rule-mode listener |
| `0.0.0.0:7896/tcp+udp` | TPROXY only | Global-mode listener |
| `GATEWAY_IP:1053/tcp+udp` | Merlin router only | SmartDNS for selected clients |
| `127.0.0.1:1054/tcp+udp` | Debian loopback | Mihomo real-IP DNS |

| Location | Mark | Rule priority | Routing table |
| --- | --- | --- | --- |
| Merlin | `0x178` | `90` | Configurable, default `178` |
| Debian | `0x1` | `100` | `100` |

## Requirements

### Debian

- Debian 12/13 or a compatible systemd-based distribution.
- Static IPv4 on the same LAN as Merlin.
- A bridged LAN interface. Routed/VLAN deployments require corresponding firewall and discovery changes.
- Kernel support for nftables, TPROXY, policy routing, and packet marks.
- Mihomo installed at `/usr/local/bin/mihomo`.
- Root access for installation.

### Merlin

- [Asuswrt-Merlin](https://www.asuswrt-merlin.net/) with custom JFFS scripts enabled. Download firmware only from the [official download page](https://www.asuswrt-merlin.net/download) after confirming that the router model is listed in the [supported-device documentation](https://github.com/Asuswrt-Merlin/asuswrt-merlin.ng/wiki/Supported-Devices).
- SSH/root shell access.
- Firmware utilities: `iptables`, `ip6tables`, `ipset`, `ip`, `curl`, `logger`, and `cru`.
- Reachability to Debian TCP 9091.

This repository contains no Mihomo binary, proxy node, subscription, credential, SSH key, or TLS private key.

## Installation

### Release deployment: PVE LXC plus Merlin package

GitHub Releases provide a paired, ready-to-install deployment for operators who use Proxmox VE:

- a complete Debian 13 PVE LXC template with Mihomo, nftables integration, the management UI, monitoring, discovery, backups, and systemd services preinstalled; and
- a matching Asuswrt-Merlin package containing the installer, uninstaller, and managed `bypass-pbr` runtime.

The Merlin package is part of the supported deployment, not an optional example. Its installer creates the JFFS files, hooks, scheduled reconciliation, ipset, mangle chain, DNS redirection, policy route, and fail-open behavior automatically. Users do not need to reconstruct router rules by hand.

Follow [PVE LXC release deployment](docs/pve-lxc-deployment.md) to restore the template, initialize the gateway, and install the matching Merlin package. Use assets from the same version and verify `SHA256SUMS` before installation.

For an isolated guest kernel, use the [PVE Cloud-Init VM disk](docs/pve-vm-deployment.md). [v0.4.0](https://github.com/BiBGroot/MerlinGate/releases/tag/v0.4.0) pairs both images with the Merlin package for device outlet groups, path diagnostics and DNS recovery. Existing installations retain their `mihomo-gateway` unit names, paths and configuration. The rename requires no migration. Neither image contains deployment credentials. Older release archives remain snapshots of their original code.

The PVE template is for x86-64 privileged LXC on a dedicated gateway container. Independent Debian hosts should use the native installation below.

### 1. Prepare Mihomo

Install a trusted Mihomo binary for the gateway architecture and verify:

```sh
/usr/local/bin/mihomo -v
```

Binary provenance and updates remain the administrator's responsibility.

### 2. Install Debian services

```sh
git clone https://github.com/BiBGroot/MerlinGate.git
cd MerlinGate

sudo env \
  GATEWAY_IP=192.168.50.2 \
  ROUTER_IP=192.168.50.1 \
  LAN_CIDR=192.168.50.0/24 \
  LAN_INTERFACE=eth0 \
  WEB_AUTH_USER=admin \
  WEB_AUTH_PASSWORD='replace-with-a-long-unique-password' \
  ./scripts/install-gateway.sh
```

On a first installation, the installer creates runtime directories, generates a random controller secret and an 825-day self-signed certificate containing the gateway IP SAN, writes an initial DIRECT-only Mihomo configuration, and enables the service/timer units. On later runs it updates the application, scripts, units, logging, sysctl, and site/Web environment files while preserving `settings.json`, the generated Mihomo configuration, device state, discovery state, and the existing TLS key pair. This makes the documented update procedure safe for an established gateway.

Open `https://GATEWAY_IP:9091/`, verify the certificate address, and sign in. Add at least one manual server or subscription and save it before installing the Merlin script. Until then, no client is redirected.

### 3. Install Merlin policy routing

Copy the router-side files from the cloned repository to Merlin:

```sh
ssh admin@192.168.50.1 'mkdir -p /tmp/merlingate/scripts /tmp/merlingate/merlin'
scp scripts/install-merlin.sh scripts/uninstall-merlin.sh \
  admin@192.168.50.1:/tmp/merlingate/scripts/
scp merlin/bypass-pbr admin@192.168.50.1:/tmp/merlingate/merlin/
```

Then open a Merlin SSH session and run:

```sh
cd /tmp/merlingate
env \
  GATEWAY_IP=192.168.50.2 \
  WEB_AUTH_USER=admin \
  WEB_AUTH_PASSWORD='same-as-gateway' \
  ROUTE_TABLE=178 \
  LAN_BRIDGE=br0 \
  ./scripts/install-merlin.sh
```

Credentials are stored in `/jffs/configs/mihomo-gateway.auth` with mode `0600`. Do not forward TCP 9091 from the Internet.

### 4. Verify

On Debian:

```sh
systemctl is-active mihomo mihomo-gateway-web mihomo-monitor.timer mihomo-discovery.timer
nft list table inet mihomo_gateway
ip rule show
ip route show table 100
ss -lntup | grep -E ':7895|:7896|:9091'
```

On Merlin:

```sh
cat /tmp/bypass-pbr.state
ipset list BYPASS_PROXY
ipset save BYPASS_BINDINGS
iptables -t mangle -S BYPASS_PBR
ip6tables -S BYPASS_IPV6
ip rule show
ip route show table 178
```

Select one non-critical client in the UI, test Rule Proxy, verify its public address and DNS behavior, and then test Direct mode. Do not begin by selecting all devices.

## Operations

### Backup

```sh
sudo /usr/local/sbin/mihomo-gateway-backup
cp -a /jffs/scripts/bypass-pbr /jffs/scripts/bypass-pbr.backup
cp -a /jffs/configs/mihomo-gateway.conf /jffs/configs/mihomo-gateway.conf.backup
```

Backups contain credentials and proxy configuration. Never commit them.

### Update

Pull the new version, make a backup, inspect the diff, and rerun the applicable installer. The Debian installer is intentionally idempotent for persistent runtime state: it preserves the controller secret, settings, generated Mihomo configuration, clients, device policy, and TLS key pair. It does refresh `site.env` and `web.env` from the supplied installation variables, so use the current address, interface, username, and password. The Merlin installer similarly refreshes its managed script, connection settings, credentials, and hooks without changing unrelated router configuration.

### Remove Merlin integration

```sh
./scripts/uninstall-merlin.sh
```

This removes the project cron entry, hooks, mangle chain, policy rule/table, ipset, and JFFS credentials without changing unrelated router features.

### Remove Debian runtime

Remove Merlin integration first, then run:

```sh
sudo ./scripts/uninstall-gateway.sh
```

Runtime files are removed. `/etc/mihomo-gateway` and `/var/backups/mihomo-gateway` are retained for recovery or explicit manual deletion.

## Security model

- UI/API access uses HTTPS plus Basic authentication.
- The generated certificate encrypts transport but is not publicly trusted. Verify its fingerprint or replace it with a private-CA certificate.
- The Mihomo controller is never exposed to the LAN.
- Audit entries exclude known secret fields, but backups contain the full runtime configuration.
- Share links and subscription URLs are credentials. Never put them in public Issues, screenshots, logs, or commits.

### Device outlet groups

![Device grouping with sample devices and outlets](docs/device-outlet-groups.jpg)

**Current** shows recent and unconfirmed devices plus all managed devices. Switch to **History** for older entries or **All** to search by name, address or MAC. **Manage** edits a label, pins a device, transfers its policy or removes the record. **Retention** controls daily cleanup. These actions take effect immediately. Save pending mode and group edits first. See [device retention and transfers](docs/reliability.md#device-retention-and-transfers).

In **Devices**, assign each proxy-enabled device to **Dedicated** or **Subscription**, then save. Use the same selector to move a device or return it to **Ungrouped** (direct access). Membership follows the saved MAC address. A first-time save requires assigning every currently proxied device; legacy installations keep their original routing until that save.

Keep a stable MAC for this Wi-Fi network. A fixed private address works. After a reboot or DHCP change, the gateway automatically follows the saved MAC once it learns the new IPv4 address and synchronizes both hosts. A different MAC needs explicit enrollment. See [address changes and upgrade order](docs/reliability.md#device-address-changes).

Select each group's outlet at the top of **Devices** after applying. Dedicated uses enabled manual servers and manual Auto. Subscription uses enabled subscription providers and initially rejects proxy requests until a subscription node is selected. Each group is independent. Rule-mode direct and reject rules still apply. The existing gateway-wide Merlin fail-open behavior and shared DNS path remain in place.

The first save restarts Mihomo to open the group listeners. On an existing gateway, install the updated application, web UI, and firewall script together before enabling groups.
- The UI is a trusted-LAN administrative service, not an Internet-facing control panel.
- Read [SECURITY.md](SECURITY.md) before publishing a fork or opening an Issue.

## Known limitations

- ARP discovery covers only reachable devices in the same Layer-2 broadcast domain. Sleeping clients, isolated Wi-Fi clients, and separate VLANs may not appear.
- A randomized private MAC is treated as a new device.
- IPv6 transparent proxying is not implemented. For Rule Proxy and Global Proxy devices, Merlin rejects forwarded IPv6 by source MAC so traffic cannot bypass the IPv4 policy. Direct devices retain normal IPv6 connectivity.
- Default resolvers and rule sets reflect the reference deployment. Review them for the local network and jurisdiction.
- The project does not manage Merlin firmware, install Mihomo binaries, provision proxy services, or guarantee performance on every kernel/router combination.
- Subscription compatibility depends on Mihomo; the management service is not a universal subscription converter.

## Project layout

```text
gateway/app/        Flask API, monitoring, discovery, Web UI
gateway/scripts/    nftables and backup scripts
gateway/systemd/    service and timer units
gateway/config/     sysctl, logrotate, journald settings
merlin/             Merlin policy-routing runtime
scripts/            native install, PVE template build/setup, uninstall, checks
examples/           secret-free examples
docs/               architecture and PVE LXC deployment notes
```

## Development checks

```sh
./scripts/check.sh
```

The check compiles Python, validates shell scripts, and rejects common private-key, subscription-token, and share-link patterns. GitHub Actions runs the same check on pushes and pull requests.

## Project provenance and acknowledgements

This repository was originally designed, deployed, diagnosed, documented, and published through a user-directed **ChatGPT/Codex** engineering session. ChatGPT/Codex remains the primary implementation and maintenance tool for the repository: it develops the Debian and Merlin integration, reviews live operating evidence, updates documentation, and prepares repository releases under the operator's direction. This is an explicit project provenance statement, not a claim that generated changes are automatically correct. Every deployment remains the administrator's responsibility and should be reviewed against the local network, firmware, kernel, Mihomo version, and law.

Special thanks to:

- [**ChatGPT**](https://chatgpt.com/) and [**Codex by OpenAI**](https://openai.com/codex/), for coding, debugging, testing, and optimization support.
- [**Mihomo / MetaCubeX**](https://github.com/MetaCubeX/mihomo), whose transparent proxy engine, Controller API, provider model, and rule formats form the gateway data plane.
- [**Asuswrt-Merlin**](https://www.asuswrt-merlin.net/) and its [source repository](https://github.com/Asuswrt-Merlin/asuswrt-merlin.ng), for the router platform, JFFS hooks, firewall environment, and policy-routing foundation used on the router side.
- [**Debian**](https://www.debian.org/), [**systemd**](https://systemd.io/), [**nftables**](https://www.netfilter.org/projects/nftables/), [**iptables**](https://www.netfilter.org/projects/iptables/), [**iproute2**](https://wiki.linuxfoundation.org/networking/iproute2), [**dnsmasq**](https://thekelleys.org.uk/dnsmasq/doc.html), [**nmap**](https://nmap.org/), [**Flask**](https://flask.palletsprojects.com/), and [**Gunicorn**](https://gunicorn.org/), which provide the operating-system and control-plane building blocks.
- [**Proxmox VE**](https://www.proxmox.com/en/products/proxmox-virtual-environment/overview), used to host the reference Debian gateway VM.
- [**Geist**](https://vercel.com/font) and [**Reicon**](https://reicon.dev/docs), used by the bilingual management UI.
- [**Chrome DevTools**](https://developer.chrome.com/docs/devtools/), [**Modern Web Guidance**](https://developer.chrome.com/docs/modern-web-guidance), and its [source project](https://github.com/GoogleChrome/modern-web-guidance-src), used to validate and refine the management experience.

No affiliation, endorsement, or warranty by these projects or vendors is implied. Their names identify the tools and open-source components used by the implementation.

## Disclaimer

This software is provided without warranty. Transparent interception and policy routing can interrupt connectivity or expose traffic if configured incorrectly. Test with non-critical devices, retain console access to both systems, and keep recoverable backups. Use it only on networks you are authorized to administer and only where the intended traffic handling is lawful.

## License

MIT. See [LICENSE](LICENSE).
