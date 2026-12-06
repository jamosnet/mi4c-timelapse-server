# 01 · 系统底座：魔趣 Android 9 + Ubuntu 22.04 chroot

> 目标：让一台 2015 年的旧手机，以"Android 做硬件驱动层、Linux 做业务层"的方式，变成一台不需要碰屏幕的 24 小时服务器。

## 为什么不刷原生 Linux

小米 4c（代号 `libra`，骁龙 808）没有任何主流手机 Linux 发行版适配（postmarketOS / Ubuntu Touch 设备库里都没有），且该机型的内核源码残缺。即便强行移植主线，**摄像头 ISP、基带也几乎全废**——而摄像头恰恰是延时摄影项目的核心。

所以唯一靠谱的路线是：

```text
Rooted Android（驱动层：摄像头、Wi-Fi、电池、RTC）
   └── chroot Ubuntu 22.04（业务层：全部代码都在纯 Linux 里写）
```

## 为什么是 Ubuntu 22.04 而不是 Debian

小米 4c 的内核是 **3.10 老内核**。新版本 Debian 的 glibc 依赖较新的系统调用（典型的是 `getrandom`），在 3.10 内核上会翻车；换 **Ubuntu 22.04（glibc 2.35）** 后一切丝滑。这是踩过坑换来的结论，别选最新的发行版。

## 前置条件

- 魔趣（MoKee）Android 9，已 root，SELinux Permissive
- 开发者选项：USB/网络调试开启（adb connect 192.168.8.x:5555）、本地终端开启
- 电脑端有 platform-tools

> 注意：魔趣的 adb shell 本身就是 root（提示符 `libra:/ #`），不需要 `su`。

## 第一步：解压 Ubuntu base 到 /data/local/ubuntu

```bash
# [Android Shell]#  adb shell 之后
mkdir -p /data/local/ubuntu
cd /data/local
# 手机上直接 curl 下载（或电脑下载后 adb push）
curl -LO https://cdimage.ubuntu.com/ubuntu-base/releases/22.04/release/ubuntu-base-22.04.5-base-arm64.tar.gz
tar -xzf ubuntu-base-22.04.5-base-arm64.tar.gz -C /data/local/ubuntu
```

## 第二步：chroot 进去做基础配置

```bash
# [Android Shell]#
mount -t proc proc /data/local/ubuntu/proc
mount -t sysfs sysfs /data/local/ubuntu/sys
mount -o bind /dev /data/local/ubuntu/dev
mount -o bind /dev/pts /data/local/ubuntu/dev/pts
chroot /data/local/ubuntu /bin/bash

# [Ubuntu Shell]#  以下都在 chroot 内
apt-get update && apt-get install -y openssh-server supervisor cron python3 python3-requests

mkdir -p /run/sshd
sed -i 's/^#*PermitRootLogin.*/PermitRootLogin yes/' /etc/ssh/sshd_config
sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config
passwd root    # 设置你的 root 密码
```

## 第三步：开机自启脚本（关键）

魔趣有 init.d 机制：`/system/etc/init/mokee-system.rc` 会 `start sysinit` 执行 init.d 脚本。把下面这份写到 **`/data/local/userinit.sh`**（Android 侧），重启即全自动：

