#!/usr/bin/python3
import copy
import fcntl
import hmac
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

import yaml
import discover
from discover import load_clients, merge_clients, valid_address
from flask import Flask, jsonify, request, send_from_directory

ROOT = "/etc/mihomo-gateway"
SETTINGS = f"{ROOT}/settings.json"
CONFIG = f"{ROOT}/config.yaml"
MONITOR_DB = "/var/lib/mihomo-gateway/monitor.db"
AUDIT_LOG = "/var/log/mihomo-gateway/audit.jsonl"
ROUTER_STATUS = "/var/lib/mihomo-gateway/router-status.json"
FAIL_OPEN_LOG = "/var/log/mihomo-gateway/fail-open.jsonl"
DATA_PLANE_STATE = "/var/lib/mihomo-gateway/data-plane.json"
API = "http://127.0.0.1:9090"
APPLY_LOCK = f"{ROOT}/apply.lock"
ROUTER_IP = os.environ.get("ROUTER_IP", "192.168.50.1")
GATEWAY_IP = os.environ.get("GATEWAY_IP", "192.168.50.2")
app = Flask(__name__, static_folder="/opt/mihomo-gateway/web")


@app.before_request
def require_authentication():
    username = os.environ.get("WEB_AUTH_USER")
    password = os.environ.get("WEB_AUTH_PASSWORD")
    if not username or not password:
        return jsonify({"error": "Web authentication is not configured"}), 503
    supplied = request.authorization
    if (supplied and hmac.compare_digest(supplied.username or "", username)
            and hmac.compare_digest(supplied.password or "", password)):
        return None
    return (jsonify({"error": "Authentication required"}), 401,
            {"WWW-Authenticate": 'Basic realm="MerlinGate", charset="UTF-8"'})


def load_settings():
    with open(SETTINGS, encoding="utf-8") as handle:
        settings = json.load(handle)
    settings.setdefault("monitor", {
        "current_interval": 1800,
        "other_interval": 7200,
        "retention_days": 30,
        "timeout_ms": 5000,
    })
    settings.setdefault("auto", {
        "url": "https://www.gstatic.com/generate_204",
        "interval": 1800,
        "tolerance": 80,
    })
    return settings


