# Device traffic and incident timeline

The operations console defaults to Observability. Navigation switches between dedicated workspaces rather than scrolling a single long configuration page. Device traffic and its incident timeline follow the summary telemetry. Additional packet counters, DNS history and fail-open history remain below. Configuration controls stay mounted when switching workspaces, and observation does not show the configuration save bar. The UI supports English and Chinese and uses local system fonts.

The management UI reads `/api/device-traffic` on initial load and when Refresh is selected. No packet-processing rules or kernel accounting settings are changed.

Each device row shows upload and download bytes belonging to its currently active Mihomo connections, separated by DIRECT and proxy chains. Closed connections disappear. These values are snapshots, not lifetime, daily or billing totals. Unknown chains are counted as active connections but are not attributed to direct or proxy bytes. Devices not observed by the core have no measured core traffic; this does not mean they transferred no data.

The separate **Cumulative Internet traffic** table includes Chinese fast-path forwarding. `mihomo-traffic.service` passively reads Ethernet IPv4 TCP/UDP packets on the configured LAN interface, without promiscuous mode, and stores per-MAC upload/download totals in `/var/lib/mihomo-gateway/traffic.db`. Closed connections remain counted and totals survive collector restarts. DHCP address changes for a known MAC are grouped in the UI. The collector begins at its displayed start time and cannot reconstruct earlier traffic.

Counters measure IPv4 packet bytes (including IP/transport headers and retransmissions), not application payload bytes. They cover selected Rule/Global devices whose Internet traffic traverses this gateway. They exclude LAN/control traffic, IPv6, ICMP, and direct devices whose traffic never reaches the gateway. DNS queries DNATed and masqueraded by Merlin cannot be attributed to their original client at this observation point. Consequently this is gateway Internet traffic accounting, not an all-LAN billing meter.

Chinese fast-path classification follows the installed routing list and device policy. Other connections use Controller metadata and the core's connection log. Short connections are buffered briefly for classification; ambiguous or missing classifications are retained under **Unclassified**, never silently assigned to proxy or discarded. Policy/client metadata is refreshed periodically, so classification is observational rather than a billing guarantee during policy changes. Active-connection payload snapshots and packet-byte cumulative counters have different measurement units and must not be added together.

Only decoded header information and aggregate counts are retained; raw capture files and payloads are not written. The collector has a 20-percent-of-one-CPU quota, a 192 MB memory limit and lower CPU priority. SQLite commits occur every two seconds after a five-second classification buffer. Graceful collector shutdown flushes pending counts. A crash/power loss can lose the uncommitted window; downtime is not recoverable. Startup/coverage events, kernel drop counts and a heartbeat are shown. A stale heartbeat or nonzero drops means coverage is incomplete. No firewall, NAT, sysctl, conntrack accounting, or core setting is changed by the collector.

The backup script uses SQLite's online backup API to include a consistent `.traffic-TIMESTAMP.sqlite` snapshot. To restore counters, stop only `mihomo-traffic`, restore that snapshot as `traffic.db` after preserving the current database and its WAL, then start the collector. Do not overwrite an open SQLite database. Configuration restore alone does not restore traffic history.

The incident/change timeline merges recorded fail-open events, configuration/egress audit entries and failed DNS monitor samples, newest first, capped at 50 entries. It does not yet ingest systemd restart events or routing-list service failures. Events retain their existing source timestamps and retention policies.

In Quality, **Probe all** polls the monitor service until its actual task state becomes idle. The page then refreshes the result table and shows healthy/failed counts for newly recorded samples and a completion time. A failed monitor process is reported separately from an individual unreachable line. The status appears in a polite live region without moving keyboard focus. Loading a page while a probe is running resumes status observation without launching another probe. Polling updates only monitoring data, preserving unsaved configuration fields; it does not apply settings or restart the proxy core.

Quality, active/cumulative traffic, device data-plane counters and DNS health have sortable column headers. First activation sorts ascending; a second sorts descending. Numeric columns use underlying numeric values rather than formatted strings; traffic pairs sort by upload plus download bytes. Missing measurements stay last in either direction. Sort choices persist locally and are reapplied when monitoring data refreshes. Device inventory also offers Name, IP address and Policy sorting. These are presentation operations only; rule-provider order, device modes, server selection and unsaved configuration are not changed.

Deployment installs the independent collector and updates management code/static HTML with a graceful Gunicorn HUP. Mihomo and SmartDNS remain running. Validation covers synthetic packet direction/classification, avoidance of gateway-side SNAT double counting, database persistence, live counter growth and drop diagnostics, plus a local browser fixture in desktop/mobile viewports. Browser fixture data is not production evidence. The cumulative collector requires Ethernet capture and the `tcpdump` package; it does not start correctly on an unsupported capture link type, and reports stale coverage rather than inventing totals.
# Device path inspector and operations

Open **Devices → Inspect** for active Mihomo connections, rule matches and the actual outlet chain. CN fast-path and Mihomo ingress counters cover eligible IPv4 traffic seen on Debian since the active ruleset was loaded. An ingress count does not prove that a connection succeeded. Traffic that bypasses Debian is outside that scope.

The status ribbon shows the latest Merlin report and most recent successful policy application separately. Recovery progress is derived from Merlin's own reported state. Snapshot and restore are available in the operations bar. Restore preview blocks any change that would restart Mihomo. Diagnostic export contains an allowlisted summary and audit event types.

![Device inspection with sample data](device-inspector.jpg)

## Router health and fail-open

When withdrawing steering, Merlin removes its DNS redirection rules and uses `/usr/sbin/conntrack` when available to delete only selected clients' TCP and UDP DNS flows translated to the gateway's port 1053. Other connection state stays in place.

### DNS after WAN recovery

After a router reboot, an application may keep getting `10.0.0.1` for unrelated public names even when a fresh DNS query succeeds. A reused UDP socket can retain the WAN-down redirect to Merlin's `wanduck`. Check the affected client's original source port on Merlin, substituting its LAN address below.

```sh
client=192.168.50.10
conntrack -L -f ipv4 -p udp -s "$client" --orig-port-dst 53
grep 'wanduck DNS cleanup' /tmp/syslog.log
```

Inspect the reply tuple (the second `src` and `sport`). A stale mapping points to the router's LAN IP on port `18018`. After recovery, repeat the lookup in the affected application and check for the Debian gateway on port `1053`. Compare the answer with the application's previous result.

When steering becomes active or DNS rules are rebuilt, Merlin removes only matching IPv4 UDP flows from clients in `BYPASS_PROXY`. This requires `/usr/sbin/conntrack` and a nonempty `nvram get lan_ipaddr`. Zero matches are normally silent. No global flush occurs. This cleanup does not prevent router crashes or clear application caches.

### Health checks

Merlin uses `/health?scope=local` for fail-open decisions. This checks gateway services, controller, listeners, nftables and policy routing. The full `/health` endpoint also probes remote DNS names for diagnostics. While the installed routing and DNS rules are intact, the first failed health or policy request is logged and existing steering stays active. A second consecutive failed reconciliation withdraws steering. Recovery retains the three-success gate. Router logs include curl status, HTTP status, elapsed time and available failed checks for health failures.
