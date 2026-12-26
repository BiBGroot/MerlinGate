# Reliability behavior

Selected clients use SmartDNS on port 1053. Chinese domains resolve through the local upstream group; other domains use Mihomo DNS on loopback port 1054. Mihomo now uses `redir-host`, so new DNS answers contain real addresses instead of Fake-IP addresses. Clear the SmartDNS persistent cache when migrating from Fake-IP; existing client caches expire independently.

Rule-mode devices bypass Mihomo for destinations in the validated Chinese IPv4 set. Global-mode devices retain their explicit global policy. List downloads are validated before installation; a coverage change greater than 20 percent requires operator review.

Merlin removes policy routing, DNS redirection, and the IPv6 guard when gateway health fails. Recovery requires three successful checks. The regular reconciliation interval is one minute; this is automatic recovery, not uninterrupted high availability. Gateway shutdown and startup were exercised in the reference VM deployment. After the reference router upgraded to 3006.102.9, a further controlled gateway reboot on 2026-12-01 verified service recovery, real-IP DNS and restoration of selected-device routing. See the [maintenance validation scope](maintenance-validation.md).

Health checks cover services, DNS replies, TPROXY rules, listeners, and policy routing. They do not prove every application or external destination is reachable. WAN, router, power, and upstream failures remain outside this mechanism.

Configuration saves validate the candidate and prepare operation-specific rollback copies before replacing active files. Backup preparation failure leaves active configuration untouched. Routing-list updates use an exclusive lock, stage both downloads, and restore installed lists after a reported activation failure. Power loss, SIGKILL, and disk-full paths have not received exhaustive fault-injection testing; the list pair is not a single atomic filesystem transaction. Do not describe this release as guaranteeing uninterrupted connectivity.

The router allows up to 30 seconds for the gateway health response, accommodating the endpoint's bounded sequential checks. Other API calls retain their four-second timeout. A health failure can therefore take longer to detect than a simple connection refusal.

For an online maintenance update, validate staged files, atomically rename them, and send HUP only to the Gunicorn master to replace workers gracefully. Do not restart Mihomo, SmartDNS, or networking, run the list updater, or reload packet-processing rules merely to load management code. Existing data-plane connections remain in place; client application behavior still requires observation.

## Device address changes

For an existing installation, update Debian's `gateway/app/discover.py` and `gateway/app/gateway.py` together and reload the web workers first. Then update `merlin/bypass-pbr` on a router supporting `hash:ip,mac` and iptables set matching with `src,src`. The new router script requires the paired policy response. Roll back Merlin first if needed. Older templates predating this change require the same upgrade.

After a client reconnects, a changed lease or a reachable neighbor can supply its new address on the next one-minute sync. If neither is available, allow for Debian's periodic ARP discovery and another sync. Check `ipset save BYPASS_BINDINGS` and `cat /tmp/bypass-pbr.state` on Merlin, then verify a new connection from the client. The device count includes retained bindings and does not indicate current Wi-Fi association.

An unrelated client reusing an old IP cannot inherit steering through that pair. MAC matching does not protect against deliberate spoofing. If the private MAC rotates, verify the new identity before assigning a policy. Existing sessions may require reconnection.

## Device retention and transfers

Keep Merlin as the default gateway for both DHCP and manually addressed clients. Reserve manually chosen addresses on the router. The inventory does not require a change to the router script.

- A reachable neighbor or ARP response counts as a sighting. The default online window is 15 minutes. Devices then appear offline and move to History after 24 hours. Sleep can look like absence. Unconfirmed entries have no usable current sighting and start an observation period when first recorded or upgraded.
- Current keeps pinned, grouped and proxy-enabled devices visible even during long absences. A display name alone does not pin a device. Use Manage to unpin or select several devices and choose Pin. Changing filters clears hidden selections.
- Retention sets the online window, history threshold and deletion age. The first successful lease upload when the daily check is due removes unmanaged records after 30 days by default. The age runs from the last observation, not from entry into History. Automatic removal can be disabled. Busy configuration locks defer the check to a later sync.
- Remove forgets the record. Confirm separately to revoke a managed device's group, mode and pin. A minimal suppression record prevents repeated DHCP reports from recreating it. It expires after the lease disappears and at least one day has elapsed. A fresh live observation can restore an ungrouped device sooner. Removal does not block network access.
- To replace a MAC, verify the destination in All, open Manage on the source, select an address with no existing group or proxy mode and choose Transfer policy. Confirm both MACs. The original authorization is removed. The destination inherits the mode, group and any source pin. An existing destination label takes precedence. Historical traffic stays under the original MAC.
- Inventory operations are audited. Policy changes use the existing firewall update and Merlin synchronization path. They are rejected if the generated configuration would require a core restart.

For an existing installation, deploy the matching discovery script, gateway application and web page together. Reload the web workers and refresh the browser. Keep the inventory, retention preferences and settings together when backing up.
