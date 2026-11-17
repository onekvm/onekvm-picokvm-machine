"""The initramfs picks the slot U-Boot loaded and hands the boot bar on."""
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).parents[1]
UNITS = ROOT / "boot-splash" / "systemd"


def init_lines():
    return (ROOT / "init").read_text().splitlines()


def function(name):
    lines = init_lines()
    start = lines.index(f"{name}() {{")
    return "\n".join(lines[start:lines.index("}", start) + 1])


def checkpoints():
    source = (ROOT / "boot-splash" / "onekvm-boot-splash.c").read_text()
    table = source[source.index("boot_stages[] = {"):]
    table = table[:table.index("};")]
    return re.findall(r'\{ "([a-z]+)", (\d+), (\d+) \}', table)


class BootSlot(unittest.TestCase):
    def slot(self, cmdline):
        script = function("boot_slot") + '\nboot_slot "$1"\n'
        return subprocess.run(["/bin/sh", "-c", script, "sh", cmdline], check=True,
                              capture_output=True, text=True).stdout.strip()

    def test_rauc_slot_from_onekvm_u_boot(self):
        self.assertEqual(self.slot("console=ttyS0 android_slotsufix=_a rauc.slot=B"), "B")
        self.assertEqual(self.slot("rauc.slot=A root=/dev/mmcblk1p10"), "A")

    def test_vendor_u_boot_suffix(self):
        self.assertEqual(self.slot("android_slotsufix=_b root=/dev/mmcblk1p9"), "B")
        self.assertEqual(self.slot("android_slotsufix=_a"), "A")

    def test_slot_a_without_either(self):
        self.assertEqual(self.slot("console=ttyS0 root=/dev/mmcblk1p10"), "A")
        self.assertEqual(self.slot("rauc.slot=C android_slotsufix=_c"), "A")

    def test_slot_roots(self):
        lines = init_lines()
        self.assertIn("root=/dev/mmcblk1p9", lines)
        self.assertIn('[ "$slot" = B ] && root=/dev/mmcblk1p10', lines)


class BootBar(unittest.TestCase):
    def run_splash(self, framebuffer):
        lines = init_lines()
        start = lines.index("splash=")
        end = lines.index("fi", start)
        storage = next(line for line in lines if "progress storage" in line)
        script = "\n".join([function("wait_for")] + lines[start:end + 1] + ["wait", storage]) + "\n"
        with tempfile.TemporaryDirectory() as temp:
            tools, calls = Path(temp) / "bin", Path(temp) / "calls"
            tools.mkdir()
            for name, body in (("onekvm-boot-splash", f'printf "%s\\n" "$*" >>"{calls}"'),
                               ("usleep", ":")):
                path = tools / name
                path.write_text(f"#!/bin/sh\n{body}\n")
                path.chmod(path.stat().st_mode | stat.S_IXUSR)
            script = script.replace("/dev/fb0", framebuffer or str(Path(temp) / "missing"))
            subprocess.run(["/bin/sh", "-c", script], check=True,
                           env={"PATH": f"{tools}:{os.environ['PATH']}"})
            return calls.read_text().splitlines() if calls.exists() else []

    def test_boot_screen_starts_the_animator_and_marks_storage(self):
        with tempfile.NamedTemporaryFile() as framebuffer:
            self.assertEqual(self.run_splash(framebuffer.name),
                             ["--progress initramfs boot", "animate", "progress storage"])

    def test_no_panel_means_no_bar_calls(self):
        self.assertEqual(self.run_splash(None), [])

    def test_storage_is_marked_after_the_root_mount_and_before_dev_moves(self):
        lines = init_lines()
        storage = next(i for i, line in enumerate(lines) if "progress storage" in line)
        self.assertLess(next(i for i, line in enumerate(lines) if line.startswith("mount -t ext4")), storage)
        self.assertLess(storage, next(i for i, line in enumerate(lines) if 'mount --move "/$dir"' in line))
        self.assertLess(storage, next(i for i, line in enumerate(lines) if "exec switch_root" in line))



class Storage(unittest.TestCase):
    def test_userdata_is_mounted_after_the_root_and_before_switch_root(self):
        lines = init_lines()
        root = lines.index('mount -t ext4 -o rw "$root" /newroot || fail "slot $slot root mount failed"')
        storage = lines.index("mount -t ext4 -o noatime /dev/mmcblk1p11 /newroot/mnt/storage ||")
        self.assertLess(root, storage)
        self.assertLess(storage, next(i for i, line in enumerate(lines) if 'mount --move "/$dir"' in line))
        # A missing or unformatted userdata never stops the boot.
        self.assertNotIn("fail", lines[storage + 1])

    def test_the_root_system_only_prepares_userdata_the_initramfs_left(self):
        lines = (ROOT / "onekvm-picokvm-storage.service").read_text().splitlines()
        self.assertIn("ConditionPathIsMountPoint=!/mnt/storage", lines)
        self.assertIn("Before=local-fs.target", lines)
        self.assertIn("WantedBy=local-fs.target", lines)
        # Waiting for udev's device unit is what the initramfs mount avoids.
        self.assertFalse([line for line in lines if ".device" in line])
        self.assertFalse((ROOT / "mnt-storage.mount").exists())

class Checkpoints(unittest.TestCase):
    def test_checkpoints_follow_the_boot(self):
        names = [name for name, _, _ in checkpoints()]
        self.assertEqual(names, ["initramfs", "storage", "early", "sysinit", "basic", "screen", "done"])
        percents = [int(percent) for _, percent, _ in checkpoints()]
        # U-Boot draws 2% and 4% before Linux.
        self.assertGreater(percents[0], 4)
        self.assertEqual(percents, sorted(set(percents)))
        self.assertEqual(percents[-1], 100)

    def test_units_mark_root_checkpoints_without_holding_up_targets(self):
        self.assertEqual(sorted(path.name for path in UNITS.iterdir()), [
            "onekvm-boot-progress-basic.service",
            "onekvm-boot-progress-early.service",
            "onekvm-boot-progress-sysinit.service",
        ])
        for stage in ("early", "sysinit", "basic"):
            lines = (UNITS / f"onekvm-boot-progress-{stage}.service").read_text().splitlines()
            self.assertIn(f"ExecStart=-/usr/sbin/onekvm-boot-splash progress {stage}", lines)
            self.assertIn("Before=onekvm-device-screen-display.service", lines)
            self.assertIn("DefaultDependencies=no", lines)
            self.assertIn("RemainAfterExit=yes", lines)
            self.assertFalse([line for line in lines if re.match(r"Before=.*\.target", line)])
        self.assertIn("After=sysinit.target onekvm-boot-progress-early.service",
                      (UNITS / "onekvm-boot-progress-sysinit.service").read_text().splitlines())
        self.assertIn("After=basic.target onekvm-boot-progress-sysinit.service",
                      (UNITS / "onekvm-boot-progress-basic.service").read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
