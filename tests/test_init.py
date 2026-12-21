"""The initramfs picks the slot U-Boot loaded, prepares userdata and hands the boot bar on."""
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).parents[1]


def init_lines():
    return (ROOT / "init").read_text().splitlines()


def function(name):
    lines = init_lines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{name}() "))
    end = lines.index("}" if lines[start].endswith("{") else ")", start)
    return "\n".join(lines[start:end + 1])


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
            "storage_state || fail",
            'mount_slot_root "$root" || fail',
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

    def test_partitions_and_userdata_are_changed_only_by_the_storage_tool(self):
        self.assertIn('chroot /rofs /usr/libexec/onekvm/picokvm-prepare-storage "$@"',
                      function("prepare_storage"))
        self.assertIn("prepare_storage && mount -t ext4", function("mount_userdata"))
        code = "\n".join(line for line in init_lines() if not line.lstrip().startswith("#"))
        for tool in ("mkfs", "sfdisk", "partx", "dd "):
            self.assertNotIn(tool, code)

    def test_boot_is_mounted_read_write_for_root_only(self):
        mount = (ROOT / "boot.mount").read_text().splitlines()
        self.assertIn("Options=noatime,fmask=0177,dmask=0077", mount)
        self.assertIn("What=/dev/mmcblk1p1", mount)

    def test_the_layout_check_is_the_shared_one(self):
        state = function("storage_state")
        self.assertIn(". /usr/lib/onekvm/storage-layout.sh && . /usr/lib/onekvm/carrier-expand.sh", state)
        self.assertIn('[ "$storage_media" = picokvm-sd ]', state)
        self.assertIn("installed|carrier) ;;", state)
        # A missing library must not end PID 1.
        self.assertLess(state.index("[ -r /usr/lib/onekvm/carrier-expand.sh ]"),
                        state.index(". /usr/lib/onekvm/storage-layout.sh"))


class PrepareStorage(unittest.TestCase):
    """picokvm-prepare-storage with the shared storage functions and tools stubbed."""

    def run_tool(self, *args, media="picokvm-sd", select=0, grow=0, copy=0, userdata=True, blkid_rc=2, mkfs_rc=0):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            tools, calls = temp / "bin", temp / "calls"
            tools.mkdir()
            if userdata:
                (temp / "p4").write_text("")
            library = temp / "storage.sh"
            library.write_text(f"""
onekvm_storage_select() {{ storage_media=$TEST_MEDIA; userdata={temp}/p4; return {select}; }}
onekvm_carrier_grow_table() {{ echo "grow $*" >>"{calls}"; return {grow}; }}
onekvm_carrier_copy_root_b() {{ echo "copy-root-b" >>"{calls}"; return {copy}; }}
""")
            stubs = {
                "blkid": f'echo "blkid $*" >>"{calls}"; exit {blkid_rc}',
                "mkfs.ext4": f'echo "mkfs.ext4 $*" >>"{calls}"; exit {mkfs_rc}',
            }
            for name, body in stubs.items():
                path = tools / name
                path.write_text(f"#!/bin/sh\n{body}\n")
                path.chmod(path.stat().st_mode | stat.S_IXUSR)
            source = (ROOT / "picokvm-prepare-storage").read_text()
            loop = source[source.index("for library in"):source.index("done\n") + 5]
            script = (source.replace(loop, f". {library}\n")
                      .replace('[ -b "$userdata" ]', '[ -e "$userdata" ]'))
            result = subprocess.run(["/bin/sh", "-c", script, "sh", *args], capture_output=True,
                                    text=True, env={"PATH": f"{tools}:{os.environ['PATH']}",
                                                    "TEST_MEDIA": media})
            lines = calls.read_text().replace(str(temp), "").splitlines() if calls.exists() else []
            return result.returncode, lines

    def test_a_new_card_gets_the_ab_layout_and_ext4_userdata(self):
        self.assertEqual(self.run_tool(), (0, [
            "grow 524288",
            "blkid -p -D /p4",
            "mkfs.ext4 -q -F -L userdata -m 0 -E lazy_itable_init=1,lazy_journal_init=1 /p4",
        ]))

    def test_the_first_boot_copies_root_b_before_userdata(self):
        self.assertEqual(self.run_tool("--root-b", blkid_rc=0),
                         (0, ["grow 524288", "copy-root-b", "blkid -p -D /p4"]))

    def test_existing_userdata_is_kept(self):
        self.assertEqual(self.run_tool(blkid_rc=0), (0, ["grow 524288", "blkid -p -D /p4"]))

    def test_each_failure_has_its_own_status(self):
        self.assertEqual(self.run_tool(select=1), (1, []))
        self.assertEqual(self.run_tool(media="go-sd"), (1, []))
        self.assertEqual(self.run_tool("--root-b", grow=1), (1, ["grow 524288"]))
        self.assertEqual(self.run_tool("--root-b", copy=1), (2, ["grow 524288", "copy-root-b"]))
        # Root B is copied even when userdata cannot be used.
        self.assertEqual(self.run_tool("--root-b", userdata=False), (3, ["grow 524288", "copy-root-b"]))
        self.assertEqual(self.run_tool(blkid_rc=4), (3, ["grow 524288", "blkid -p -D /p4"]))
        self.assertEqual(self.run_tool(mkfs_rc=1)[0], 3)


