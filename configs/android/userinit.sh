#!/system/bin/sh
LOG=/data/local/server.log
echo "=== Boot start: $(date) ===" > $LOG
echo "mi4c_server" > /sys/power/wake_lock
echo 0 > /sys/class/leds/lcd-backlight/brightness
echo 0 > /sys/class/leds/button-backlight/brightness
echo 0 > /sys/class/leds/button-backlight1/brightness

setprop service.adb.tcp.port 5555
stop adbd && start adbd

UBUNTU=/data/local/ubuntu
mount -t proc proc $UBUNTU/proc 2>/dev/null
mount -t sysfs sysfs $UBUNTU/sys 2>/dev/null
mount -o bind /dev $UBUNTU/dev 2>/dev/null
mount -o bind /dev/pts $UBUNTU/dev/pts 2>/dev/null
mkdir -p $UBUNTU/dev/shm
mount -t tmpfs -o size=256M tmpfs $UBUNTU/dev/shm 2>/dev/null
mkdir -p $UBUNTU/dev/net
ln -sf ../tun $UBUNTU/dev/net/tun
mkdir -p $UBUNTU/run/sshd
chown 0:0 $UBUNTU/run/sshd
chmod 755 $UBUNTU/run/sshd
chroot $UBUNTU /usr/bin/env -i HOME=/root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /usr/sbin/sshd >> $LOG 2>&1
if [ -x "$UBUNTU/root/autostart.sh" ]; then
    chroot $UBUNTU /usr/bin/env -i HOME=/root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /bin/bash /root/autostart.sh >> $LOG 2>&1
fi
(
    while [ "$(getprop sys.boot_completed)" != "1" ]; do sleep 2; done
    sleep 10
    echo 0 > /sys/class/leds/lcd-backlight/brightness
    echo 0 > /sys/class/leds/button-backlight/brightness
    echo 0 > /sys/class/leds/button-backlight1/brightness
    dumpsys deviceidle disable >> $LOG 2>&1
    # 防复发：开发者选项"充电时保持唤醒"若变回 7 会在充电时强制屏幕常亮，每次开机强制归零
    settings put global stay_on_while_plugged_in 0 >> $LOG 2>&1
    chroot $UBUNTU /sbin/iw dev wlan0 set power_save off >> $LOG 2>&1
) &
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
