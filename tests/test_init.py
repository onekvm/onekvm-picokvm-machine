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
        self.assertLess(next(i for i, line in enumerate(lines) if line.startswith("mount -t overlay")), storage)
        self.assertLess(storage, next(i for i, line in enumerate(lines) if 'mount --move "/$dir"' in line))
        self.assertLess(storage, next(i for i, line in enumerate(lines) if "exec switch_root" in line))



class Storage(unittest.TestCase):
    def index(self, text):
        lines = init_lines()
        return next(i for i, line in enumerate(lines) if line.startswith(text))

    def test_overlay_on_userdata_is_ready_before_switch_root(self):
        order = [
            'mount -t squashfs -o ro "$root" /rofs',
            "if ! mount_userdata; then",
            "migrate_userdata /userdata",
            "mkdir -p /userdata/upper /userdata/work /userdata/storage",
            "/usr/lib/onekvm/initramfs-kernel-overlay /rofs /userdata /userdata/upper",
            "mount -t overlay overlay -o lowerdir=/rofs,upperdir=/userdata/upper,workdir=/userdata/work /newroot",
            "mount --bind /userdata/storage /newroot/mnt/storage",
            'for dir in dev proc sys run; do',
            "exec switch_root",
        ]
        positions = [self.index(text) for text in order]
        self.assertEqual(positions, sorted(positions))

    def test_userdata_problems_never_stop_the_boot(self):
        lines = init_lines()
        fallback = lines.index("if ! mount_userdata; then")
        self.assertIn("mount -t tmpfs -o mode=0755 tmpfs /userdata || fail 'cannot mount temporary userdata'",
                      [line.strip() for line in lines[fallback:fallback + 6]])
        for text in ("migrate_userdata /userdata", "/usr/lib/onekvm/initramfs-kernel-overlay"):
            statement = lines[self.index(text)]
            if statement.endswith("||"):
                statement += lines[self.index(text) + 1]
            self.assertIn("|| echo", statement.replace("||    ", "|| "))
            self.assertNotRegex(statement, r"\bfail\b")

    def test_userdata_is_formatted_only_through_the_signature_check(self):
        self.assertIn("chroot /rofs /usr/libexec/onekvm/picokvm-prepare-storage /dev/mmcblk1p11",
                      function("prepare_userdata"))
        self.assertNotIn("mkfs", (ROOT / "init").read_text())

    def migrate(self, top):
        script = function("migrate_userdata") + '\nmigrate_userdata "$1"\n'
        return subprocess.run(["/bin/sh", "-c", script, "sh", str(top)])

    def test_old_top_level_files_move_into_storage_once(self):
        with tempfile.TemporaryDirectory() as temp:
            top = Path(temp)
            for name in ("lost+found", "onekvm/config", "upper", "work"):
                (top / name).mkdir(parents=True)
            (top / "ethaddr.txt").write_text("mac\n")
            (top / ".flash-result").write_text("ok\n")
            (top / "onekvm/config/web.json").write_text("{}\n")
            self.assertEqual(self.migrate(top).returncode, 0)
            self.assertEqual(sorted(path.name for path in top.iterdir()),
                             [".onekvm-storage-migrated", "lost+found", "storage", "upper", "work"])
            self.assertEqual(sorted(path.name for path in (top / "storage").iterdir()),
                             [".flash-result", "ethaddr.txt", "onekvm"])
            self.assertTrue((top / "storage/onekvm/config/web.json").is_file())
            # Later top-level entries, such as isolated module overlays, stay.
            (top / "onekvm-kernel-module-overlays").mkdir()
            self.assertEqual(self.migrate(top).returncode, 0)
            self.assertTrue((top / "onekvm-kernel-module-overlays").is_dir())

    def test_new_userdata_gets_an_empty_storage(self):
        with tempfile.TemporaryDirectory() as temp:
            top = Path(temp)
            (top / "lost+found").mkdir()
            self.assertEqual(self.migrate(top).returncode, 0)
            self.assertEqual(list((top / "storage").iterdir()), [])
            self.assertTrue((top / ".onekvm-storage-migrated").exists())

    def test_an_interrupted_move_resumes(self):
        with tempfile.TemporaryDirectory() as temp:
            top = Path(temp)
            (top / "storage/onekvm").mkdir(parents=True)
            (top / "openssh").mkdir()
            self.assertEqual(self.migrate(top).returncode, 0)
            self.assertEqual(sorted(path.name for path in (top / "storage").iterdir()),
                             ["onekvm", "openssh"])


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
