# PicoKVM platform integration

These are coordinator checks, not device results. No kernel/OE build,
deployment, device access, or network access was performed for these changes.

## Stable Ethernet identity

The RV1106 OTP provider exposes only the first 64 bytes of the read-only
public window. CPU-id is the 16 bytes at offset `0x0a`. Reads use ECC-enabled
two-byte words, including unaligned reads, following the compatible read
sequence and clock/reset names in locally available Rockchip sources.
No bootloader environment variables are read.

PicoKVM's GMAC consumes that cell as `cpu-id`. Without a valid explicit DT
MAC, it takes SHA-256(CPU-id)'s first six bytes and changes the first byte to
`(byte & 0xfc) | 0x02` (local unicast). This happens before kernel DHCP/NFS
root, not just in userspace. Other boards without this cell are unchanged.
Valid explicit DT MACs take precedence. OTP failures deliberately prevent
Ethernet probe rather than silently returning to a random identity.

```sh
dd if=/sys/bus/nvmem/devices/rockchip-otp0/nvmem bs=1 skip=10 count=16 2>/dev/null | od -An -tx1
dd if=/sys/bus/nvmem/devices/rockchip-otp0/nvmem bs=1 skip=10 count=16 2>/dev/null | sha256sum
cat /sys/class/net/eth0/address /sys/class/net/eth0/addr_assign_type
dmesg | grep -Ei 'otp|stmmac|dwmac|ethernet'
```

Expect 16 CPU-id bytes that are neither all zero nor all `ff`, a MAC matching
the digest/mask rule, assignment type `0`, and no OTP timeout/probe failure.
Compare at least two cold boots: the address must stay identical. Also boot
the existing NFSv3 rescue path: `findmnt -n -o FSTYPE /` must report `nfs`
and kernel DHCP must work before userspace.

## R7 config and distro overrides

The fragment removes unrelated ARM platforms, SMP, unrelated Rockchip
clocks, PCI/SATA/flash, host USB controllers, DRM, host HID, absent PMICs and
controllers, wireless/CAN/NFC, and unused filesystems/protocols. IPv6,
optional storage/VPN modules and legacy/nft firewall facilities remain.
The host USB core stays enabled for the distro's optional `USB_STORAGE=m`
package checks, but no PicoKVM host controller is enabled. Capture,
ISP/VEPU/KMPP, RGA, crypto, panel, touch and DMA/CMA implementations remain.

Remove these exact assignments from the read-only distro file
`meta-onekvm-picokvm/recipes-kernel/linux/linux-rv1106/onekvm-picokvm-nfs.cfg`:

| Current line | Assignment |
| --- | --- |
| 19 | `CONFIG_IP_PNP_RARP=y` |
| 29 | `CONFIG_DWMAC_GENERIC=y` |
| 39 | `CONFIG_SPI_ROCKCHIP_SFC=y` |
| 42 | `CONFIG_MTD=y` |
| 43 | `CONFIG_MTD_SPI_NOR=y` |

The later `do_configure_storage_modules` task restores NFSv4/NFSD from the
shared storage fragment. In the PicoKVM-only recipe append, use
`scripts/config --file ${B}/.config --disable NFS_V4 --disable NFSD` after
that merge, then rerun `olddefconfig` with the existing OE toolchain arguments.
`do_configure_storage_modules:append:onekvm-picokvm()` can do this. Do not
change other machines' shared fragments. XFS/Btrfs staying optional `=m`
does not add their text to the resident kernel. NFSv3/root-NFS stay built in.

Verify the final target config, not only the source fragment:

| Expected | Symbols |
| --- | --- |
| Built in | `ARCH_ROCKCHIP`, `CLK_RV1106`, `STMMAC_ETH`, `DWMAC_ROCKCHIP`, `NVMEM_ROCKCHIP_OTP`, `NVMEM_LAYOUTS`, `HW_RANDOM_ROCKCHIP` |
| Built in | `NFS_FS`, `NFS_V3`, `ROOT_NFS`, `IP_PNP_DHCP`, `EXT4_FS`, `OVERLAY_FS`, `SQUASHFS` |
| Built in | `USB_DWC3_GADGET`, `USB_CONFIGFS_F_HID`, `USB_CONFIGFS_MASS_STORAGE`, `USB_CONFIGFS_F_FS`, `USB_CONFIGFS_ECM`, `USB_CONFIGFS_NCM` |
| Built in | `VIDEO_ROCKCHIP_CIF`, `ROCKCHIP_KMPP`, `VIDEO_ROCKCHIP_RGA`, `CRYPTO_DEV_ROCKCHIP_V3`, `FB_TFT_ST7789V`, `TOUCHSCREEN_HYNITRON_CST816X` |
| Built in | `CGROUPS`, `CGROUP_SCHED`, `CGROUP_PIDS`, `CGROUP_DEVICE`, `FHANDLE`, `INOTIFY_USER`, `EPOLL`, `SIGNALFD`, `TIMERFD`, `UNIX98_PTYS`, `SECCOMP_FILTER` |
| Available modules | `F2FS_FS`, `BLK_DEV_NBD`, `ZRAM`, `CIFS`, `NF_TABLES`, `NFT_CT`, `NFT_COMPAT`, `NETFILTER_XTABLES` |
| Enabled | `NF_TABLES_INET=y` |
| Disabled | Other ARM platforms, `SMP`, `PCI`, `ATA`, `MTD`, `DRM`, `USB_XHCI_HCD`, `USB_EHCI_HCD`, `USB_OHCI_HCD`, `NFS_V4`, `NFSD` |

After installing matching optional modules, run:

```sh
systemctl is-active onekvm.service
systemctl --failed
findmnt / /mnt/storage
ls /sys/class/udc
ls /sys/kernel/config/usb_gadget/*/functions
ls /dev/fb0 /dev/input/event* /dev/video* /dev/onekvm-crypto-offload
modprobe f2fs
modprobe nbd
grep -E 'ext4|f2fs|overlay|squashfs' /proc/filesystems
cat /proc/swaps
nft add table inet onekvm_r7_probe && nft delete table inet onekvm_r7_probe
```

Expect active Core, no new failed units, correct ext4 slot/userdata mounts,
a UDC and configured gadget functions, panel/touch/video/crypto nodes,
successful module loads and active zram swap. The nft command must exit zero
without output and leave existing rules untouched. Test the actual firewall
extension too. Verify HID/virtual media/ECM/NCM enumeration on the connected
host; exercise capture/encode, resolution switches, RGA, panel and touch.

## Watchdog and thermal

PicoKVM enables its existing RV1106 DesignWare watchdog DT node; driver and
sysfs support are built in. Add a PicoKVM-only distro manager drop-in:

```ini
[Manager]
RuntimeWatchdogSec=30s
```

Apply through the normal image/reboot path, then run:

```sh
cat /sys/class/watchdog/watchdog0/identity
cat /sys/class/watchdog/watchdog0/state /sys/class/watchdog/watchdog0/timeout
systemctl show -p RuntimeWatchdogUSec -p WatchdogDevice
journalctl -b --no-pager | grep -i watchdog
```

Expect a DesignWare watchdog, `active`, a positive hardware timeout (possibly
rounded), and manager interval `30s`. Run beyond twice the hardware timeout
without an unintended reset. Test expiry only through the coordinator's
separately authorized reset procedure, not by stopping feeds during acceptance.

**Thermal remains unimplemented.** `rockchip_thermal.c` has no RV1106 match,
conversion table or initialization sequence. The local reference DT gives
TSADC at `0xff3c8000`, IRQ 97, clocks `CLK_TSADC`/`PCLK_TSADC`/`CLK_TSADC_TSEN`,
resets `SRST_TSADC`/`SRST_P_TSADC`, and a 120000 mC CRU shutdown threshold.
This does not justify inventing its ADC conversion or shutdown programming.
Thermal/OF/Rockchip/cpufreq-cooling config remains enabled, but an unmatched
DT node would not protect the board. Obtain the RV1106 vendor Linux driver
or TRM, port its exact routines/binding, then add TSADC, CPU cooling cells
and thermal zone/trips. Do not substitute RV1108/RK3568 compatibles. After
that port, verify:

```sh
for zone in /sys/class/thermal/thermal_zone*; do cat "$zone/type" "$zone/temp"; done
for device in /sys/class/thermal/cooling_device*; do cat "$device/type" "$device/cur_state"; done
```

Expect an RV1106 CPU zone with plausible millidegree readings and CPU cooling
reacting to its passive trip. No such result is claimed by these changes.

## Lazy CMA