class Checkpoints(unittest.TestCase):
    def test_checkpoints_follow_the_boot(self):
        names = [name for name, _, _ in checkpoints()]
        self.assertEqual(names, ["initramfs", "storage", "early", "sysinit", "basic", "screen", "done"])
        percents = [int(percent) for _, percent, _ in checkpoints()]
        # U-Boot draws 2% and 4% before Linux.
        self.assertGreater(percents[0], 4)
        self.assertEqual(percents, sorted(set(percents)))
        self.assertEqual(percents[-1], 100)


@unittest.skipUnless(shutil.which("busybox"), "needs BusyBox, as in the initramfs")
class Recovery(unittest.TestCase):
    """The shared Recovery hook runs before any slot is mounted."""

    def index(self, text):
        # A call is its own line; other statements start with the text.
        lines = init_lines()
        return next(i for i, line in enumerate(lines)
                    if line == text or (" " in text and line.startswith(text)))

    def run_script(self, script, tools=(), files=None):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            for name, data in (files or {}).items():
                (temp / name).write_bytes(data)
            bin_dir = temp / "bin"
            bin_dir.mkdir()
            busybox = shutil.which("busybox")
            for applet in ("hexdump", "sed", "mkdir", "printf", "cat", "grep"):
                os.symlink(busybox, bin_dir / applet)
            for name, body in tools:
                path = bin_dir / name
                path.write_text(f"#!{busybox} sh\n{body.replace('@TEMP@', str(temp))}\n")
                path.chmod(path.stat().st_mode | stat.S_IXUSR)
            script = script.replace("/run/", f"{temp}/run/").replace("@TEMP@", str(temp))
            result = subprocess.run([busybox, "sh", "-c", script], env={"PATH": str(bin_dir)},
                                    capture_output=True, text=True, check=True)
            calls = (temp / "calls").read_text() if (temp / "calls").exists() else ""
            status = temp / "run" / "onekvm-boot-fat" / "status"
            return result.stdout, calls, status.read_text().strip() if status.exists() else None

    def test_recovery_runs_before_the_slot_root_and_after_the_layout_check(self):
        order = [
            "storage_state || fail",
            "boot_fat_check",
            "first_boot_install",
            "recovery_check",
            'mount_slot_root "$root" || fail',
        ]
        positions = [self.index(text) for text in order]
        self.assertEqual(positions, sorted(positions))
        # The layout and userdata are made with the slot root released again.
        install = function("first_boot_install")
        self.assertLess(install.index("prepare_storage"),
                        install.index("umount /rofs || fail 'cannot release the slot root'"))

    def test_board_hooks_draw_the_screen(self):
        check = function("recovery_check")
        self.assertIn(". /init.d/20-recovery", check)
        self.assertIn("recovery_board_enter() { picokvm_recovery_enter; }", check)
        self.assertIn('recovery_board_addresses() { picokvm_recovery_addresses "$1"; }', check)
        self.assertIn("recovery_board_usb_ready() { picokvm_recovery_usb_ready; }", check)
        self.assertIn("ONEKVM_RECOVERY_USB_PRODUCT='OneKVM PicoKVM Recovery'", check)
        self.assertLess(check.index(". /init.d/20-recovery"), check.index("recovery_board_enter()"))

    def test_screen_lists_the_recovery_addresses(self):
        banner = ("OneKVM recovery web (system, dhcp)\\n  DHCP http://10.0.0.5/\\n  https://10.0.0.5/\\n"
                  "  FALLBACK http://192.168.233.10/\\n  https://192.168.233.10/\\n")
        script = "\n".join([function("recovery_text"), function("picokvm_recovery_enter"),
                            function("picokvm_recovery_addresses")]) + f"""
splash=1
picokvm_recovery_enter
picokvm_recovery_addresses "$(printf '{banner}')"
"""
        splash = 'for a in "$@"; do printf "%s|" "$a" >>@TEMP@/calls; done; printf "#" >>@TEMP@/calls'
        _, calls, _ = self.run_script(script, [("onekvm-boot-splash", splash)])
        usb = "USB: the whole SD card is a drive. Write the OneKVM PicoKVM image to it, then restart."
        finish, enter, addresses, _ = calls.split("#")
        self.assertEqual(finish, "finish|")
        self.assertEqual(enter, "--message|Recovery mode\nWaiting for an IP address\n\n" + usb + "|recovery|")
        self.assertEqual(addresses, "--message|Recovery mode\nhttps://10.0.0.5/\nhttps://192.168.233.10/\n\n"
                         + usb + "|recovery|")

    def test_no_panel_means_no_recovery_screen(self):
        script = "\n".join([function("recovery_text"), function("picokvm_recovery_enter"),
                            function("picokvm_recovery_addresses")]) + """
splash=
picokvm_recovery_enter
picokvm_recovery_addresses '  https://10.0.0.5/'
"""
        _, calls, _ = self.run_script(script, [("onekvm-boot-splash", "echo $* >>@TEMP@/calls")])
        self.assertEqual(calls, "")

    def usb_ready(self, answer_after, answer="SDP"):
        """Charger detection answers after `answer_after` waits (None: never)."""
        script = function("picokvm_recovery_usb_ready").replace(
            "/sys/class/extcon/", "@TEMP@/extcon/") + "\npicokvm_recovery_usb_ready\n"
        lines = "USB=0\nUSB-HOST=0\nSDP=0\nCDP=0\nDCP=0\nSLOW-CHARGER=0\n"
        done = lines.replace(f"{answer}=0", f"{answer}=1")
        usleep = (f'echo "usleep $1" >>@TEMP@/calls; '
                  f'[ $(grep -c usleep @TEMP@/calls) -lt {answer_after or 10**6} ] || '
                  f"printf '{done}' >@TEMP@/extcon/extcon0/state")
        initial = done if answer_after == 0 else lines
        script = f"mkdir -p @TEMP@/extcon/extcon0; printf '{initial}' >@TEMP@/extcon/extcon0/state\n" + script
        out, calls, _ = self.run_script(script, [("usleep", usleep)])
        return out, calls.splitlines()

    def test_the_gadget_waits_for_charger_detection(self):
        self.assertEqual(self.usb_ready(0), ("", []))
        out, calls = self.usb_ready(7)
        self.assertEqual((out, calls), ("", ["usleep 100000"] * 7))
        # A charger answer ends the wait too; the gadget then cannot connect anyway.
        self.assertEqual(len(self.usb_ready(3, "DCP")[1]), 3)

    def test_without_a_usb_host_the_gadget_starts_after_five_seconds(self):
        out, calls = self.usb_ready(None)
        self.assertEqual(len(calls), 50)
        self.assertIn("no USB host detected", out)

    def fat_check(self, state, fsck_rc=0):
        script = function("bytes_hex") + "\n" + function("boot_fat_check") + "\nboot_fat_check\n"
        script = script.replace("/dev/mmcblk1p1", "@TEMP@/p1")
        fsck = f'echo "fsck $*" >>@TEMP@/calls; exit {fsck_rc}'
        boot_sector = bytes(0x41) + bytes([state]) + bytes(512 - 0x42)
        out, calls, status = self.run_script(script, [("fsck.fat", fsck)], {"p1": boot_sector})
        return out, calls.splitlines(), status

    def test_a_clean_boot_partition_is_not_checked(self):
        _, calls, status = self.fat_check(0x00)
        self.assertEqual((calls, status), ([], None))
        _, calls, status = self.fat_check(0x02)
        self.assertEqual((calls, status), ([], None))

    def test_a_dirty_boot_partition_is_repaired(self):
        out, calls, status = self.fat_check(0x01, fsck_rc=1)
        self.assertEqual(len(calls), 1)
        self.assertIn("-a -w", calls[0])
        self.assertIsNone(status)
        self.assertIn("repaired", out)

    def test_a_failed_repair_is_recorded_for_recovery(self):
        _, calls, status = self.fat_check(0x01, fsck_rc=4)
        self.assertEqual(len(calls), 1)
        self.assertEqual(status, "failed")


