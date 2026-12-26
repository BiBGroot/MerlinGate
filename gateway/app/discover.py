#!/usr/bin/python3
import fcntl
import ipaddress
import json
import os
import re
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

ROOT = "/etc/mihomo-gateway"
CLIENTS = f"{ROOT}/clients.json"
LOCK = f"{ROOT}/clients.lock"
NETWORK = os.environ.get("LAN_CIDR", "192.168.50.0/24")
EXCLUDED = {
    os.environ.get("ROUTER_IP", "192.168.50.1"),
    os.environ.get("GATEWAY_IP", "192.168.50.2"),
}


def main():
    started = int(time.time())
    output = subprocess.run(
        ["nmap", "-sn", "-n", "-PR", NETWORK, "-oX", "-"],
        capture_output=True, check=True, timeout=45,
    ).stdout
    rows = []
    for host in ET.fromstring(output).findall("host"):
        if host.find("status").get("state") != "up":
            continue
        addresses = {x.get("addrtype"): x.get("addr") for x in host.findall("address")}
        ip, mac = addresses.get("ipv4"), addresses.get("mac", "").upper()
        if ip in EXCLUDED or not ip or not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
            continue
        hostname = host.find("hostnames/hostname")
        rows.append({"mac": mac, "ip": ip, "name": hostname.get("name") if hostname is not None else "Unknown device"})

    merge_clients(rows, "nmap", started)


def inventory():
    try:
        with open(CLIENTS, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return []


def load_clients():
    return [dict(row, name=row.get("alias") or row.get("name", "Unknown device"))
            for row in inventory() if "removed" not in row]


def save_inventory(rows):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=ROOT, delete=False) as handle:
        json.dump(list(rows), handle, ensure_ascii=False)
    os.replace(handle.name, CLIENTS)


def valid_address(ip):
    try:
        address = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    network = ipaddress.IPv4Network(NETWORK, strict=False)
    return (address in network and ip not in EXCLUDED
            and address not in (network.network_address, network.broadcast_address))


def merge_clients(rows, source, observed=None):
    # A lease is an assignment, not proof of current presence.
    now = int(time.time()) if observed is None else observed
    live = source in ("neighbor", "nmap")
    with open(LOCK, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = {x["mac"].upper(): x for x in inventory()}
        if source == "dhcp":
            # Forget the previous lease marker after removal, retaining the MAC policy.
            leased = {row["mac"].upper() for row in rows}
            for key, old in list(current.items()):
                if key not in leased:
                    if "removed" in old and now - old["removed"] > 86400:
                        del current[key]
                    old.pop("lease_ip", None)
        for row in rows:
            mac, ip = row["mac"].upper(), row["ip"]
            if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac) or not valid_address(ip):
                continue
            if mac not in current and source in ("router", "networkmap"):
                continue
            if mac in current and "removed" in current[mac]:
                if not live or now <= current[mac]["removed"]:
                    continue
                del current[mac]
            item = current.setdefault(mac, {"mac": mac, "name": "Unknown device", "ip": ""})
            item.setdefault("first_seen", now)
            if row.get("name") and row["name"] != "Unknown device":
                item["name"] = row["name"]
            item["sources"] = sorted(set(item.get("sources", [])) | {source})
            if "bound_at" not in item:
                item["last_seen"] = 0
            if source == "dhcp":
                if item.get("lease_ip") == ip:
                    continue
                item["lease_ip"] = ip
            elif not live:
                continue
            # A discovery job started before a new binding must not undo it.
            owners = [x for x in current.values() if x.get("ip") == ip and x is not item]
            if any(x.get("bound_at", 0) > now for x in [item, *owners]):
                continue
            for other in owners:
                if other.get("last_seen"):
                    other["last_live"] = other["last_seen"]
                other.update(ip="", bound_at=now, last_seen=0)
            if item.get("ip") != ip:
                item["last_seen"] = 0
            item.update(ip=ip, bound_at=now)
            if live:
                item["last_seen"] = now
                item["last_live"] = now
        save_inventory(current.values())


if __name__ == "__main__":
    main()
