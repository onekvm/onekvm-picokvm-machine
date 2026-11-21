# onekvm-picokvm-machine

English | [简体中文](README.zh-CN.md)

Machine files for the Luckfox PicoKVM (Rockchip RV1106, ARMv7), built by
`onekvm-distro` (`meta-onekvm-picokvm`, recipe `onekvm-machine-picokvm`).

## Packages

| Package | Files | Content |
| --- | --- | --- |
| `onekvm-picokvm-init` | `init` | Initramfs `/init`: continues the U-Boot boot screen and keeps its bar moving, mounts the root of the slot U-Boot loaded and starts systemd |
| `onekvm-boot-splash` | `boot-splash/` | Boot screen, boot bar and its animator on the panel, for the initramfs, the root system and the screen service |
| `onekvm-boot-progress` | `boot-splash/systemd/` | Units that advance the boot bar while the root system starts |
| `onekvm-machine-picokvm` | `machine`, `machine.json`, `picokvm-prepare-storage` | Machine identity; the initramfs runs `picokvm-prepare-storage` to format userdata that has no file system |

## Boot

| Step | Panel |
| --- | --- |
| OneKVM U-Boot (`u-boot-rv1106`) | Draws the boot screen with an empty bar, fills 2% once the slot's boot image is read and 4% before Linux starts. Marks the panel node `onekvm,boot-logo` and sets `rauc.slot` to the slot it loaded |
| Linux `fb_st7789v` | Keeps the U-Boot screen: no panel reset, no empty first frame |
| Initramfs `init` | Draws the boot screen at `initramfs` and starts `onekvm-boot-splash animate`; mounts `system_a` (`mmcblk1p9`) or `system_b` (`mmcblk1p10`) read-only as SquashFS below an overlay whose upper is on userdata (`mmcblk1p11`), marks `storage` and runs `switch_root` |
| `onekvm-boot-progress-*.service` | Mark `early`, `sysinit` and `basic` |
| Screen service | Marks `screen`, runs `onekvm-boot-splash finish` and draws its first frame |

The kernel device tree passes `rauc.slot=A`; with another bootloader the
system therefore starts slot A. Without `rauc.slot=` the initramfs uses the
vendor U-Boot's `android_slotsufix=`, then slot A. When the root cannot
be mounted it prints the reason on the serial console and restarts after 10 s.

## Storage

| Path | Location |
| --- | --- |
| `/` | Overlay: the slot's read-only SquashFS below `upper/` and `work/` on userdata, shared by slots A and B |
| `/data` | Inside the userdata upper |
| `/mnt/storage` | `storage/` on userdata |
| `/media/userdata`, `/mnt/.rofs` | The whole userdata partition and the slot root |

The SD image covers only boot_a, boot_b and system_a, so writing it keeps
userdata and with it settings, `/data` and installed extensions. On the first
boot, files left at the top of userdata by earlier OneKVM images or the vendor
system move into `storage/` and stay visible in `/mnt/storage`. A userdata
partition without a file system is formatted as ext4; one with an unknown
file system is left alone, and changes then last only until the next restart.

## Boot screen

`onekvm-boot-splash` draws on the 240×240 RGB565 `fb_st7789v` framebuffer in
the panel's own orientation, with the same 172-row layout, colors and bar as
the NanoKVM Go (`onekvm-nanokvm-go-machine`). The checkpoint percentages and
durations in `boot_stages[]` follow a PicoKVM boot from SD; between two
checkpoints the animator moves the bar toward the next one and slows down
when a step takes longer than usual.

`boot-splash/generate-assets.py` (Pillow, DejaVu Sans) regenerates the
checked-in `assets.h` from `logo.png`. With `--uboot-header PATH` it also
writes the full boot screen for U-Boot as
`u-boot-rv1106/board/rockchip/evb_rv1106/picokvm_logo.h`. OE and the device
need neither Pillow nor fonts.

`--output FILE.ppm` renders the boot screen on the development host.

## Tests

See [platform integration and validation](PLATFORM-VALIDATION.md) for kernel
overrides, watchdog policy, thermal protection, SSH PTY sessions and device
checks.

```
make test
```

Checks the framebuffer format, layout, bar updates and animator, the
initramfs slot choice and the order of the boot checkpoints.
Set `ONEKVM_PICOKVM_KERNEL` to a kernel checkout to also run offline OTP and
stable-MAC helper tests with mocked hardware and hashing.