@unittest.skipUnless(shutil.which("busybox"), "needs BusyBox, as in the initramfs")
class FirstBootInstall(unittest.TestCase):
    """A card written from the SD image gets its A/B layout and slot B before slot A boots."""

    def install(self, state="carrier", slot="A", marker=True, p4=False, prepare_rc=0,
                broken_fat=False, splash="1", fstype="squashfs"):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            fat = temp / "fat"
            (fat / "onekvm").mkdir(parents=True)
            (fat / "boot-a.itb").write_bytes(b"fit" * 1000)
            if marker:
                (fat / "onekvm" / "install-b").write_text("copy\n")
            if broken_fat:
                (fat / ".boot-b.itb.new").mkdir()
            block = temp / "block"
            block.mkdir()
            if p4:
                (block / "mmcblk1p4").mkdir()
            root_image = temp / "root.img"
            if fstype == "erofs":
                root_image.write_bytes(bytes(1024) + b"\xe2\xe1\xf5\xe0")
            else:
                root_image.write_bytes(b"hsqs")
            tools = temp / "bin"
            tools.mkdir()
            busybox = shutil.which("busybox")
            for applet in ("sha256sum", "rm", "cp", "mv", "cat", "mkdir", "printf", "tr", "hexdump"):
                os.symlink(busybox, tools / applet)
            for name, rc in (("mount", 0), ("umount", 0), ("sync", 0), ("onekvm-boot-splash", 0),
                             ("chroot", prepare_rc)):
                # One line per call: the install message has line breaks.
                (tools / name).write_text(f'#!{busybox} sh\n'
                                          f'printf "%s\\n" "{name} $(printf %s "$*" | tr "\\n" "~")" '
                                          f'>>{temp}/calls\nexit {rc}\n')
                (tools / name).chmod(0o755)
            functions = [function(name) for name in ("fail", "bytes_hex", "mount_slot_root",
                                                     "prepare_storage", "install_slot_b", "first_boot_install")]
            script = (f"install_fat={fat}\n"
                      "install_marker=$install_fat/onekvm/install-b\n"
                      + "\n".join(functions)
                      + f"\nslot={slot}\nsplash={splash}\ncarrier_state={state}\nroot={root_image}\n"
                      "first_boot_install\nrc=$?\nwait\necho rc=$rc\n")
            script = (script.replace("/sys/class/block/", f"{block}/")
                      .replace("/proc/sys/vm/drop_caches", f"{temp}/drop"))
            out = subprocess.run([busybox, "sh", "-c", script], env={"PATH": str(tools)},
                                 capture_output=True, text=True, check=True).stdout
            calls = (temp / "calls").read_text().replace(str(temp), "").splitlines() \
                if (temp / "calls").exists() else []
            files = sorted(str(path.relative_to(fat)) for path in fat.rglob("*") if path.is_file())
            boot_b = (fat / "boot-b.itb").read_bytes() if (fat / "boot-b.itb").exists() else None
            return int(out.split("rc=")[-1]), out, files, boot_b, calls

    def test_a_new_card_gets_the_layout_root_b_and_the_slot_b_fit(self):
        rc, _, files, boot_b, calls = self.install()
        self.assertEqual(rc, 0)
        self.assertEqual(files, ["boot-a.itb", "boot-b.itb"])
        self.assertEqual(boot_b, b"fit" * 1000)
        self.assertIn("chroot /rofs /usr/libexec/onekvm/picokvm-prepare-storage --root-b", calls)
        splash = [call for call in calls if call.startswith("onekvm-boot-splash")]
        self.assertEqual(splash, ["onekvm-boot-splash finish",
                                  "onekvm-boot-splash --message Installing OneKVM~~Do not disconnect power. message",
                                  "onekvm-boot-splash --progress initramfs boot",
                                  "onekvm-boot-splash animate"])
        # The slot root is released before the FAT is written.
        self.assertLess(calls.index("umount /rofs"), calls.index("mount -o remount,rw /fat"))
        self.assertEqual(calls[-3], "umount /fat")

    def test_first_boot_installs_slot_b_from_an_erofs_root(self):
        rc, _, files, _, calls = self.install(fstype="erofs")
        self.assertEqual(rc, 0)
        self.assertEqual(files, ["boot-a.itb", "boot-b.itb"])
        self.assertIn("mount -t erofs -o ro /root.img /rofs", calls)

    def test_slot_b_keeps_its_marker_until_root_b_is_copied(self):
        for prepare_rc in (1, 2):
            with self.subTest(prepare_rc=prepare_rc):
                rc, out, files, boot_b, _ = self.install(prepare_rc=prepare_rc)
                self.assertEqual(rc, 0)
                self.assertEqual(files, ["boot-a.itb", "onekvm/install-b"])
                self.assertIsNone(boot_b)
                self.assertIn("retrying at the next boot", out)

    def test_slot_b_is_installed_on_a_card_too_small_for_userdata(self):
        rc, out, files, _, _ = self.install(prepare_rc=3)
        self.assertEqual(rc, 0)
        self.assertEqual(files, ["boot-a.itb", "boot-b.itb"])
        self.assertIn("cannot create the userdata partition", out)

    def test_a_failed_fit_copy_keeps_the_marker(self):
        rc, out, files, boot_b, _ = self.install(state="installed", p4=True, broken_fat=True)
        self.assertEqual(rc, 0)
        self.assertIn("onekvm/install-b", files)
        self.assertIsNone(boot_b)
        self.assertIn("slot B install failed", out)

    def test_an_installed_card_boots_without_the_install_screen(self):
        rc, _, files, _, calls = self.install(state="installed", marker=False, p4=True)
        self.assertEqual(rc, 0)
        self.assertEqual(files, ["boot-a.itb"])
        self.assertEqual([call.split()[0] for call in calls], ["mount", "umount"])

    def test_a_card_without_userdata_gets_it_quietly(self):
        for slot in ("A", "B"):
            with self.subTest(slot=slot):
                rc, _, files, _, calls = self.install(state="installed", marker=False, slot=slot)
                self.assertEqual(rc, 0)
                self.assertIn("chroot /rofs /usr/libexec/onekvm/picokvm-prepare-storage", calls)
                self.assertFalse([call for call in calls if call.startswith("onekvm-boot-splash")])

    def test_only_slot_a_copies_slot_b(self):
        rc, _, files, _, calls = self.install(state="installed", slot="B", p4=True)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertIn("onekvm/install-b", files)