def audit_event(action, detail=""):
    os.makedirs(os.path.dirname(AUDIT_LOG), mode=0o750, exist_ok=True)
    row = {
        "ts": int(time.time()),
        "action": action,
        "detail": detail,
        "source": request.remote_addr or "local",
    }
    with open(AUDIT_LOG, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def audit_device_changes(before, after):
    def assignments(settings):
        rows = {}
        for field in ("device_groups", "devices"):
            for value, members in settings.get(field, {}).items():
                for mac in members:
                    rows.setdefault(mac.upper(), {})[field] = value
        return rows
    old, new = assignments(before), assignments(after)
    for mac in sorted(old.keys() | new.keys()):
        left, right = old.get(mac, {}), new.get(mac, {})
        if left != right:
            def describe(row):
                return f"{row.get('device_groups', 'ungrouped')}/{row.get('devices', 'direct')}"
            audit_event("device_policy", f"{mac}: {describe(left)} → {describe(right)}")


def device_bindings(settings):
    selected = {mac.upper() for group in settings["devices"].values() for mac in group}
    owners = {}
    for row in load_clients():
        ip = row.get("ip")
        if ip and valid_address(ip):
            owners.setdefault(ip, set()).add(row["mac"].upper())
    return {mac: ip for ip, macs in owners.items() if len(macs) == 1
            for mac in macs if mac in selected}


def resolve_device_ips(settings, clients):
    devices = settings.get("devices", {})
    return {
        mode: [clients[x.upper()] for x in devices.get(mode, []) if x.upper() in clients]
        for mode in ("rule", "global")
    }


def api(path, method="GET", body=None):
    settings = load_settings()
    headers = {"Authorization": f"Bearer {settings['controller_secret']}"}
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.loads(response.read() or b"{}")


def clean_proxy(proxy):
    value = copy.deepcopy(proxy)
    value.pop("enabled", None)
    return value


def build_config(settings):
    proxies = [clean_proxy(x) for x in settings["servers"] if x.get("enabled", True)]
    proxy_names = [x["name"] for x in proxies]
    bootstrap = proxy_names[0] if proxy_names else None
    providers = {}
    for item in settings["subscriptions"]:
        if not item.get("enabled", True):
            continue
        value = copy.deepcopy(item["config"])
        value["path"] = f"./providers/{item['name']}.yaml"
        if bootstrap:
            value["proxy"] = bootstrap
        else:
            value.pop("proxy", None)
        providers[item["name"]] = value
    rule_providers = {}
    for item in settings["rulesets"]:
        if not item.get("enabled", True):
            continue
        value = copy.deepcopy(item["config"])
        value["path"] = f"./rules/{item['name']}.{value['format']}"
        if bootstrap:
            value["proxy"] = bootstrap
        else:
            value.pop("proxy", None)
        rule_providers[item["name"]] = value
    provider_names = list(providers)
    if not proxy_names and not provider_names:
        raise ValueError("至少需要一台服务器或一个订阅源")
    auto = settings.get("auto", {})
    proxy_groups = []
    if len(proxy_names) >= 2:
        proxy_groups.append({
            "name": "MANUAL-AUTO",
            "type": "url-test",
            "proxies": proxy_names,
            "url": auto.get("url", "https://www.gstatic.com/generate_204"),
            "interval": int(auto.get("interval", 1800)),
            "tolerance": int(auto.get("tolerance", 80)),
            # Auto is a continuously evaluated policy.  When lazy is enabled,
            # changing the interval appears ineffective until the group is used.
            "lazy": False,
        })
    selectable = (["MANUAL-AUTO"] if len(proxy_names) >= 2 else []) + proxy_names
    proxy_groups.append({"name": "PROXY", "type": "select", "proxies": selectable, "use": provider_names})
    config = {
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": False,
        "find-process-mode": "off",
        "tcp-concurrent": True,
        "external-controller": "127.0.0.1:9090",
        "secret": settings["controller_secret"],
        "profile": {"store-selected": True, "store-fake-ip": True},
        "sniffer": {"enable": True, "sniff": {"TLS": {"ports": [443]}, "HTTP": {"ports": [80, "8080-8880"], "override-destination": True}, "QUIC": {"ports": [443]}}},
        "dns": {
            "enable": True,
            "listen": "127.0.0.1:1054",
            "ipv6": False,
            "cache-algorithm": "arc",
            "enhanced-mode": "redir-host",
            "fake-ip-range": "198.18.0.1/16",
            "fake-ip-filter": ["*.lan", "*.local", "*.home.arpa", "router.asus.com"],
            "default-nameserver": ["223.5.5.5", "119.29.29.29"],
            "nameserver": ["https://1.1.1.1/dns-query#PROXY"],
            "proxy-server-nameserver": ["223.5.5.5", "119.29.29.29"],
            "direct-nameserver": ["https://dns.alidns.com/dns-query", "https://doh.pub/dns-query"],
        },
        "proxies": proxies,
        "proxy-providers": providers,
        "proxy-groups": proxy_groups,
        "rule-providers": rule_providers,
        "listeners": [
            {"name": "tproxy-rule", "type": "tproxy", "listen": "0.0.0.0", "port": 7895, "udp": True},
            {"name": "tproxy-global", "type": "tproxy", "listen": "0.0.0.0", "port": 7896, "udp": True, "proxy": "PROXY"},
        ],
        "rules": ["IP-CIDR,198.18.0.0/16,PROXY,no-resolve"] + [f"RULE-SET,{x['name']},{x['target']}" for x in settings["rulesets"] if x.get("enabled", True)] + ["MATCH,PROXY"],
    }
    cn_domain = next((x for x in settings["rulesets"] if x.get("enabled", True) and x["name"] == "cn_domain"), None)
    if settings.get("device_groups") is not None:
        add_device_group_routes(config, selectable, provider_names)
    if cn_domain:
        config["dns"]["nameserver-policy"] = {"rule-set:cn_domain": ["https://dns.alidns.com/dns-query", "https://doh.pub/dns-query"]}
    return config


def add_device_group_routes(config, manual_nodes, providers):
    base_rules = config["rules"]
    config["sub-rules"] = {}
    group_rules = []
    for group, rule_port, global_port, choices, sources in (
        ("dedicated", 7897, 7898, manual_nodes, []),
        ("subscription", 7899, 7900, [], providers),
    ):
        outlet = f"DEVICE-{group.upper()}"
        config["proxy-groups"].append({
            "name": outlet,
            "type": "select",
            "proxies": choices or ["REJECT"],
            "use": sources,
        })
        rule_inbound = f"tproxy-{group}-rule"
        config["listeners"].extend([
            {"name": rule_inbound, "type": "tproxy", "listen": "0.0.0.0", "port": rule_port, "udp": True},
            {"name": f"tproxy-{group}-global", "type": "tproxy", "listen": "0.0.0.0", "port": global_port, "udp": True, "proxy": outlet},
        ])
        config["sub-rules"][group] = [
            ",".join(outlet if field == "PROXY" else field for field in rule.split(","))
            for rule in base_rules
        ]
        group_rules.append(f"SUB-RULE,(IN-NAME,{rule_inbound}),{group}")
    config["rules"] = group_rules + base_rules


def write_devices(settings, bindings=None, reload_firewall=False):
    if bindings is None:
        bindings = device_bindings(settings)
    devices = resolve_device_ips(settings, bindings)
    rule = ", ".join(devices["rule"]) or "192.0.2.1"
    glob = ", ".join(devices["global"]) or "192.0.2.1"
    content = f"RULE_DEVICES='{rule}'\nGLOBAL_DEVICES='{glob}'\n"
    groups = settings.get("device_groups", {})
    for group in ("dedicated", "subscription"):
        members = {mac.upper() for mac in groups.get(group, [])}
        selected = {
            mode: [mac for mac in settings["devices"].get(mode, []) if mac.upper() in members]
            for mode in ("rule", "global")
        }
        for mode, addresses in resolve_device_ips({"devices": selected}, bindings).items():
            content += f"{group.upper()}_{mode.upper()}='{', '.join(addresses)}'\n"
    path = f"{ROOT}/devices.conf"
    old = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as current:
            old = current.read()
    if content == old:
        return False
    candidate = path + ".new"
    with open(candidate, "w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    if not reload_firewall:
        os.replace(candidate, path)
        return True

    # Preserve the old inode so rollback does not require another file write.
    backup = path + f".previous.{os.getpid()}"
    had_previous = os.path.exists(path)
    if had_previous:
        os.link(path, backup)
    try:
        os.replace(candidate, path)
        try:
            subprocess.run(["systemctl", "reload", "mihomo-gateway-firewall"], check=True, timeout=15)
        except Exception:
            if had_previous:
                os.replace(backup, path)
            else:
                os.unlink(path)
            raise
    finally:
        if os.path.exists(backup):
            os.unlink(backup)
    return True


def wait_core():
    for _ in range(40):
        try:
            api("/version")
            return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("Mihomo 重启后控制接口未就绪")


def validate_settings(settings):
    for key in ("servers", "subscriptions", "rulesets", "devices", "controller_secret"):
        if key not in settings:
            raise ValueError(f"缺少配置字段：{key}")
    for key, label in (("servers", "服务器"), ("subscriptions", "订阅"), ("rulesets", "规则集")):
        names = [str(x.get("name", "")).strip() for x in settings[key]]
        if any(not x for x in names) or len(names) != len(set(names)):
            raise ValueError(f"{label}名称不能为空或重复")
    for item in settings["subscriptions"] + settings["rulesets"]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", item["name"]):
            raise ValueError("订阅和规则集名称只能使用字母、数字、下划线或短横线")
        uri = urllib.parse.urlsplit(item["config"].get("url", ""))
        if uri.scheme not in ("http", "https") or not uri.netloc:
            raise ValueError(f"{item['name']} 的地址无效")
    for item in settings["rulesets"]:
        if item.get("target") not in ("DIRECT", "PROXY", "REJECT"):
            raise ValueError(f"{item['name']} 的动作无效")
    rule = settings["devices"].get("rule", [])
    glob = settings["devices"].get("global", [])
    if set(rule) & set(glob):
        raise ValueError("同一设备不能同时使用规则代理和全局代理")
    for address in rule + glob:
        if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address.upper()):
            raise ValueError(f"设备 MAC 不可用：{address}")
    groups = settings.get("device_groups")
    if groups is not None:
        if not isinstance(groups, dict) or set(groups) != {"dedicated", "subscription"}:
            raise ValueError("设备分组无效")
        members = []
        for group in groups.values():
            if not isinstance(group, list) or any(not isinstance(mac, str) or not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac.upper()) for mac in group):
                raise ValueError("设备分组 MAC 无效")
            members.extend(mac.upper() for mac in group)
        if len(set(members)) != len(members) or not {mac.upper() for mac in rule + glob} <= set(members):
            raise ValueError("代理设备必须且只能属于一个分组")
    auto = settings.get("auto", {})
    uri = urllib.parse.urlsplit(auto.get("url", ""))
    if uri.scheme != "https" or not uri.netloc:
        raise ValueError("Auto 检测地址必须是有效 HTTPS 地址")
    if not 300 <= int(auto.get("interval", 0)) <= 86400:
        raise ValueError("Auto 检测周期必须在 5 分钟到 24 小时之间")
    if not 0 <= int(auto.get("tolerance", -1)) <= 1000:
        raise ValueError("Auto 延迟容差必须在 0 到 1000 毫秒之间")
    monitor = settings.get("monitor", {})
    for key in ("current_interval", "other_interval"):
        if not 600 <= int(monitor.get(key, 0)) <= 604800:
            raise ValueError("检测周期必须在 10 分钟到 7 天之间")
    if not 1 <= int(monitor.get("retention_days", 0)) <= 365:
        raise ValueError("监测历史保留时间必须在 1 到 365 天之间")
    if not 1000 <= int(monitor.get("timeout_ms", 0)) <= 15000:
        raise ValueError("检测超时必须在 1 到 15 秒之间")


