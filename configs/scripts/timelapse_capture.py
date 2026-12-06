#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Android IP Camera 延时摄影采集器
- 默认每 60 秒抓拍一张后置摄像头 JPEG
- 连续失败 3 次后，通过 nsenter 重启 Android
- 使用标准库，无需 requests / curl

照片合成为视频（在照片目录之外执行）：
  ffmpeg -framerate 30 -pattern_type glob -i "/opt/battery-gatus/capt/*.jpg" \\
    -c:v libx264 -pix_fmt yuv420p -crf 18 /opt/battery-gatus/timelapse.mp4

说明：
- 示例按当前输出目录 /opt/battery-gatus/capt 编写；目录不同时替换输入路径。
- -framerate 30 表示每秒播放 30 张照片；1440 张约为 48 秒视频。
- -crf 18 控制画质，数值越小画质越高、文件越大；可按需改为 20 或 23。
- 输出视频放在照片目录之外。
"""

import base64
import datetime as dt
import logging
import os
from pathlib import Path
import ssl
import subprocess
import time
import urllib.error
import urllib.request

# -------------------- 运行策略说明 --------------------
# 1. 夜间模式：此前实测 night_mode=on 时快照返回 no frame；night_mode=off 后才恢复抓拍。
#    因此本采集任务运行前应将应用的 night_mode 设为 off；本脚本不擅自修改手机相机设置。
# 2. recording_mode：实测 off 模式下待机功耗明显更低，日志多数约 0.1～0.2 W；
#    always_on 会让摄像头持续运行，功耗更高。延时摄影优先使用 off，避免全天维持预览。
#  但用户也实测到 off 模式单次快照对焦明显差于 always_on；always_on 画面更清晰。
#    这是功耗与对焦质量之间的取舍，脚本不自动切换 recording_mode，也不保证 off 下对焦清晰。
#    正式拍摄前应先确认 off 模式的成片焦点可接受；若不能接受，需要先解决按需启动后的对焦问题。
# 3. 当前设备 nightMode.available=true，但 manual=false；不能通过本脚本设置手动曝光或 ISO。
# 4. 以 60 秒间隔连续拍摄 24 小时，理论上约 1440 张；按每张约 2.3 MB 估算约 3.3 GB。
#    30 FPS 播放时长约 48 秒（1440 ÷ 30），实际容量以照片大小为准。

# -------------------- 可调整配置 --------------------

CAMERA_URL = os.getenv(
    "CAMERA_URL",
    "https://192.168.8.37:4444/video/snapshot?camera=back",
)
CAMERA_USER = os.getenv("CAMERA_USER", "ip")
CAMERA_PASSWORD = os.getenv("CAMERA_PASSWORD", "")  # 建议通过 Supervisor environment 设置

INTERVAL_SECONDS = int(os.getenv("INTERVAL_SECONDS", "60"))
CONNECT_TIMEOUT = int(os.getenv("CONNECT_TIMEOUT", "5"))
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "20"))
FAIL_LIMIT = int(os.getenv("FAIL_LIMIT", "3"))

STARTUP_GRACE_SECONDS = int(os.getenv("STARTUP_GRACE_SECONDS", "30"))  # 启动后等待 30 秒，让 Android 摄像头服务就绪
REBOOT_COOLDOWN_SECONDS = int(os.getenv("REBOOT_COOLDOWN_SECONDS", "60"))  # 自动重启尝试冷却 60 秒，避免短时间重复触发

OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", "./timelapse")).resolve()
LOG_FILE = os.getenv("LOG_FILE", "")  # 留空则只输出到 stdout，由 Supervisor 接管日志


# -------------------- 初始化与检查 --------------------

if INTERVAL_SECONDS < 1:
    raise SystemExit("INTERVAL_SECONDS 必须大于 0")
if CONNECT_TIMEOUT < 1 or REQUEST_TIMEOUT < 1 or FAIL_LIMIT < 1:
    raise SystemExit("超时和失败次数配置必须大于 0")
if not CAMERA_PASSWORD:
    raise SystemExit("未设置 CAMERA_PASSWORD；请在 Supervisor environment 中配置，避免把密码写进代码。")

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

handlers = [logging.StreamHandler()]
if LOG_FILE:
    Path(LOG_FILE).parent.mkdir(parents=True, exist_ok=True)
    handlers.append(logging.FileHandler(LOG_FILE, encoding="utf-8"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=handlers,
)

# 该接口使用自签名 HTTPS 证书，对应 curl -k
SSL_CONTEXT = ssl._create_unverified_context()

credentials = base64.b64encode(
    f"{CAMERA_USER}:{CAMERA_PASSWORD}".encode("utf-8")
).decode("ascii")


def capture_once() -> Path:
    """请求一张快照，验证 JPEG 后原子改名为正式文件。"""
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    final_path = OUTPUT_DIR / f"{stamp}.jpg"
    temp_path = OUTPUT_DIR / f".{stamp}.jpg.part"

    request = urllib.request.Request(
        CAMERA_URL,
        headers={
            "Authorization": f"Basic {credentials}",
            "User-Agent": "timelapse-capture/1.0",
            "Connection": "close",
        },
        method="GET",
    )

    try:
        # urllib 的 timeout 是 socket 操作超时；设置为请求总超时上限。
        # 对该局域网快照接口，连接和响应均受此上限约束。
        with urllib.request.urlopen(
            request,
            timeout=REQUEST_TIMEOUT,
            context=SSL_CONTEXT,
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"HTTP 状态码异常：{response.status}")

            content_type = response.headers.get("Content-Type", "")
            data = response.read()

        # 只检查响应大小：相机接口返回的图像数据不在这里做格式判断。
        # 小于 1024 bytes 通常是错误文本、空响应或无有效图像数据。
        if len(data) < 1024:
            raise RuntimeError(
                f"响应过小：{len(data)} bytes，Content-Type={content_type!r}"
            )

        with open(temp_path, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())

        os.replace(temp_path, final_path)
        return final_path

    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def should_reboot() -> bool:
    """冷却期内不重复发起重启，防止故障时无限重启。"""
    guard_file = OUTPUT_DIR / ".last_reboot_attempt"
    now = time.time()

    try:
        last = float(guard_file.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        last = 0.0

    if now - last < REBOOT_COOLDOWN_SECONDS:
        remaining = int(REBOOT_COOLDOWN_SECONDS - (now - last))
        logging.error("处于重启冷却期，剩余约 %s 秒；本轮不执行重启", remaining)
        return False

    # 先写入时间，避免 reboot 命令返回或失败后立刻重复执行。
    guard_file.write_text(f"{now:.3f}\n", encoding="ascii")
    return True


def reboot_android() -> None:
    command = ["/usr/bin/nsenter", "-t", "1", "-m", "--", "/system/bin/reboot"]
    # 某些环境 nsenter 不在 /usr/bin，回退到 PATH 查找。
    if not Path(command[0]).exists():
        command[0] = "nsenter"

    logging.critical("连续失败达到 %s 次，执行 Android 重启：%s", FAIL_LIMIT, " ".join(command))
    try:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except Exception:
        logging.exception("启动重启命令失败")
        raise


def main() -> None:
    logging.info(
        "延时摄影采集启动：间隔=%ss，输出目录=%s，连续失败阈值=%s，开机宽限=%ss",
        INTERVAL_SECONDS,
        OUTPUT_DIR,
        FAIL_LIMIT,
        STARTUP_GRACE_SECONDS,
    )

    if STARTUP_GRACE_SECONDS:
        logging.info("等待 Android 摄像头服务恢复：%s 秒", STARTUP_GRACE_SECONDS)
        time.sleep(STARTUP_GRACE_SECONDS)

    failures = 0
    next_capture = time.monotonic()  # 宽限期结束后立即拍第一张

    while True:
        delay = next_capture - time.monotonic()
        if delay > 0:
            time.sleep(delay)

        try:
            path = capture_once()
            size_mb = path.stat().st_size / (1024 * 1024)
            failures = 0
            logging.info("抓拍成功：%s（%.2f MB）", path.name, size_mb)

        except Exception as exc:
            failures += 1
            logging.error("抓拍失败：%s；连续失败 %s/%s", exc, failures, FAIL_LIMIT)

            if failures >= FAIL_LIMIT:
                if should_reboot():
                    reboot_android()
                    # 命令发出后退出，交由 Supervisor 管理进程生命周期。
                    raise SystemExit(1)
                failures = 0

        # 以固定节拍采样；如果请求耗时超过间隔，则下一次立即执行，
        # 不为了追赶而连续补拍。
        
        # next_capture += INTERVAL_SECONDS
        # now = time.monotonic()
        # if next_capture < now:
        #     next_capture = now + INTERVAL_SECONDS

        current_time = dt.datetime.now().time()
        
        if (dt.time(6, 0) <= current_time < dt.time(8, 0) or
                dt.time(15, 0) <= current_time < dt.time(19, 0)):
            interval = 10
        else:
            interval = INTERVAL_SECONDS
        
        next_capture += interval
        now = time.monotonic()
        if next_capture < now:
            next_capture = now + interval



if __name__ == "__main__":
    main()
