import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway/app"))
import discover
import gateway

A = "02:00:00:00:00:01"
B = "02:00:00:00:00:02"
C = "02:00:00:00:00:03"
OLD, NEW = "192.168.50.10", "192.168.50.20"


class Bindings(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.conf = self.root / "devices.conf"
        self.settings = {"devices": {"rule": [A], "global": [B]},
                         "device_groups": {"dedicated": [A], "subscription": [B]}}
        for target in (
            patch.multiple(discover, ROOT=folder.name, CLIENTS=self.root / "clients.json",
                           LOCK=self.root / "clients.lock", NETWORK="192.168.50.0/24",
                           EXCLUDED={"192.168.50.1", "192.168.50.2"}),
            patch.multiple(gateway, ROOT=folder.name, APPLY_LOCK=self.root / "apply.lock"),
            patch.object(gateway, "data_plane_status"),
            patch.object(gateway, "load_settings", return_value=self.settings),
        ):
            target.start()
            self.addCleanup(target.stop)
        self.run_cmd = patch.object(subprocess, "run").start()
        self.addCleanup(patch.stopall)

    def sync(self, text):
        with gateway.app.test_request_context("/api/leases", method="POST", data=text):
            gateway.leases()
        return gateway.router_policy()[0].split()

    def test_reboot_renew_and_move(self):
        initial = self.sync(f"100 {A} {OLD} Phone")
        self.assertEqual(self.sync(f"200 {A} {OLD} Phone"), initial)
        self.assertEqual(self.run_cmd.call_count, 1)
        moved = self.sync(f"300 {A} {NEW} Phone")
        self.assertIn(f"pair:{NEW},{A}", moved)
        self.assertNotIn(OLD, moved)
        self.assertIn(f"DEDICATED_RULE='{NEW}'", self.conf.read_text())
        self.run_cmd.assert_called_with(["systemctl", "reload", "mihomo-gateway-firewall"],
                                        check=True, timeout=15)

    def test_reuse_and_return(self):
        self.sync(f"100 {A} {OLD} Phone")
        self.assertEqual(self.sync(f"200 {C} {OLD} Phone"), [])
        self.assertNotIn(OLD, self.conf.read_text())
        self.assertIn(NEW, self.sync(f"200 {C} {OLD} Phone\n300 {A} {NEW} Phone"))

    def test_stale_sources_and_delayed_discovery(self):
        lease = f"100 {A} {OLD} Phone"
        self.sync(lease + f"\nneighbor {A} {NEW}")
        seen = discover.load_clients()[0]["last_seen"]
        for source in ("router", "networkmap", "nmap"):
            discover.merge_clients([dict(mac=A, ip=OLD)], source, seen - 1)
        self.assertIn(NEW, self.sync(lease))
        self.assertEqual(discover.load_clients()[0]["last_seen"], seen)

    def test_two_devices_swap(self):
        self.sync(f"100 {A} {OLD} Phone\n100 {B} {NEW} Laptop")
        self.sync(f"200 {B} {OLD} Laptop\n200 {A} {NEW} Phone")
        self.assertIn(f"SUBSCRIPTION_GLOBAL='{OLD}'", self.conf.read_text())
        self.assertIn(f"DEDICATED_RULE='{NEW}'", self.conf.read_text())

    def test_failed_reload_retries(self):
        self.sync(f"100 {A} {OLD} Phone")
        previous = self.conf.read_bytes()
        self.run_cmd.side_effect = subprocess.CalledProcessError(1, "reload")
        with self.assertRaises(subprocess.CalledProcessError):
            self.sync(f"200 {A} {NEW} Phone")
        self.assertEqual(self.conf.read_bytes(), previous)
        self.run_cmd.side_effect = None
        self.assertIn(NEW, self.sync(f"200 {A} {NEW} Phone"))
        self.assertEqual(self.run_cmd.call_count, 3)

    def test_conflicting_cache_and_invalid_addresses(self):
        discover.CLIENTS.write_text(json.dumps([dict(mac=A, ip=OLD), dict(mac=C, ip=OLD)]))
        self.assertEqual(gateway.device_bindings(self.settings), {})
        for ip in ("192.168.50.1", "203.0.113.7", "invalid"):
            self.assertEqual(self.sync(f"100 {B} {ip} Laptop"), [])

    def manage(self, action, macs, **kw):
        with gateway.app.test_request_context(json=dict(action=action, macs=macs, **kw)), patch.object(gateway, "audit_event"):
            return gateway.manage_inventory()

    def test_remove_lease_and_rediscover(self):
        lease = f"100 {C} {NEW} Guest"
        self.sync(lease)
        self.manage("remove", [C])
        self.sync(lease)
        self.assertFalse(discover.load_clients())
        discover.merge_clients([dict(mac=C, ip=NEW)], "nmap", discover.inventory()[0]["removed"] + 1)
        self.assertEqual(discover.load_clients()[0]["ip"], NEW)

    def test_cleanup_preserves_policy_pins_and_unknown(self):
        keys = [A, B, C, "02:00:00:00:00:04", "02:00:00:00:00:05"]
        rows = [dict(mac=k, name="Test", ip="", last_seen=1) for k in keys]
        rows[3]["pinned"] = True
        rows[4]["last_seen"] = 0
        discover.save_inventory(rows)
        with patch.object(gateway, "audit_event"):
            gateway.cleanup_inventory()
        self.assertEqual({x["mac"] for x in discover.load_clients()}, set(keys) - {C})

    def test_transfer_and_revoke_guard(self):
        self.sync(f"100 {A} {OLD} Phone\n100 {C} {NEW} New")
        with self.assertRaises(ValueError):
            self.manage("remove", [A])
        with patch.object(gateway, "apply_settings_locked") as apply:
            self.manage("transfer", [A], target=C, revoke=True)
            settings = apply.call_args.args[0]
            self.assertEqual(settings["device_groups"]["dedicated"], [C])
            self.assertEqual(settings["devices"]["rule"], [C])
            self.assertFalse(apply.call_args.kwargs["allow_core_restart"])
            self.assertEqual(gateway.device_bindings(settings), {C: NEW})