def provider_nodes():
    rows = []
    try:
        configured = {x["name"] for x in load_settings().get("subscriptions", []) if x.get("enabled", True)}
        providers = api("/providers/proxies").get("providers", {})
        for source, provider in providers.items():
            if source not in configured:
                continue
            for proxy in provider.get("proxies", []):
                name = proxy.get("name")
                if name and not re.match(r"^(剩余流量|距离下次重置|套餐到期)", name):
                    rows.append({"name": name, "source": source, "type": proxy.get("type", ""), "udp": proxy.get("udp", False)})
    except Exception:
        pass
    return rows


def monitor_rows():
    if not os.path.exists(MONITOR_DB):
        return []
    db = sqlite3.connect(MONITOR_DB)
    db.row_factory = sqlite3.Row
    samples = db.execute("""
        SELECT s.node, s.source, s.kind, s.ts, s.ok, s.delay, s.error,
               (SELECT round(100.0 * avg(ok), 1) FROM samples x WHERE x.node=s.node AND x.ts >= strftime('%s','now')-86400) availability,
               (SELECT round(avg(delay), 0) FROM samples x WHERE x.node=s.node AND x.ok=1 AND x.ts >= strftime('%s','now')-86400) average_delay
        FROM samples s JOIN (SELECT node, max(ts) ts FROM samples GROUP BY node) latest
        ON latest.node=s.node AND latest.ts=s.ts ORDER BY s.source, s.node
    """).fetchall()
    db.close()
    return [dict(x) for x in samples]


def data_plane_counters():
    result = {
        "rule_devices": {"packets": 0, "bytes": 0},
        "global_devices": {"packets": 0, "bytes": 0},
        "dns_tcp": {"packets": 0, "bytes": 0},
        "dns_udp": {"packets": 0, "bytes": 0},
        "cn_direct": {"packets": 0, "bytes": 0},
        "devices": {},
    }
    try:
        output = subprocess.run(
            ["nft", "-j", "list", "table", "inet", "mihomo_gateway"],
            capture_output=True, text=True, check=True, timeout=3,
        ).stdout
        for item in json.loads(output).get("nftables", []):
            rule = item.get("rule", {})
            name = rule.get("comment")
            if name and name.startswith("device:"):
                _, mode, ip, protocol = name.split(":", 3)
                row = result["devices"].setdefault(ip, {"mode": mode, "tcp": {"packets": 0, "bytes": 0}, "udp": {"packets": 0, "bytes": 0}})
                for expression in rule.get("expr", []):
                    if "counter" in expression:
                        row[protocol] = expression["counter"]
                continue
            if name not in ("rule_devices", "global_devices", "dns_tcp", "dns_udp", "cn_direct"):
                continue
            for expression in rule.get("expr", []):
                if "counter" in expression:
                    for metric in ("packets", "bytes"):
                        result[name][metric] += expression["counter"][metric]
    except Exception:
        pass
    return result


def write_json_atomic(path, value):
    candidate = path + ".new"
    with open(candidate, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False)
    os.replace(candidate, path)


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return default