```bash
# [Android Shell]#
cat << 'EOF' > /data/local/userinit.sh
#!/system/bin/sh
LOG=/data/local/server.log
echo "=== Boot start: $(date) ===" > $LOG

# 永久 wake_lock：让 CPU 不深度睡眠（Wi-Fi/后台不会因息屏而断）
echo "mi4c_server" > /sys/power/wake_lock

# 彻底熄灭屏幕和按键背光（系统仍然保持唤醒，不触发 Doze）
echo 0 > /sys/class/leds/lcd-backlight/brightness
echo 0 > /sys/class/leds/button-backlight/brightness
echo 0 > /sys/class/leds/button-backlight1/brightness

# 确保网络 adb（5555）开机可用
setprop service.adb.tcp.port 5555
stop adbd && start adbd

# 挂载并拉起 Ubuntu chroot + sshd
UBUNTU=/data/local/ubuntu
mount -t proc proc $UBUNTU/proc 2>/dev/null
mount -t sysfs sysfs $UBUNTU/sys 2>/dev/null
mount -o bind /dev $UBUNTU/dev 2>/dev/null
mount -o bind /dev/pts $UBUNTU/dev/pts 2>/dev/null
mkdir -p $UBUNTU/dev/shm
mount -t tmpfs -o size=256M tmpfs $UBUNTU/dev/shm 2>/dev/null
mkdir -p $UBUNTU/run/sshd && chown 0:0 $UBUNTU/run/sshd && chmod 755 $UBUNTU/run/sshd
chroot $UBUNTU /usr/bin/env -i HOME=/root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /usr/sbin/sshd >> $LOG 2>&1
if [ -x "$UBUNTU/root/autostart.sh" ]; then
    chroot $UBUNTU /usr/bin/env -i HOME=/root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /bin/bash /root/autostart.sh >> $LOG 2>&1
fi

# 等系统完全启动后，再次熄屏 + 关 Doze + 关 Wi-Fi 省电
(
    while [ "$(getprop sys.boot_completed)" != "1" ]; do sleep 2; done
    sleep 10
    echo 0 > /sys/class/leds/lcd-backlight/brightness
    echo 0 > /sys/class/leds/button-backlight/brightness
    echo 0 > /sys/class/leds/button-backlight1/brightness
    dumpsys deviceidle disable >> $LOG 2>&1
    chroot $UBUNTU /sbin/iw dev wlan0 set power_save off >> $LOG 2>&1
) &

# 充电控制循环（详见 docs/02；当前策略：始终允许充电，防止充电宝休眠）
BAT_CAP=/sys/class/power_supply/battery/capacity
CHG_EN=/sys/class/power_supply/battery/charging_enabled
while true; do
    CAP=$(cat $BAT_CAP 2>/dev/null)
    if [ -n "$CAP" ]; then
        [ "$CAP" -ge 60 ] && echo 1 > $CHG_EN
        [ "$CAP" -le 51 ] && echo 1 > $CHG_EN
    fi
    sleep 30
done
EOF
chmod 755 /data/local/userinit.sh
reboot
```

chroot 内的自启脚本 `/root/autostart.sh`（cron + supervisord）：

```bash
# [Ubuntu Shell]#
cat << 'EOF' > /root/autostart.sh
# 开机补默认路由（可选，视你的网络环境）
# ip route show | grep -q "^default" || ip route add default via 192.168.8.1 dev wlan0 metric 1000
pgrep -x cron >/dev/null || service cron start
pgrep -f "/usr/bin/supervisord" >/dev/null || supervisord -c /etc/supervisor/supervisord.conf
EOF
chmod 755 /root/autostart.sh
```

## 第四步：从 chroot 操控 Android

chroot 里干 Android 层的事，用 `nsenter` 进 PID 1 的 mount namespace：

```bash
# [Ubuntu Shell]#
nsenter -t 1 -m -- /system/bin/reboot          # 重启 Android（会连带重启 chroot）
nsenter -t 1 -m -- /system/bin/reboot -p       # 关机（配合 RTC 闹钟，见文档 05）
```

## 熄屏相关的坑

1. **充电时屏幕常亮**：默认 `settings get global stay_on_while_plugged_in` 返回 `7`（AC/USB/无线全休眠禁用）。要熄屏就关掉：
   ```bash
   # [Android Shell]#
   settings put global stay_on_while_plugged_in 0
   ```
2. **正常息屏**：不开充电不休眠时，系统十几秒自动息屏即可，配合脚本里的 `lcd-backlight` 写 0 双保险。
3. **国产 ROM 的省电策略**：魔趣相对干净；`dumpsys deviceidle disable` 已写进开机脚本兜底。

## 内存瘦身（3GB RAM 也要抠着用）

冻结无用 App（比卸载安全，随时可 `pm enable` 恢复）：

```bash
# [Android Shell]#
pm disable-user --user 0 com.baidu.netdisk
# 效果：图标从桌面消失、完全冻结不占内存；不是卸载
pm list packages -d   # 查看已冻结列表
```

配合 `top` / `dumpsys meminfo` 观察谁吃内存。实测效果：冻结微信、百度网盘等常驻 App 后，内存占用从 2.23G/2.72G 降到 1.16G/2.72G，后台只剩系统进程和自己的服务：

![瘦身前：微信/网盘吃满内存](../assets/htop-before.png)

![瘦身后：只剩系统与服务](../assets/htop-after.png)

## 验收清单

- [x] 重启后 `ssh root@192.168.8.37` 直接可连（无需手动开网络调试）
- [x] 屏幕 黑屏且系统保持唤醒（`cat /sys/class/leds/lcd-backlight/brightness` 为 0）
- [x] `supervisorctl status` 全部任务 RUNNING
- [x] `df -h /dev/shm` 显示 256M tmpfs

## 本文档对应的配置文件

- `configs/android/userinit.sh`
- `configs/chroot/autostart.sh`
