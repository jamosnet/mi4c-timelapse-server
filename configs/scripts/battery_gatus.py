#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Android 电池功耗与温度监控
定时采样电池数据，并推送至 Gatus External Endpoint。

功耗曲线：1000ms = 1W
温度曲线：1000ms = 1°C
"""

import os
import time
import logging
import urllib.request
import urllib.parse


# ============================================================
# 配置区域
# ============================================================

# Gatus 地址
GATUS_URL = "http://127.0.0.1:8082"

# 电池 sysfs 路径
BATTERY_PATH = "/sys/class/power_supply/battery/"

# Gatus Token
POWER_TOKEN = "CHANGE_ME_POWER_TOKEN"
TEMP_TOKEN = "CHANGE_ME_TEMP_TOKEN"
PERCENT_TOKEN = "CHANGE_ME_PERCENT_TOKEN"

# Gatus External Endpoint Key
POWER_KEY = "android_battery-power"
TEMP_KEY = "android_battery-temperature"
PERCENT_KEY = "android_battery-percent"

# 采样间隔
INTERVAL = 10

# HTTP 超时时间
HTTP_TIMEOUT = 8


# ============================================================
# 日志
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

log = logging.getLogger("battery-gatus")


# ============================================================
# 电池数据读取
# ============================================================

def read_battery():

    def read(name):
        path = os.path.join(BATTERY_PATH, name)

        with open(path, "r") as f:
            return f.read().strip()

    voltage = int(read("voltage_now")) / 1_000_000
    current = int(read("current_now")) / 1_000
    temperature = int(read("temp")) / 10
    capacity = int(read("capacity"))
    #capacity = read("capacity")
    status = read("status")

    # 电池功率，取绝对值，表示充放电功率大小
    power = voltage * abs(current) / 1000

    return {
        "voltage": voltage,
        "current": current,
        "power": power,
        "temperature": temperature,
        "capacity": capacity,
        "status": status,
    }


# ============================================================
# Gatus Push
# ============================================================

def push(key, token, value, success=True, error=None):

    params = {
        "success": str(success).lower()
    }

    if success:
        # 将数值映射为 Go Duration
        params["duration"] = f"{value:.3f}s"
    else:
        params["error"] = str(error or "采样失败")

    query = urllib.parse.urlencode(params)

    url = (
        f"{GATUS_URL}/api/v1/endpoints/"
        f"{key}/external?{query}"
    )

    request = urllib.request.Request(
        url,
        data=b"",
        headers={
            "Authorization": f"Bearer {token}"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=HTTP_TIMEOUT
        ) as response:

            return response.status == 200

    except Exception as e:

        log.error("Push 失败 [%s]: %s", key, e)

        return False


# ============================================================
# 采样任务
# ============================================================

def sample():

    try:

        data = read_battery()

        # 推送功耗
        power_ok = push(
            POWER_KEY,
            POWER_TOKEN,
            data["power"]
        )

        # 推送温度
        temp_ok = push(
            TEMP_KEY,
            TEMP_TOKEN,
            data["temperature"]
        )

        # 推送温度
        percent_ok = push(
            PERCENT_KEY,
            PERCENT_TOKEN,
            data["capacity"]
        )


        log.info(
            "状态:%s 电量:%s%% "
            "电压:%.3fV 电流:%.1fmA "
            "功耗:%.3fW 温度:%.1f°C "
            "Push:[功耗:%s 温度:%s 电量:%s]",
            data["status"],
            data["capacity"],
            data["voltage"],
            data["current"],
            data["power"],
            data["temperature"],
            "OK" if power_ok else "FAIL",
            "OK" if temp_ok else "FAIL",
            "OK" if percent_ok else "FAIL"
        )

    except Exception as e:

        log.exception("电池采样失败")

        # 采样失败时，两个监控都标记失败
        push(
            POWER_KEY,
            POWER_TOKEN,
            0,
            success=False,
            error=str(e)
        )

        push(
            TEMP_KEY,
            TEMP_TOKEN,
            0,
            success=False,
            error=str(e)
        )

        push(
            PERCENT_KEY,
            PERCENT_TOKEN,
            0,
            success=False,
            error=str(e)
        )


# ============================================================
# 主循环
# ============================================================

def main():

    log.info("Android 电池监控启动")
    log.info("Gatus: %s", GATUS_URL)
    log.info("采样间隔: %s 秒", INTERVAL)

    while True:

        start = time.monotonic()

        sample()

        elapsed = time.monotonic() - start

        time.sleep(max(0, INTERVAL - elapsed))


if __name__ == "__main__":
    main()