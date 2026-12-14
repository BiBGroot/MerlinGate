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
