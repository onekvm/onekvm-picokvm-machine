"""The initramfs picks the slot U-Boot loaded, prepares userdata and hands the boot bar on."""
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
        self.assertEqual(self.slot("console=ttyS0 rauc.slot=B onekvm.build-id=x"), "B")
        self.assertEqual(self.slot("rauc.slot=A"), "A")

    def test_slot_a_without_one(self):
        self.assertEqual(self.slot("console=ttyS0"), "A")
        self.assertEqual(self.slot("rauc.slot=C"), "A")

    def test_slot_roots(self):
        lines = init_lines()
        self.assertIn("root=/dev/mmcblk1p2", lines)
        self.assertIn('[ "$slot" = B ] && root=/dev/mmcblk1p3', lines)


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
            "ab_layout || fail",
            'mount -t squashfs -o ro "$root" /rofs',
            "if ! mount_userdata; then",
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
        text = "/usr/lib/onekvm/initramfs-kernel-overlay"
        statement = lines[self.index(text)]
        if statement.endswith("||"):
            statement += lines[self.index(text) + 1]
        self.assertIn("|| echo", statement.replace("||    ", "|| "))
        self.assertNotRegex(statement, r"\bfail\b")

    def test_userdata_is_created_and_formatted_only_by_the_storage_tool(self):
        self.assertIn("chroot /rofs /usr/libexec/onekvm/picokvm-prepare-storage",
                      function("prepare_userdata"))
        source = (ROOT / "init").read_text()
        for tool in ("mkfs", "sfdisk", "partx"):
            self.assertNotIn(tool, source)


class PrepareStorage(unittest.TestCase):
    """picokvm-prepare-storage against a fake card, with the tools stubbed."""

    def run_tool(self, card_sectors=60000000, p4_start=None, blkid_rc=2):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            block, tools, calls = temp / "block", temp / "bin", temp / "calls"
            (block / "mmcblk1").mkdir(parents=True)
            (block / "mmcblk1" / "size").write_text("%d\n" % card_sectors)
            tools.mkdir()
            p4 = block / "mmcblk1p4"

            def add_p4(start):
                p4.mkdir()
                (p4 / "start").write_text("%d\n" % start)
                (temp / "mmcblk1p4").write_text("")

            if p4_start is not None:
                add_p4(p4_start)
            stubs = {
                "sfdisk": f'printf "sfdisk %s <%s>\\n" "$*" "$(cat)" >>"{calls}"',
                "partx": f'echo "partx $*" >>"{calls}"; mkdir -p "{p4}"; echo 1343488 >"{p4}/start"; '
                         f': >"{temp}/mmcblk1p4"',
                "blkid": f'echo "blkid $*" >>"{calls}"; exit {blkid_rc}',
                "mkfs.ext4": f'echo "mkfs.ext4 $*" >>"{calls}"',
                "sleep": ":",
            }
            for name, body in stubs.items():
                path = tools / name
                path.write_text(f"#!/bin/sh\n{body}\n")
                path.chmod(path.stat().st_mode | stat.S_IXUSR)
            script = ((ROOT / "picokvm-prepare-storage").read_text()
                      .replace("/sys/class/block", str(block))
                      .replace("disk=/dev/mmcblk1", f"disk={temp}/mmcblk1")
                      .replace('[ -b "$part" ]', '[ -e "$part" ]'))
            result = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True,
                                    env={"PATH": f"{tools}:{os.environ['PATH']}"})
            lines = calls.read_text().replace(str(temp), "").splitlines() if calls.exists() else []
            return result.returncode, lines

    def test_a_new_card_gets_userdata_up_to_its_end(self):
        rc, calls = self.run_tool()
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [
            "sfdisk --no-reread --no-tell-kernel --wipe never --wipe-partitions never -q -N 4 "
            "/mmcblk1 <start=1343488, type=83>",
            "partx --add --nr 4 /mmcblk1",
            "blkid -p -D /mmcblk1p4",
            "mkfs.ext4 -q -F -L userdata -m 0 -E lazy_itable_init=1,lazy_journal_init=1 /mmcblk1p4",
        ])

    def test_existing_userdata_is_kept(self):
        self.assertEqual(self.run_tool(p4_start=1343488, blkid_rc=0), (0, ["blkid -p -D /mmcblk1p4"]))

    def test_a_blank_userdata_partition_is_formatted(self):
        rc, calls = self.run_tool(p4_start=1343488)
        self.assertEqual(rc, 0)
        self.assertEqual(calls[-1].split()[0], "mkfs.ext4")

    def test_other_partitions_and_small_cards_are_left_alone(self):
        self.assertEqual(self.run_tool(p4_start=2758208), (1, []))
        self.assertEqual(self.run_tool(card_sectors=1343488 + 524287), (1, []))
        self.assertEqual(self.run_tool(p4_start=1343488, blkid_rc=4), (1, ["blkid -p -D /mmcblk1p4"]))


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
