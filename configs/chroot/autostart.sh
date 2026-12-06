

# （仅如果你之前确实执行了 ip route add 才通，才取消下一行的注释；重启后路由会丢，需要开机补一次）
# ip route show | grep -q "^default" || ip route add default via 192.168.8.1 dev wlan0 metric 1000

# 1. 启动定时任务 cron（不依赖 systemd，会自动在后台运行）
pgrep -x cron >/dev/null || service cron start

# 2. 启动 Supervisor 守护总控（默认后台运行，会自动拉起托管的所有业务服务）
pgrep -f "/usr/bin/supervisord" >/dev/null || supervisord -c /etc/supervisor/supervisord.conf


#/opt/warp-sb/entrypoint.sh &