def data_plane_status(counters=None):
    counters = counters or data_plane_counters()
    total = sum(int(counters[name].get("bytes", 0)) for name in ("rule_devices", "global_devices"))
    state = read_json(DATA_PLANE_STATE, {"bytes": total, "last_proxy_activity": 0})
    previous = int(state.get("bytes", 0))
    if total > previous:
        state["last_proxy_activity"] = int(time.time())
    state["bytes"] = total
    try:
        connections = api("/connections").get("connections") or []
        proxied = [x for x in connections if any(y not in ("DIRECT", "REJECT") for y in x.get("chains", []))]
        state["active_proxy_connections"] = len(proxied)
        summary = {"direct": 0, "proxy": 0, "reject": 0, "udp_443": 0, "encrypted_dns": 0, "match_proxy": 0}
        encrypted_dns = {"dns.google", "cloudflare-dns.com", "one.one.one.one", "dns.quad9.net", "doh.pub", "dns.alidns.com"}
        for connection in connections:
            metadata = connection.get("metadata", {})
            chains = connection.get("chains", [])
            if "REJECT" in chains:
                summary["reject"] += 1
            elif chains and all(x == "DIRECT" for x in chains):
                summary["direct"] += 1
            else:
                summary["proxy"] += 1
                if str(connection.get("rule", "")).upper() == "MATCH":
                    summary["match_proxy"] += 1
            host = str(metadata.get("host", "")).lower().rstrip(".")
            destination_port = str(metadata.get("destinationPort", ""))
            network = str(metadata.get("network", "")).lower()
            if network == "udp" and destination_port == "443":
                summary["udp_443"] += 1
            if destination_port == "853" or host in encrypted_dns:
                summary["encrypted_dns"] += 1
        state["connections"] = summary
        if proxied:
            state["last_proxy_activity"] = int(time.time())
    except Exception:
        state.setdefault("active_proxy_connections", 0)
    write_json_atomic(DATA_PLANE_STATE, state)
    return state


