# onekvm-picokvm-machine

[English](README.md) | 简体中文

Luckfox PicoKVM（Rockchip RV1106，ARMv7）的机型文件，由 `onekvm-distro`
（`meta-onekvm-picokvm`，配方 `onekvm-machine-picokvm`）构建。

## 软件包

| 软件包 | 文件 | 内容 |
| --- | --- | --- |
| `onekvm-picokvm-init` | `init` | initramfs `/init`：接着 U-Boot 的启动画面推进进度条，挂载 U-Boot 所选槽位的根分区并启动 systemd |
| `onekvm-boot-splash` | `boot-splash/` | 屏幕上的启动画面、进度条及其动画，供 initramfs、根系统和屏幕服务使用 |
| `onekvm-boot-progress` | `boot-splash/systemd/` | 根系统启动过程中推进进度条的单元 |
| `onekvm-machine-picokvm` | `machine`、`machine.json`、`picokvm-prepare-storage` | 机型标识；userdata 没有文件系统时，initramfs 用 `picokvm-prepare-storage` 将其格式化 |

## 启动

| 阶段 | 屏幕 |
| --- | --- |
| OneKVM U-Boot（`u-boot-rv1106`） | 画出带空进度条的启动画面，读完槽位启动镜像填到 2%，启动 Linux 前填到 4%；给屏幕节点加 `onekvm,boot-logo`，并把 `rauc.slot` 设为所加载的槽位 |
| Linux `fb_st7789v` | 保留 U-Boot 的画面：不复位屏幕，不发送空白首帧 |
| initramfs `init` | 以 `initramfs` 进度画出启动画面并启动 `onekvm-boot-splash animate`；以 SquashFS 只读挂载 `system_a`（`mmcblk1p9`）或 `system_b`（`mmcblk1p10`），上面叠加 upper 在 userdata（`mmcblk1p11`）上的 overlay，标记 `storage` 后 `switch_root` |
| `onekvm-boot-progress-*.service` | 依次标记 `early`、`sysinit`、`basic` |
| 屏幕服务 | 标记 `screen`，运行 `onekvm-boot-splash finish` 后画出第一帧 |

内核设备树默认传入 `rauc.slot=A`，因此使用其他引导程序时启动 A 槽。没有 `rauc.slot=` 时，
initramfs 看原厂 U-Boot 的 `android_slotsufix=`，再没有就启动 A 槽。
根分区挂载失败时在串口打印原因，10 秒后重启。

## 存储

| 路径 | 位置 |
| --- | --- |
| `/` | overlay：槽位只读 SquashFS 在下，上层是 userdata 的 `upper/`、`work/`，A/B 槽共用 |
| `/data` | userdata 的 upper 内 |
| `/mnt/storage` | userdata 的 `storage/` |
| `/media/userdata`、`/mnt/.rofs` | 整个 userdata 分区和槽位根 |

SD 镜像只覆盖 boot_a、boot_b 和 system_a，刷写后 userdata 保留，设置、`/data`
和已装扩展都不丢。首次启动时，旧版 OneKVM 镜像或原厂系统留在 userdata 顶层的文件
移入 `storage/`，仍可在 `/mnt/storage` 看到。userdata 没有文件系统时格式化为 ext4；
是无法识别的文件系统时保持不动，此时改动只保留到下次重启。

## 启动画面

`onekvm-boot-splash` 按屏幕本身的方向画在 240×240 RGB565 的 `fb_st7789v` 帧缓冲上，
版式（172 行）、颜色和进度条与 NanoKVM Go（`onekvm-nanokvm-go-machine`）一致。
`boot_stages[]` 中各检查点的百分比和时长按 PicoKVM 从 SD 卡启动的实测设定；
两个检查点之间动画向下一个检查点推进，某一步比平时慢时逐渐放缓。

`boot-splash/generate-assets.py`（Pillow、DejaVu Sans）由 `logo.png` 重新生成已提交的
`assets.h`；加 `--uboot-header PATH` 时还会生成 U-Boot 用的完整启动画面，即
`u-boot-rv1106/board/rockchip/evb_rv1106/picokvm_logo.h`。OE 构建和设备都不需要 Pillow 或字体。

开发机上可用 `--output FILE.ppm` 渲染启动画面。

## 测试

```
make test
```

检查帧缓冲格式、版式、进度条更新和动画、initramfs 的槽位选择以及各检查点的顺序。