Retained lookup walks the same first 64 entries under the same spinlock,
chooses the smallest acceptable block within the same slack, prefers the
newest equal-size release, and keeps the first entry on timestamp ties.
One best pointer replaces three arrays: estimated arm32 array storage was
1280 bytes. No heap allocation or per-pool scratch storage is added. The
actual resulting compiler frame size is unmeasured.

Check that the arm32 module build no longer warns about the
`lazy_cma_take_retained` frame. Record
`cat /sys/devices/platform/onekvm-lazy-cma/stats` before and after repeated
video start/stop. Expect no new failures, OOMs or kernel warnings. If normal
retention is disabled, use a separately authorized bounded-retention profile
to exercise hits/reclaim and restore it afterward. Compatible repeats should
increase `hits` when retention is enabled.

## Dropbear: distro-side follow-up

The snapshot has `TTY=y`, `UNIX98_PTYS=y` and devpts mounted with
`gid=5,mode=620,ptmxmode=666`. The installed socket unit has neither
`PrivateDevices` nor capability restrictions. Configure finds `fork` and
musl `openpty`; musl uses `O_NOCTTY` for both ends. This does not support
re-enabling legacy PTYs or changing devpts as the fix.

Dropbear 2026.94 has an EOF race matching the recorded `TIOCSCTTY: I/O error`
and disappearing `/dev/pts/N`: `ptycommand()` sets both channel FDs to the
master with `bidir_fd=0`. Incoming SSH EOF makes `check_close()` close the
write FD; `close_chan_fd()` thus closes the shared master/read FD. If this
precedes child setup, Linux removes the slave pathname and the hung-up
slave's ioctl returns EIO. This is source analysis, not a device-confirmed
diagnosis. Compare on both affected machine types:

```sh
ssh -tt root@PicoKVM 'tty; exec 3<>/dev/tty; echo ctty-ok' </dev/null
sleep 10 | ssh -tt root@PicoKVM 'tty; exec 3<>/dev/tty; echo ctty-ok'
```

If only closed stdin fails, patch Dropbear through the distro's existing
owned recipe append, not this machine initramfs or kernel. In
`src/common-channel.c:check_close()`, change the EOF-only condition from:

```c
(channel->recv_eof && !write_pending(channel))
```

to:

```c
(channel->recv_eof && !write_pending(channel) &&
 (channel->bidir_fd || channel->readfd != channel->writefd))
```

Keep the separate child-exited/flush handling. Do not set `bidir_fd=1` for
PTYs: `shutdown()` is socket-only. Test interactive shells, both commands
above, Ctrl-D, non-PTY EOF, output drain, exit status and disconnect cleanup.
Both commands should print `/dev/pts/N` and `ctty-ok` after fixing the race.
If held-open stdin also fails, collect `strace -ff -yy` of socket-activated
Dropbear (`process,openat,close,dup,dup2,dup3,ioctl`) to identify the master
close/hangup before selecting a different fix. No distro files were edited.

## Offline validation and performance

`ONEKVM_PICOKVM_KERNEL=/path/to/linux PYTHONDONTWRITEBYTECODE=1 make test`
also tests extracted OTP/MAC helpers: all aligned/unaligned ranges in the
public window, ECC errors, timeout cleanup, MAC gating, explicit precedence,
deferral/read errors, blank/short ids and every first digest byte. Hardware
and SHA-256 are mocked; this cannot establish OTP hardware correctness.

The DT passes the pre-existing host dtc with five existing interrupt/alias/
graph warnings. A pre-existing standalone Kconfig `conf` with host GCC probes
and scratch outputs checked dependencies with the above distro overrides
simulated. This is not an ARM-toolchain/OE build or target config acceptance.

The lazy-cma default suite passes. Its opt-in kernel/distro contracts have
four failures and one error on both unmodified kernel HEAD and this tree:
stale CIF MMAP/dynamic-debug expectations, KMPP switch harness assumptions,
and distro recipe expectations. Those unrelated tests were not changed.

| Metric | Baseline | After | Comparable result |
| --- | --- | --- | --- |
| Resident text/rodata, slab, idle MemAvailable | Not measured here | Not measured | Unknown; compare matched boots, three runs each |
| Retained-lookup arm32 arrays | Estimated 1280 bytes | No arrays | Estimated storage removal; target frame size unmeasured |
| Boot time, video quality/throughput, allocation latency | Not measured | Not measured | No performance improvement claimed |
| MAC persistence, watchdog reset, thermal, PTY | Not exercised here | Not exercised here | Coordinator acceptance outstanding |
