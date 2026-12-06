#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import calendar
import datetime as dt
import fcntl
import logging
import os
import signal
import struct
import subprocess
import sys
import time

# -------------------- 环境变量配置 --------------------
SHUTDOWN_TIME = os.getenv("SHUTDOWN_TIME", "19:30")      # 晚上关机时间 (HH:MM)
WAKEUP_TIME = os.getenv("WAKEUP_TIME", "05:45")          # 次日开机时间 (HH:MM，建议比6点早15分钟)
TRIGGER_WINDOW_MINUTES = int(os.getenv("TRIGGER_WINDOW_MINUTES", "10"))
MIN_UPTIME_SECONDS = int(os.getenv("MIN_UPTIME_SECONDS", "120"))
STOP_PROGRAMS = [p.strip() for p in os.getenv("STOP_PROGRAMS", "").split(",") if p.strip()]

RTC_RD_TIME   = 0x80247009
RTC_ALM_SET   = 0x40247007
RTC_ALM_READ  = 0x80247008
RTC_AIE_ON    = 0x00007001
RTC_WKALM_SET = 0x4028700f
RTC_WKALM_RD  = 0x80287010

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stdout,
)

stop_requested = False


def handle_signal(signum, _frame):
    global stop_requested
    logging.info("收到停止信号 (%s)，退出定时开关机守护。", signum)
    stop_requested = True


signal.signal(signal.SIGTERM, handle_signal)
signal.signal(signal.SIGINT, handle_signal)


def get_system_uptime_sec() -> float:
    with open("/proc/uptime", "r", encoding="ascii") as f:
        return float(f.read().split()[0])


def set_rtc_alarm_after(delta_seconds: int) -> bool:
    if delta_seconds < 60:
        logging.error("距离开机时间不足 60 秒 (%s s)，放弃设定", delta_seconds)
        return False

    with open("/sys/module/qpnp_rtc/parameters/poweron_alarm", "w", encoding="ascii") as f:
        f.write("Y\n")

    fd = os.open("/dev/rtc0", os.O_RDWR)
    try:
        buf = fcntl.ioctl(fd, RTC_RD_TIME, b"\x00" * 36)
        sec, m, h, d, mon, y, _wday, _yday, _isdst = struct.unpack("9i", buf)
        now_rtc_epoch = calendar.timegm((1900 + y, mon + 1, d, h, m, sec, 0, 0, 0))
        tgt = time.gmtime(now_rtc_epoch + delta_seconds)
        alm_tuple = (
            tgt.tm_sec, tgt.tm_min, tgt.tm_hour,
            tgt.tm_mday, tgt.tm_mon - 1, tgt.tm_year - 1900,
            0, 0, -1,
        )
        try:
            fcntl.ioctl(fd, RTC_WKALM_SET, struct.pack("BB2x9i", 1, 0, *alm_tuple))
            rb = fcntl.ioctl(fd, RTC_WKALM_RD, b"\x00" * 40)
            en, _pend, *rt = struct.unpack("BB2x9i", rb)
            if en != 1:
                logging.error("RTC_WKALM_RD 校验失败: enabled=%s", en)
                return False
        except OSError:
            fcntl.ioctl(fd, RTC_ALM_SET, struct.pack("9i", *alm_tuple))
            fcntl.ioctl(fd, RTC_AIE_ON, 0)
            rt = struct.unpack("9i", fcntl.ioctl(fd, RTC_ALM_READ, b"\x00" * 36))

        logging.info(
            "硬件开机闹钟设定成功：%d 秒后唤醒 (RTC UTC %04d-%02d-%02d %02d:%02d:%02d)",
            delta_seconds, 1900 + rt[5], rt[4] + 1, rt[3], rt[2], rt[1], rt[0],
        )
        return True
    except Exception as exc:
        logging.exception("写入硬件 RTC 闹钟失败: %s", exc)
        return False
    finally:
        os.close(fd)


def shutdown_gracefully(wake_dt: dt.datetime, now: dt.datetime) -> None:
    delta = int((wake_dt - now).total_seconds())
    if not set_rtc_alarm_after(delta):
        logging.error("因开机闹钟写入失败，已取消本次关机！")
        return

    # 先优雅停掉抓拍和图片转存（触发内存盘图片冲刷上传/兜底）
    for prog in STOP_PROGRAMS:
        logging.info("正在优雅停止 Supervisor 服务: %s ...", prog)
        subprocess.run(["supervisorctl", "stop", prog], check=False)

    os.sync()
    time.sleep(2)
    logging.warning("所有数据已安全收尾，即将执行 Android 关机 (计划明早 %s 开机)...", wake_dt.strftime("%Y-%m-%d %H:%M"))
    subprocess.run(["/usr/bin/nsenter", "-t", "1", "-m", "--", "/system/bin/reboot", "-p"], check=False)


def main() -> None:
    sh_h, sh_m = map(int, SHUTDOWN_TIME.split(":"))
    wk_h, wk_m = map(int, WAKEUP_TIME.split(":"))
    logging.info(
        "定时开关机守护启动：关机=%s，次日开机=%s，关机前停止服务=%s",
        SHUTDOWN_TIME, WAKEUP_TIME, STOP_PROGRAMS,
    )

    while not stop_requested:
        now = dt.datetime.now()
        shutdown_start = now.replace(hour=sh_h, minute=sh_m, second=0, microsecond=0)
        shutdown_end = shutdown_start + dt.timedelta(minutes=TRIGGER_WINDOW_MINUTES)

        if shutdown_start <= now < shutdown_end:
            uptime = get_system_uptime_sec()
            if uptime >= MIN_UPTIME_SECONDS:
                wake_dt = now.replace(hour=wk_h, minute=wk_m, second=0, microsecond=0)
                if wake_dt <= now:
                    wake_dt += dt.timedelta(days=1)
                shutdown_gracefully(wake_dt, now)
                # 关机指令发出后等待系统掉电，防止重复触发
                for _ in range(120):
                    if stop_requested:
                        break
                    time.sleep(1)
            else:
                logging.info("处于关机窗口但开机不足 %ds (当前 %.0fs)，跳过以防误关机", MIN_UPTIME_SECONDS, uptime)

        for _ in range(30):
            if stop_requested:
                break
            time.sleep(1)


if __name__ == "__main__":
    main()
