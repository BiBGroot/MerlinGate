# Architecture

## Design objective

The reference deployment uses a supported ASUS router with the vendor-tuned Broadcom wireless stack and Asuswrt-Merlin as the permanent LAN edge. That platform remains responsible for Wi-Fi, AiMesh, DHCP, NAT, firewalling, DDNS, port forwarding, and ordinary direct Internet access.

Full transparent proxying is deliberately moved to Debian. This avoids treating a router firmware upgrade or kernel modification as a prerequisite for complete TCP and UDP TPROXY support, while retaining the wireless performance and hardware integration for which the ASUS platform was selected. Merlin performs only device selection and policy routing; Debian provides nftables, policy routing, Mihomo, DNS handling, monitoring, and lifecycle management.

The split also reduces deployment cost and operational complexity for households, home labs, and small development organizations. An existing ASUS router can be paired with a low-cost physical Debian host or a small PVE virtual machine. Clients keep the ASUS router as their default gateway, require no local proxy software, and can be switched between direct, rule-proxy, and global-proxy modes centrally.

For repeatable PVE deployment, releases package the Debian side as a complete privileged LXC template and package the Merlin side separately for installation under JFFS. The LXC template preinstalls the data plane and management services; the Merlin package installs the router hooks, reconciliation job, device-selection path, and fail-open behavior. Neither artifact is presented as a complete gateway by itself.

This repository therefore implements full TPROXY **through the combined system**, not inside the ASUS router itself. Its boundary is intentional:

- ASUS/Broadcom and Asuswrt-Merlin retain the optimized wireless and router control plane.
- Debian and Mihomo provide the Linux transparent-proxy data plane.
- The management service joins device policy, proxy configuration, observation, audit, and fail-open behavior into one workflow.

## Data plane

1. Merlin's `BYPASS_PBR` chain marks traffic only from source devices selected in the management interface.
2. An `ip rule` sends marked traffic to a dedicated routing table whose next hop is the Debian gateway.
3. On Debian, rule-mode traffic to the validated Chinese IPv4 set is forwarded directly with SNAT. Remaining rule-mode traffic enters port `7895`; global-mode traffic enters port `7896`. Both are Mihomo TPROXY listeners.
4. Private, multicast, and link-local destinations return early on both systems and never enter the proxy path.
5. Return traffic from established inbound DNAT connections returns early on Merlin, preserving the original NAT and conntrack path.
6. Merlin's `BYPASS_DNS` chain DNATs ordinary TCP and UDP port 53 queries from selected devices to Debian port `1053`. MASQUERADE ensures that DNS replies return through Merlin for reverse NAT.
7. Because the data plane is IPv4-only, Merlin's `BYPASS_IPV6` chain rejects forwarded IPv6 from selected device MAC addresses. Direct devices retain their normal IPv6 path.

Port `1053` belongs to SmartDNS. Chinese-domain queries use its CN upstream group; other queries use Mihomo's loopback port `1054`. The generated profile uses `redir-host`, returning real addresses. SmartDNS caches answers persistently. When migrating an existing Fake-IP installation, clear its old persistent cache; client-side cached answers expire independently.

## Control plane

- The Flask/Gunicorn management service manages Mihomo only through the local Controller endpoint.
- A generated configuration must pass `mihomo -t` validation before it is replaced atomically; a failed application restores the previous configuration.
- Merlin uses HTTP Basic authentication to retrieve device policies and report health state.
- nmap performs ARP-based host discovery and does not scan ports. Merlin also reports DHCP assignments and REACHABLE neighbors. Replaying an unchanged lease cannot refresh the last-seen timestamp or undo a newer ARP observation.
- The saved MAC owns the device mode and outlet group. Both resolve from the same inventory snapshot. Sleeping devices retain their last known pair. Reassignment clears the previous owner's IP while preserving its policy.
- Merlin checks the source IP and MAC together in `BYPASS_PBR` and `BYPASS_DNS` before marking traffic or redirecting DNS. Debian updates the device sets when resolved addresses change without restarting Mihomo.
- SQLite stores line-quality and DNS-quality history. nftables and the Controller provide real-time per-device traffic, DNS packet counts, current egress distribution, encrypted-DNS observations, and UDP 443 observations. Audit and fail-open events use JSONL.
- A separate passive Ethernet collector stores per-MAC cumulative IPv4 TCP/UDP packet bytes in SQLite, including CN fast-path traffic. It reads Controller metadata and core logs for classification, preserves unclassified bytes, reports collection gaps and never changes the packet-processing rules. See [accounting scope](observability.md).

## Fail-open

Merlin removes policy routing and restores normal direct routing through the primary table when:

- configuration or credentials are missing;
- the gateway health check fails;
- device policy retrieval fails;
- an iptables or ipset update fails;
- a DNS redirection rule update fails; or
- the IPv6 guard cannot be installed while IPv6 is enabled; or
- policy-route installation fails.

If the gateway is unreachable when a failure occurs, Merlin records the reason in the router state file and reports it after connectivity is restored.

Cleanup removes DNS redirection and the IPv6 guard as well as policy routing. Recovery requires three successful health checks, normally at one-minute intervals. Health verifies services, DNS replies, TPROXY rules, listeners, and policy routing; it does not prove every external service is reachable. See [Reliability behavior](reliability.md) for tested behavior and remaining limits.
