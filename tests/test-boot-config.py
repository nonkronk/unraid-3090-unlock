#!/usr/bin/env python3
"""Offline Syslinux transformation tests; never accesses /boot or a GPU."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

script = Path(__file__).resolve().parents[1] / "runtime" / "configure-boot.py"
spec = importlib.util.spec_from_file_location("gpu_unlock_boot", script)
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)

ORIGINAL = """default menu.c32
menu title Unraid
timeout 50
label Unraid OS
  menu default
  kernel /bzimage
  append initrd=/bzroot modprobe.blacklist=acpi_cpufreq mitigations=auto
label Unraid OS Safe Mode
  kernel /bzimage
  append initrd=/bzroot unraidsafemode
"""


class BootConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.cfg = root / "syslinux.cfg"
        self.cfg.write_text(ORIGINAL)
        self.sysfs = root / "pci"
        self.sysfs.mkdir()
        self.plugin = root / "plugin"
        self.plugin.mkdir()
        card = self.sysfs / "0000:0a:00.0"
        card.mkdir()
        (card / "vendor").write_text("0x10de\n")
        (card / "device").write_text("0x2204\n")

    def test_configure_recovery_idempotence_and_disable(self):
        result = boot.configure(self.cfg, self.sysfs, self.plugin)
        self.assertIn("restart required", result)
        text = self.cfg.read_text()
        self.assertIn("gpu_unlock.targets=all", text)
        self.assertIn("modprobe.blacklist=acpi_cpufreq,nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm", text)
        self.assertIn("label Unraid OS (No GPU Unlock)", text)
        self.assertIn("append initrd=/bzroot modprobe.blacklist=acpi_cpufreq mitigations=auto\n", text)
        self.assertTrue((self.plugin / "enabled").is_file())
        self.assertEqual(boot.configure(self.cfg, self.sysfs, self.plugin),
                         "GPU Unlock boot entry already configured; left unchanged")
        self.assertEqual(self.cfg.read_text(), text)
        self.assertIn("restored", boot.disable(self.cfg, self.plugin))
        self.assertNotIn("gpu_unlock.targets=", self.cfg.read_text())
        self.assertNotIn("Unraid OS (No GPU Unlock)", self.cfg.read_text())
        self.assertEqual(self.cfg.read_text(), ORIGINAL)

    def test_reconciles_removed_target_and_preserves_new_boot_options(self):
        import json
        # Real-world failure: NVIDIA was already blacklisted before install.
        original = ORIGINAL.replace("acpi_cpufreq", "acpi_cpufreq,nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm")
        self.cfg.write_text(original)
        boot.configure(self.cfg, self.sysfs, self.plugin)
        extras = "usbcore.autosuspend=-1 nvme_core.default_ps_max_latency_us=0 pcie_aspm=off pcie_port_pm=off processor.nocst"
        drift = self.cfg.read_text().replace(" gpu_unlock.targets=all", " " + extras, 1)
        self.cfg.write_bytes(drift.replace("\n", "\r\n").encode())
        self.assertIn("restart required", boot.configure(self.cfg, self.sysfs, self.plugin))
        fixed = self.cfg.read_text()
        self.assertEqual(fixed.count("gpu_unlock.targets=all"), 1)
        self.assertEqual(fixed.count("label Unraid OS (No GPU Unlock)"), 1)
        self.assertEqual(fixed.count(extras), 2)
        saved = json.loads((self.plugin / "boot-setup.json").read_text())
        self.assertEqual(Path(saved["backup"]).read_text(), drift)
        self.assertTrue(Path(saved["backup"]).with_suffix(".json").is_file())
        self.assertIn("already configured", boot.configure(self.cfg, self.sysfs, self.plugin))
        self.assertEqual(self.cfg.read_text(), fixed)
        boot.disable(self.cfg, self.plugin)
        self.assertEqual(self.cfg.read_text(), original.replace("mitigations=auto", "mitigations=auto " + extras, 1))

    def test_reconciles_added_options_and_blacklist_drift(self):
        boot.configure(self.cfg, self.sysfs, self.plugin)
        drift = self.cfg.read_text().replace(
            "acpi_cpufreq,nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm",
            "acpi_cpufreq,other_driver,nvidia", 1).replace(
            "mitigations=auto", "mitigations=off", 1)
        self.cfg.write_text(drift)
        self.assertIn("Reconciled", boot.configure(self.cfg, self.sysfs, self.plugin))
        self.assertIn("other_driver,nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm",
                      self.cfg.read_text())
        boot.disable(self.cfg, self.plugin)
        self.assertEqual(self.cfg.read_text(), ORIGINAL.replace(
            "acpi_cpufreq mitigations=auto", "acpi_cpufreq,other_driver mitigations=off"))

    def test_refuses_reconciliation_if_recovery_changed(self):
        boot.configure(self.cfg, self.sysfs, self.plugin)
        drift = self.cfg.read_text().replace(" gpu_unlock.targets=all", "", 1)
        drift = drift.replace("append initrd=/bzroot modprobe.blacklist=acpi_cpufreq mitigations=auto",
                              "append initrd=/bzroot modprobe.blacklist=acpi_cpufreq mitigations=off")
        self.cfg.write_text(drift)
        record = (self.plugin / "boot-setup.json").read_text()
        with self.assertRaisesRegex(boot.SetupError, "fallback boot entry changed"):
            boot.configure(self.cfg, self.sysfs, self.plugin)
        self.assertEqual(self.cfg.read_text(), drift)
        self.assertEqual((self.plugin / "boot-setup.json").read_text(), record)

    def test_refuses_reconciliation_without_ownership_marker(self):
        boot.configure(self.cfg, self.sysfs, self.plugin)
        (self.plugin / "enabled").unlink()
        drift = self.cfg.read_text().replace(" gpu_unlock.targets=all", "", 1)
        self.cfg.write_text(drift)
        with self.assertRaisesRegex(boot.SetupError, "ownership marker"):
            boot.configure(self.cfg, self.sysfs, self.plugin)
        self.assertEqual(self.cfg.read_text(), drift)

    def test_refuses_invalid_explicit_target_and_duplicate_blacklist(self):
        boot.configure(self.cfg, self.sysfs, self.plugin)
        configured = self.cfg.read_text()
        for drift in (
            configured.replace("targets=all", "targets=0000:ff:00.0"),
            configured.replace("targets=all", "targets=all modprobe.blacklist=foo"),
        ):
            self.cfg.write_text(drift)
            with self.assertRaises(boot.SetupError):
                boot.configure(self.cfg, self.sysfs, self.plugin)
            self.assertEqual(self.cfg.read_text(), drift)

    def test_adopts_legacy_manual_setup_without_inventing_recovery(self):
        original = ORIGINAL.replace(
            "modprobe.blacklist=acpi_cpufreq mitigations=auto",
            "modprobe.blacklist=acpi_cpufreq,nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm "
            "mitigations=auto gpu_unlock.targets=0000:0a:00.0",
        )
        self.cfg.write_text(original)
        legacy = self.plugin.parent / "00-gpu-unlock"
        legacy.mkdir()
        (legacy / "enabled").touch()
        self.assertIn("Adopted", boot.configure(self.cfg, self.sysfs, self.plugin))
        self.assertEqual(self.cfg.read_text(), original)
        self.assertTrue((self.plugin / "enabled").is_file())
        self.assertTrue((self.plugin / "boot-setup.json").is_file())
        self.assertNotIn("No GPU Unlock", self.cfg.read_text())
        self.assertIn("restored", boot.disable(self.cfg, self.plugin))
        self.assertEqual(self.cfg.read_text(), ORIGINAL)

    def test_refuses_incomplete_legacy_boot_record(self):
        original = ORIGINAL.replace(
            "modprobe.blacklist=acpi_cpufreq mitigations=auto",
            "modprobe.blacklist=acpi_cpufreq,nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm "
            "mitigations=auto gpu_unlock.targets=0000:0a:00.0",
        )
        self.cfg.write_text(original)
        legacy = self.plugin.parent / "00-gpu-unlock"
        legacy.mkdir()
        (legacy / "enabled").touch()
        (legacy / "boot-setup.json").write_text("{}")
        with self.assertRaises(boot.SetupError):
            boot.configure(self.cfg, self.sysfs, self.plugin)
        self.assertFalse((self.plugin / "enabled").exists())
        self.assertEqual(self.cfg.read_text(), original)

    def test_migrates_legacy_managed_backup_and_restores_it(self):
        legacy = self.plugin.parent / "00-gpu-unlock"
        legacy.mkdir()
        boot.configure(self.cfg, self.sysfs, legacy)
        configured = self.cfg.read_text()
        self.assertTrue((legacy / "boot-setup.json").exists())
        result = boot.configure(self.cfg, self.sysfs, self.plugin)
        self.assertIn("Migrated", result)
        self.assertEqual(self.cfg.read_text(), configured)
        self.assertTrue((legacy / "boot-setup-transferred.json").is_file())
        self.assertFalse((legacy / "boot-setup.json").exists())
        self.assertTrue((self.plugin / "boot-setup.json").is_file())
        self.assertIn("restored", boot.disable(self.cfg, self.plugin))
        self.assertEqual(self.cfg.read_text(), ORIGINAL)

    def test_changed_boot_options_refuse_uninstall_without_disabling(self):
        boot.configure(self.cfg, self.sysfs, self.plugin)
        changed = self.cfg.read_text().replace("mitigations=auto", "mitigations=off", 1)
        self.cfg.write_text(changed)
        with self.assertRaises(boot.SetupError):
            boot.disable(self.cfg, self.plugin)
        self.assertEqual(self.cfg.read_text(), changed)
        self.assertTrue((self.plugin / "enabled").is_file())

    def test_missing_rollback_record_refuses_uninstall_without_disabling(self):
        (self.plugin / "enabled").touch()
        with self.assertRaises(boot.SetupError):
            boot.disable(self.cfg, self.plugin)
        self.assertTrue((self.plugin / "enabled").exists())
        self.assertEqual(self.cfg.read_text(), ORIGINAL)

    def test_multiple_cards_select_upstream_all(self):
        card = self.sysfs / "0000:0b:00.0"
        card.mkdir()
        (card / "vendor").write_text("0x10de")
        (card / "device").write_text("0x2484")
        boot.configure(self.cfg, self.sysfs, self.plugin)
        self.assertIn("gpu_unlock.targets=all", self.cfg.read_text())
        self.assertTrue((self.plugin / "enabled").exists())

    def test_install_while_gpu_passed_through_preserves_binding_and_rollback(self):
        driver = Path(self.temp.name) / "vfio-pci"
        driver.mkdir()
        card = self.sysfs / "0000:0a:00.0"
        (card / "class").write_text("0x030000")
        (card / "driver").symlink_to(driver)
        # The reported host already had an NVIDIA blacklist before installing.
        original = ORIGINAL.replace("acpi_cpufreq", "acpi_cpufreq,nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm")
        self.cfg.write_text(original)
        self.assertIn("restart required", boot.configure(self.cfg, self.sysfs, self.plugin))
        configured = self.cfg.read_text()
        self.assertEqual(configured.count("gpu_unlock.targets=all"), 1)
        self.assertIn("already configured", boot.configure(self.cfg, self.sysfs, self.plugin))
        self.assertEqual(self.cfg.read_text(), configured)
        self.assertEqual((card / "driver").resolve(), driver.resolve())
        self.assertIn("restored", boot.disable(self.cfg, self.plugin))
        self.assertEqual(self.cfg.read_text(), original)
        self.assertEqual((card / "driver").resolve(), driver.resolve())
        self.assertIn("restart required", boot.configure(self.cfg, self.sysfs, self.plugin))
        self.assertEqual((card / "driver").resolve(), driver.resolve())

    def test_vfio_audio_only_and_other_driver_rejected(self):
        card = self.sysfs / "0000:0a:00.0"
        for driver_name, pci_class in (("vfio-pci", "0x040300"), ("nouveau", "0x030000")):
            with self.subTest(driver=driver_name, pci_class=pci_class):
                driver = Path(self.temp.name) / driver_name
                driver.mkdir()
                (card / "class").write_text(pci_class)
                (card / "driver").symlink_to(driver)
                with self.assertRaises(boot.SetupError):
                    boot.configure(self.cfg, self.sysfs, self.plugin)
                self.assertEqual(self.cfg.read_text(), ORIGINAL)
                self.assertFalse((self.plugin / "enabled").exists())
                (card / "driver").unlink()

    def test_default_boot_entry_required(self):
        self.cfg.write_text(ORIGINAL.replace("  menu default\n", ""))
        with self.assertRaises(boot.SetupError):
            boot.configure(self.cfg, self.sysfs, self.plugin)


if __name__ == "__main__":
    unittest.main()