def fail_open_events(limit=20):
    try:
        with open(FAIL_OPEN_LOG, encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
        return rows[-limit:][::-1]
    except Exception:
        return []


def recent_audit(limit=30):
    try:
        with open(AUDIT_LOG, encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
        return rows[-limit:][::-1]
    except Exception:
        return []


def apply_settings_locked(settings, *, allow_core_restart=True):
    validate_settings(settings)
    config = build_config(settings)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".yaml", dir=ROOT, delete=False) as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)
        candidate = handle.name
    result = subprocess.run(["/usr/local/bin/mihomo", "-t", "-f", candidate], capture_output=True, text=True, timeout=60)
    if result.returncode:
        os.unlink(candidate)
        raise ValueError((result.stdout + result.stderr).strip())
    settings_candidate = SETTINGS + ".new"
    old_settings = load_settings()
    old_config = open(CONFIG, encoding="utf-8").read() if os.path.exists(CONFIG) else ""
    new_config = open(candidate, encoding="utf-8").read()
    settings_changed = settings != old_settings
    config_changed = new_config != old_config
    if config_changed and not allow_core_restart:
        os.unlink(candidate)
        raise ValueError("Snapshot changes the Mihomo configuration and requires maintenance")
    group_outlets = ("DEVICE-DEDICATED", "DEVICE-SUBSCRIPTION")
    selections = {}
    if config_changed and old_settings.get("device_groups") is not None:
        for outlet in group_outlets:
            selections[outlet] = api(f"/proxies/{outlet}")["now"]
    backups = {}
    try:
        for source in (SETTINGS, CONFIG):
            if os.path.exists(source):
                backup = source + ".rollback.new"
                shutil.copy2(source, backup)
                backups[source] = backup
    except Exception:
        for path in list(backups.values()) + [source + ".rollback.new", candidate]:
            if os.path.exists(path):
                os.unlink(path)
        raise
    try:
        if settings_changed:
            with open(settings_candidate, "w", encoding="utf-8") as handle:
                json.dump(settings, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(settings_candidate, SETTINGS)
        if config_changed:
            os.replace(candidate, CONFIG)
        if config_changed:
            subprocess.run(["systemctl", "restart", "mihomo"], check=True, timeout=20)
            wait_core()
            if settings.get("device_groups") is not None:
                for outlet, selected in selections.items():
                    if selected in api(f"/proxies/{outlet}")["all"]:
                        api(f"/proxies/{outlet}", "PUT", {"name": selected})
        if write_devices(settings):
            subprocess.run(["systemctl", "reload", "mihomo-gateway-firewall"], check=True, timeout=15)
    except Exception:
        for source, backup in backups.items():
            os.replace(backup, source)
        write_devices(load_settings())
        units = ["mihomo-gateway-firewall", "mihomo"] if config_changed else ["mihomo-gateway-firewall"]
        subprocess.run(["systemctl", "reload" if not config_changed else "restart", *units], check=False, timeout=30)
        raise
    finally:
        for path in (candidate, settings_candidate, *backups.values()):
            if os.path.exists(path):
                os.unlink(path)


def apply_settings(settings):
    with open(APPLY_LOCK, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        apply_settings_locked(settings)


@app.post("/api/operations/snapshot")
def capture_operations_snapshot():
    with open(APPLY_LOCK, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.NamedTemporaryFile("w", dir=ROOT, encoding="utf-8", delete=False) as handle:
            json.dump({"ts": int(time.time()), "settings": load_settings()}, handle)
        os.replace(handle.name, f"{ROOT}/operations-snapshot.json")
    audit_event("snapshot_saved")
    return jsonify(ok=True)


@app.post("/api/operations/restore")
def restore_operations_snapshot():
    with open(APPLY_LOCK, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        snapshot = read_json(f"{ROOT}/operations-snapshot.json", {})
        if not snapshot:
            return jsonify(error="No saved snapshot"), 404
        settings = snapshot["settings"]
        current = load_settings()
        requires_restart = yaml.safe_dump(build_config(settings), allow_unicode=True, sort_keys=False) != open(CONFIG, encoding="utf-8").read()
        if request.json.get("preview") is True:
            return jsonify(ts=snapshot["ts"], requires_restart=requires_restart,
                           device_policy_changed=any(settings.get(key) != current.get(key)
                                                     for key in ("devices", "device_groups")))
        if request.json.get("snapshot_ts") != snapshot["ts"]:
            return jsonify(error="Snapshot changed. Preview again."), 409
        apply_settings_locked(settings, allow_core_restart=False)
    audit_event("snapshot_restored")
    return jsonify(ok=True)


@app.get("/api/operations/diagnostic")
def export_operations_diagnostic():
    settings = load_settings()
    router = read_json(ROUTER_STATUS, {})
    response = jsonify(
        observed_at=int(time.time()),
        router={"last_report": router.get("ts"), "applied_at": router.get("applied_at"),
                "rtt_ms": router.get("rtt_ms"), "mode": router.get("state", "").split(":")[0]},
        devices={mode: len(rows) for mode, rows in settings["devices"].items()},
        groups={group: len(rows) for group, rows in settings.get("device_groups", {}).items()},
        enabled_sources={key: sum(bool(item.get("enabled", True)) for item in settings[key])
                         for key in ("servers", "subscriptions", "rulesets")},
        event_types=[{"ts": item["ts"], "action": item["action"]} for item in recent_audit()],
    )
    response.headers["Content-Disposition"] = "attachment; filename=mihomo-gateway-diagnostic.json"
    response.headers["Cache-Control"] = "no-store"
    return response


def parse_uri(raw):
    uri = urllib.parse.urlsplit(raw.strip())
    kind = uri.scheme.lower()
    query = urllib.parse.parse_qs(uri.query)
    q = lambda name, default="": query.get(name, [default])[0]
    name = urllib.parse.unquote(uri.fragment) or f"{kind}-{uri.hostname}"
    if kind == "hysteria2":
        password = urllib.parse.unquote(uri.username or uri.password or "")
        if not password:
            raise ValueError("Hysteria2 链接缺少密码")
        return {"name": name, "type": "hysteria2", "server": uri.hostname, "port": uri.port or 443, "password": password, "sni": q("sni", uri.hostname), "udp": True, "enabled": True}
    if kind != "vless":
        raise ValueError("仅支持 hysteria2:// 和 vless://")
    uuid = urllib.parse.unquote(uri.username or "")
    if not uuid:
        raise ValueError("VLESS 链接缺少 UUID")
    network = q("type", "tcp").lower()
    proxy = {"name": name, "type": "vless", "server": uri.hostname, "port": uri.port or 443, "uuid": uuid, "tls": True, "servername": q("sni", uri.hostname), "network": network, "udp": True, "encryption": "", "enabled": True}
    if q("flow"):
        proxy["flow"] = q("flow")
    if network == "ws":
        proxy["ws-opts"] = {"path": q("path", "/")}
    if q("security") == "reality":
        if not q("pbk") or not q("sid"):
            raise ValueError("REALITY 链接缺少 pbk 或 sid")
        proxy["client-fingerprint"] = q("fp", "chrome")
        proxy["reality-opts"] = {"public-key": q("pbk"), "short-id": q("sid")}
    return proxy


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/favicon.ico")
def favicon():
    return "", 204


@app.get("/health")
def health():
    checks = {}
    for service in ("mihomo", "mihomo-gateway-firewall", "smartdns"):
        checks[service] = subprocess.run(
            ["systemctl", "is-active", "--quiet", service], timeout=3
        ).returncode == 0
    try:
        api("/version")
        checks["controller"] = True
    except Exception:
        checks["controller"] = False
    listeners = subprocess.run(
        ["ss", "-H", "-lntup"], capture_output=True, text=True, timeout=3
    ).stdout
    listener_rows = listeners.splitlines()
    checks["listeners"] = all(
        any(row.startswith(protocol) and f":{port} " in row for row in listener_rows)
        for protocol in ("tcp", "udp") for port in (1053, 7895, 7896)
    )
    checks["nftables"] = subprocess.run(
        ["nft", "list", "table", "inet", "mihomo_gateway"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
    ).returncode == 0
    rules = subprocess.run(
        ["ip", "rule", "show"], capture_output=True, text=True, timeout=3
    ).stdout
    routes = subprocess.run(
        ["ip", "route", "show", "table", "100"],
        capture_output=True, text=True, timeout=3,
    ).stdout
    checks["policy_route"] = "fwmark 0x1 lookup 100" in rules and "local default dev lo" in routes
    table = subprocess.run(["nft", "list", "table", "inet", "mihomo_gateway"], capture_output=True, text=True, timeout=3).stdout
    checks["tproxy_rules"] = all(f"tproxy ip to :{port}" in table for port in (7895, 7896))
    domains = () if request.args.get("scope") == "local" else ("qq.com", "github.com")
    for domain in domains:
        result = subprocess.run(["dig", "@127.0.0.1", "-p", "1053", domain, "A", "+short", "+tries=1", "+time=1"], capture_output=True, text=True, timeout=2)
        checks["dns_" + domain] = result.returncode == 0 and any(re.fullmatch(r"\d+\.\d+\.\d+\.\d+", line) for line in result.stdout.splitlines())
    ok = all(checks.values())
    return jsonify(ok=ok, checks=checks), 200 if ok else 503


@app.get("/api/state")
def state():
    settings = load_settings()
    try:
        runtime = api("/proxies/PROXY")
        auto_runtime = api("/proxies/MANUAL-AUTO") if "MANUAL-AUTO" in runtime.get("all", []) else {}
        core = True
    except Exception:
        runtime, auto_runtime, core = {}, {}, False
    counters = data_plane_counters()
    return jsonify(
        settings=settings,
        runtime=runtime,
        group_outlets={
            group: api(f"/proxies/DEVICE-{group.upper()}")
            for group in ("dedicated", "subscription")
        } if core and settings.get("device_groups") is not None else {},
        auto_runtime=auto_runtime,
        auto_active=runtime.get("now") == "MANUAL-AUTO",
        core=core,
        clients=load_clients(), retention=retention(), inventory_time=int(time.time()),
        providers=provider_nodes(),
        counters=counters,
        data_plane=data_plane_status(counters),
        router_status=read_json(ROUTER_STATUS, {}),
        fail_open=fail_open_events(),
        audit=recent_audit(),
    )


@app.get("/api/device-inspector/<mac>")
def device_inspector(mac):
    mac = mac.upper()
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
        return jsonify(error="Invalid device MAC"), 400
    client = next((row for row in load_clients() if row.get("mac", "").upper() == mac), None)
    if not client or not client.get("ip"):
        return jsonify(error="Device has no current address"), 404
    settings = load_settings()
    group = next((name for name, members in settings.get("device_groups", {}).items()
                  if mac in {member.upper() for member in members}), None)
    mode = next((name for name, members in settings["devices"].items()
                 if mac in {member.upper() for member in members}), "direct")
    rows = []
    for connection in api("/connections").get("connections") or []:
        metadata = connection.get("metadata", {})
        if metadata.get("sourceIP") != client["ip"]:
            continue
        rows.append({
            "start": connection.get("start"),
            "network": metadata.get("network"),
            "host": metadata.get("host") or metadata.get("destinationIP"),
            "port": metadata.get("destinationPort"),
            "rule": connection.get("rule"),
            "rule_payload": connection.get("rulePayload"),
            "chains": connection.get("chains") or [],
        })
    rows.sort(key=lambda item: item["start"] or "", reverse=True)
    counters = data_plane_counters()["devices"].get(client["ip"], {})
    paths = None
    if counters and (mode == "global" or "cn" in counters):
        cn = counters.get("cn", {"packets": 0, "bytes": 0})
        paths = {"cn": cn, "mihomo": {
            key: counters["tcp"][key] + counters["udp"][key] - cn[key]
            for key in ("packets", "bytes")
        }}
    return jsonify(
        ip=client["ip"], mode=mode, group=group, connections=rows[:50],
        path_counters=paths,
        observed_at=int(time.time()), scope="active_mihomo_connections",
    )


@app.get("/api/device-traffic")
def device_traffic():
    # This is a live connection snapshot, not a cumulative billing counter.
    snapshot = api("/connections")
    devices = {}
    for client in load_clients():
        ip = client.get("ip")
        if ip:
            devices[ip] = {"ip": ip, "name": client.get("name") or ip,
                           "direct": {"upload": 0, "download": 0, "connections": 0},
                           "proxy": {"upload": 0, "download": 0, "connections": 0},
                           "unknown": {"upload": 0, "download": 0, "connections": 0}}
    for connection in snapshot.get("connections") or []:
        ip = connection.get("metadata", {}).get("sourceIP")
        if ip not in devices:
            continue
        chains = connection.get("chains") or []
        if "REJECT" in chains:
            continue
        kind = "direct" if chains and all(x == "DIRECT" for x in chains) else "proxy" if chains else "unknown"
        row = devices[ip][kind]
        row["upload"] += int(connection.get("upload", 0))
        row["download"] += int(connection.get("download", 0))
        row["connections"] += 1
    events = [{"ts": x["ts"], "kind": "fail_open", "detail": x.get("reason", "")} for x in fail_open_events(50)]
    events += [{"ts": x["ts"], "kind": x.get("action", "audit"), "detail": x.get("detail", "")} for x in recent_audit(50)]
    db = sqlite3.connect(MONITOR_DB, timeout=2) if os.path.exists(MONITOR_DB) else None
    try:
        if db:
            for profile, domain, ts, error in db.execute("SELECT profile, domain, ts, error FROM dns_samples WHERE ok=0 ORDER BY ts DESC LIMIT 30"):
                events.append({"ts": ts, "kind": "dns_failure", "detail": f"{profile}: {domain}: {error}"})
    finally:
        if db:
            db.close()
    events.sort(key=lambda row: row["ts"], reverse=True)
    cumulative = {"devices": [], "status": {}, "gaps": []}
    traffic_db = "/var/lib/mihomo-gateway/traffic.db"
    if os.path.exists(traffic_db):
        connection = sqlite3.connect(f"file:{traffic_db}?mode=ro", uri=True, timeout=2)
        connection.row_factory = sqlite3.Row
        try:
            cumulative["devices"] = [dict(x) for x in connection.execute("SELECT mac,ip,kind,upload,download FROM totals")]
            cumulative["status"] = dict(connection.execute("SELECT key,value FROM status").fetchall())
            cumulative["gaps"] = [dict(x) for x in connection.execute("SELECT ts,detail FROM gaps ORDER BY ts DESC LIMIT 20")]
        finally:
            connection.close()
    return jsonify(ts=int(time.time()), scope="active_connections", devices=list(devices.values()), events=events[:50], cumulative=cumulative)


@app.get("/api/monitor")
def monitor_state():
    samples = monitor_rows()
    dns = []
    if os.path.exists(MONITOR_DB):
        db = sqlite3.connect(MONITOR_DB)
        db.row_factory = sqlite3.Row
        try:
            dns = [dict(x) for x in db.execute("""
                SELECT d.profile, d.domain, d.ts, d.ok, d.delay, d.error,
                       (SELECT round(100.0 * avg(ok), 1) FROM dns_samples d2
                        WHERE d2.profile=d.profile AND d2.ts >= strftime('%s','now')-86400) availability,
                       (SELECT round(avg(delay), 0) FROM dns_samples d2
                        WHERE d2.profile=d.profile AND d2.ok=1 AND d2.ts >= strftime('%s','now')-86400) average_delay,
                       (SELECT count(*) FROM dns_samples d2
                        WHERE d2.profile=d.profile AND d2.ts >= strftime('%s','now')-86400) sample_count,
                       (SELECT sum(ok) FROM dns_samples d2
                        WHERE d2.profile=d.profile AND d2.ts >= strftime('%s','now')-86400) success_count,
                       (SELECT count(*) - sum(ok) FROM dns_samples d2
                        WHERE d2.profile=d.profile AND d2.ts >= strftime('%s','now')-86400) failure_count,
                       (SELECT min(delay) FROM dns_samples d2
                        WHERE d2.profile=d.profile AND d2.ok=1 AND d2.ts >= strftime('%s','now')-86400) min_delay,
                       (SELECT max(delay) FROM dns_samples d2
                        WHERE d2.profile=d.profile AND d2.ok=1 AND d2.ts >= strftime('%s','now')-86400) max_delay
                FROM dns_samples d JOIN (
                    SELECT profile, max(ts) ts FROM dns_samples GROUP BY profile
                ) latest ON latest.profile=d.profile AND latest.ts=d.ts
                ORDER BY d.profile
            """).fetchall()]
        except sqlite3.OperationalError:
            dns = []
        finally:
            db.close()
    result = subprocess.run(
        ["systemctl", "show", "mihomo-monitor.service", "--property=ActiveState,Result,ExecMainStatus"],
        capture_output=True, text=True, check=True, timeout=5,
    )
    task = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    running = task["ActiveState"] in ("activating", "active", "deactivating")
    return jsonify(samples=samples, dns=dns, running=running, task=task)


@app.post("/api/monitor/run")
def monitor_run():
    if subprocess.run(["systemctl", "is-active", "--quiet", "mihomo-monitor.service"]).returncode == 0:
        raise ValueError("已有检测任务正在运行，请稍后重试")
    name = (request.get_json(silent=True) or {}).get("name", "").strip()
    available = {x["name"] for x in provider_nodes()}
    available.update(x["name"] for x in load_settings().get("servers", []) if x.get("enabled", True))
    if name and name not in available:
        raise ValueError("线路不存在或未启用")
    with open("/run/mihomo-monitor-force", "w", encoding="utf-8") as handle:
        handle.write(name)
    subprocess.run(["systemctl", "start", "--no-block", "mihomo-monitor.service"], check=True)
    return jsonify(ok=True)


@app.get("/api/monitor/history/<path:name>")
def monitor_history(name):
    if not os.path.exists(MONITOR_DB):
        return jsonify(rows=[])
    db = sqlite3.connect(MONITOR_DB)
    db.row_factory = sqlite3.Row
    rows = db.execute("SELECT ts,ok,delay,error FROM samples WHERE node=? ORDER BY ts DESC LIMIT 50", (name,)).fetchall()
    db.close()
    return jsonify(rows=[dict(x) for x in rows])


@app.post("/api/server/import")
def import_server():
    settings = load_settings()
    proxy = parse_uri(request.json.get("uri", ""))
    if any(x["name"] == proxy["name"] for x in settings["servers"]):
        raise ValueError("服务器名称已存在")
    settings["servers"].append(proxy)
    apply_settings(settings)
    audit_event("server_import", f"已添加手动服务器 {proxy['name']}")
    return jsonify(ok=True)


@app.post("/api/settings")
def save_settings():
    settings = request.json
    before = load_settings()
    apply_settings(settings)
    detail = (
        f"手动服务器 {len(before.get('servers', []))}→{len(settings.get('servers', []))}，"
        f"订阅 {len(before.get('subscriptions', []))}→{len(settings.get('subscriptions', []))}，"
        f"规则集 {len(before.get('rulesets', []))}→{len(settings.get('rulesets', []))}，"
        f"设备策略 {sum(map(len, before.get('devices', {}).values()))}→{sum(map(len, settings.get('devices', {}).values()))}"
    )
    audit_event("settings_apply", detail)
    audit_device_changes(before, settings)
    return jsonify(ok=True)


@app.post("/api/select")
def select_proxy():
    name = request.json["name"]
    group = request.json.get("group")
    if group is not None and group not in ("dedicated", "subscription"):
        raise ValueError("出口分组无效")
    outlet = f"DEVICE-{group.upper()}" if group else "PROXY"
    with open(APPLY_LOCK, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        api(f"/proxies/{outlet}", "PUT", {"name": name})
        audit_event("proxy_select", f"{outlet} → {name}")
    return jsonify(ok=True)


@app.post("/api/providers/<name>")
def update_provider(name):
    api("/providers/proxies/" + urllib.parse.quote(name), "PUT")
    audit_event("provider_update", f"已更新订阅 {name}")
    return jsonify(ok=True)


@app.get("/api/router-policy")
def router_policy():
    data_plane_status()
    with open(APPLY_LOCK, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        settings = load_settings()
        bindings = device_bindings(settings)
        devices = resolve_device_ips(settings, bindings)
        write_devices(settings, bindings, reload_firewall=True)
    rows = devices["rule"] + devices["global"]
    rows.extend(f"mac:{mac}" for mac in sorted(bindings))
    rows.extend(f"pair:{ip},{mac}" for mac, ip in sorted(bindings.items()))
    return "\n".join(rows) + "\n", 200, {"Content-Type": "text/plain"}


@app.post("/api/router-status")
def router_status():
    data = request.get_json(force=True)
    state = str(data.get("state", ""))[:200]
    rtt = data.get("rtt_ms")
    row = {"ts": int(time.time()), "state": state, "rtt_ms": rtt}
    previous = read_json(ROUTER_STATUS, {})
    row["applied_at"] = row["ts"] if state.startswith(("active:", "direct:")) else previous.get("applied_at")
    row["policy_state"] = state.partition(":")[0] if ":" in state else "unknown"
    recovery = re.match(r"recovering: (\d+)/(\d+) healthy checks", state)
    if recovery:
        row["recovery"] = {"passed": int(recovery[1]), "required": int(recovery[2])}
    event_only = bool(data.get("event_only"))
    if not event_only:
        write_json_atomic(ROUTER_STATUS, row)
    if state.startswith("fail-open:") and (event_only or state != previous.get("state")):
        os.makedirs(os.path.dirname(FAIL_OPEN_LOG), exist_ok=True)
        with open(FAIL_OPEN_LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"ts": row["ts"], "reason": state[10:].strip()}, ensure_ascii=False) + "\n")
    return jsonify(ok=True)


RETENTION = {"enabled": True, "minutes": 15, "hours": 24, "days": 30}


def retention():
    try:
        with open(f"{ROOT}/retention.json") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return RETENTION.copy()


def policy_macs(settings):
    return {mac.upper() for key in ("devices", "device_groups")
            for members in settings.get(key, {}).values() for mac in members}


def retire(rows, mac, now):
    rows[mac] = {"mac": mac, "ip": "", "removed": now}


def cleanup_inventory():
    now = int(time.time())
    marker = f"{ROOT}/inventory-cleanup"
    if os.path.exists(marker) and now - os.stat(marker).st_mtime < 86400:
        return
    with open(APPLY_LOCK, "w") as lock, open(discover.LOCK, "w") as clients:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(clients, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        prefs = retention()
        protected = policy_macs(load_settings())
        rows = {x["mac"]: x for x in discover.inventory()}
        expired = []
        for mac, row in rows.items():
            if "removed" in row:
                continue
            row.setdefault("first_seen", now)
            seen = row.get("last_live") or row.get("last_seen") or row["first_seen"]
            if (prefs["enabled"] and mac not in protected and not row.get("pinned")
                    and now - seen >= prefs["days"] * 86400):
                retire(rows, mac, now)
                expired.append(mac)
        discover.save_inventory(rows.values())
        if expired:
            audit_event("inventory_cleanup", ", ".join(expired))
        with open(marker, "w"):
            pass


@app.post("/api/inventory")
def manage_inventory():
    data = request.json
    action = data["action"]
    with open(APPLY_LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "retention":
            prefs = {key: data[key] for key in RETENTION}
            if (type(prefs["enabled"]) is not bool or
                    any(type(prefs[k]) is not int or prefs[k] < 1 for k in ("minutes", "hours", "days"))
                    or not prefs["minutes"] < prefs["hours"] * 60 <= prefs["days"] * 1440 <= 3650 * 1440):
                raise ValueError("Invalid retention intervals")
            with tempfile.NamedTemporaryFile("w", dir=ROOT, delete=False) as handle:
                json.dump(prefs, handle)
            os.replace(handle.name, f"{ROOT}/retention.json")
            audit_event("inventory_retention", json.dumps(prefs))
            return jsonify(ok=True)
        before = load_settings()
        settings = copy.deepcopy(before)
        protected = policy_macs(before)
        with open(discover.LOCK, "w") as clients:
            fcntl.flock(clients, fcntl.LOCK_EX)
            rows = {x["mac"]: x for x in discover.inventory()}
            known = {m for m, r in rows.items() if "removed" not in r}
            macs = set(data["macs"])
            if not macs or not macs <= known | protected:
                raise ValueError("Refresh the device list")
            now = int(time.time())
            target = data.get("target")
            if action == "edit" and len(macs) == 1:
                mac = next(iter(macs))
                row = rows.setdefault(mac, {"mac": mac, "ip": "", "name": "Unknown device", "first_seen": now})
                row.update(alias=data["alias"].strip()[:64], pinned=data["pinned"] is True)
            elif action == "pin":
                for mac in macs:
                    rows.setdefault(mac, {"mac": mac, "ip": "", "name": "Unknown device", "first_seen": now})["pinned"] = True
            elif action in ("remove", "transfer"):
                if macs & protected and data.get("revoke") is not True:
                    raise ValueError("Confirm policy removal")
                if action == "transfer":
                    if (len(macs) != 1 or not macs <= protected or target not in known - protected
                            or not rows[target].get("ip")):
                        raise ValueError("Invalid transfer target")
                    source = rows.get(next(iter(macs)), {})
                    if source.get("alias") and not rows[target].get("alias"):
                        rows[target]["alias"] = source["alias"]
                    if source.get("pinned"):
                        rows[target]["pinned"] = True
                else:
                    target = None
                for key in ("device_groups", "devices"):
                    for members in settings.get(key, {}).values():
                        if macs.intersection(m.upper() for m in members):
                            members[:] = [m for m in members if m.upper() not in macs]
                            if target:
                                members.append(target)
                for mac in macs:
                    retire(rows, mac, now)
                if settings != before:
                    apply_settings_locked(settings, allow_core_restart=False)
                    audit_device_changes(before, settings)
            else:
                raise ValueError("Invalid inventory action")
            discover.save_inventory(rows.values())
            audit_event("inventory_" + action, ", ".join(sorted(macs)) + (" -> " + target if target else ""))
    return jsonify(ok=True)


@app.post("/api/leases")
def leases():
    rows, neighbors = [], []
    for line in request.get_data(as_text=True).splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "neighbor":
            neighbors.append({"mac": parts[1], "ip": parts[2]})
        elif len(parts) >= 4 and parts[0].isdigit():
            rows.append({"mac": parts[1].upper(), "ip": parts[2], "name": parts[3] if parts[3] != "*" else "Unknown device"})
    merge_clients(rows, "dhcp")
    if neighbors:
        merge_clients(neighbors, "neighbor")
    try:
        cleanup_inventory()
    except Exception:
        app.logger.exception("Inventory cleanup failed")
    return jsonify(ok=True)


@app.post("/api/clientlist")
def clientlist():
    rows = []
    data = request.get_json(force=True)
    for router in data.values():
        for group in router.values():
            if not isinstance(group, dict):
                continue
            for mac, info in group.items():
                if not isinstance(info, dict) or not info.get("ip"):
                    continue
                rows.append({"mac": mac.upper(), "ip": info["ip"], "name": "Unknown device"})
    merge_clients(rows, "router")
    return jsonify(ok=True)


@app.post("/api/networkmap")
def networkmap():
    rows = []
    current = {x["mac"].upper(): x for x in load_clients() if x.get("mac")}
    for mac, info in request.get_json(force=True).items():
        key = mac.upper()
        if key in current and info.get("online") == 1 and info.get("name"):
            rows.append({"mac": key, "ip": current[key]["ip"], "name": info["name"]})
    merge_clients(rows, "networkmap")
    return jsonify(ok=True)


@app.errorhandler(Exception)
def error(exc):
    return jsonify(ok=False, error=str(exc)), 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=9091)