@unittest.skipUnless(shutil.which("busybox"), "needs BusyBox")
class ProtectedSlot(unittest.TestCase):
    def test_only_mount_verified_device(self):
        with tempfile.TemporaryDirectory() as work:
            tools = Path(work)
            os.symlink(shutil.which("busybox"), tools / "hexdump")
            device = tools / "verified"
            device.write_bytes(b"hsqs")
            raw = tools / "raw"
            raw.write_bytes(b"hsqs")
            mapper = tools / "onekvm-root-verity"
            mapper.write_text('#!/bin/sh\n[ "$1" = open ] && [ "$OK" = 1 ] || exit 1\necho "$VERIFIED"\n')
            mapper.chmod(0o755)
            script = "\n".join((function("bytes_hex"), function("mount_slot_root"),
                                'mount() { echo "$*"; }', 'mount_slot_root "$1"'))
            for ok in ("0", "1"):
                result = subprocess.run([shutil.which("busybox"), "sh", "-c", script, "sh", str(raw)],
                                        env={"PATH": work, "OK": ok, "VERIFIED": str(device)},
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, ok == "1", result.stderr)
                self.assertEqual(result.stdout.strip(), f"-t squashfs -o ro {device} /rofs" if ok == "1" else "")


if __name__ == "__main__":
    unittest.main()
