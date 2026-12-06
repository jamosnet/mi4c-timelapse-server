#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import datetime as dt
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import sys
import time
from urllib.parse import urlsplit
from PIL import Image
import requests

# -------------------- 环境变量配置 --------------------
WEBDAV_URL = os.getenv("WEBDAV_URL", "").rstrip("/")
WEBDAV_USER = os.getenv("WEBDAV_USER", "")
WEBDAV_PASSWORD = os.getenv("WEBDAV_PASSWORD", "")
WEBDAV_VERIFY_SSL = os.getenv("WEBDAV_VERIFY_SSL", "false").lower() == "true"

RAW_DIR = Path(os.getenv("RAW_DIR", "/dev/shm/capt_raw"))
BATCH_DIR = Path(os.getenv("BATCH_DIR", "/dev/shm/capt_batch"))
FALLBACK_DIR = Path(os.getenv("FALLBACK_DIR", "/opt/battery-gatus/capt_fallback"))

TARGET_MAX_EDGE = int(os.getenv("TARGET_MAX_EDGE", "1920"))
JPEG_QUALITY = int(os.getenv("JPEG_QUALITY", "88"))

BATCH_TRIGGER_MB = float(os.getenv("BATCH_TRIGGER_MB", "80"))
SHM_MIN_FREE_MB = float(os.getenv("SHM_MIN_FREE_MB", "60"))
SCAN_INTERVAL = float(os.getenv("SCAN_INTERVAL", "2"))
UPLOAD_RETRY_COOLDOWN = int(os.getenv("UPLOAD_RETRY_COOLDOWN", "60"))

if not WEBDAV_URL or not WEBDAV_USER or not WEBDAV_PASSWORD:
    raise SystemExit("缺少 WEBDAV_URL / WEBDAV_USER / WEBDAV_PASSWORD 环境变量")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stdout,
)

if not WEBDAV_VERIFY_SSL:
    try:
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    except Exception:
        pass

RAW_DIR.mkdir(parents=True, exist_ok=True)
BATCH_DIR.mkdir(parents=True, exist_ok=True)
FALLBACK_DIR.mkdir(parents=True, exist_ok=True)

stop_requested = False


def handle_signal(signum, _frame):
    global stop_requested
    logging.info("收到退出信号 (%s)，准备执行优雅收尾...", signum)
    stop_requested = True


signal.signal(signal.SIGTERM, handle_signal)
signal.signal(signal.SIGINT, handle_signal)


def get_free_mb(path: Path) -> float:
    st = os.statvfs(path)
    return (st.f_bavail * st.f_frsize) / (1024 * 1024)


def get_dir_size_mb(path: Path) -> float:
    total = 0
    for p in path.iterdir():
        if p.is_file() and not p.name.startswith("."):
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total / (1024 * 1024)


def list_jpgs(path: Path) -> list:
    return sorted(
        p for p in path.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in (".jpg", ".jpeg")
    )


def date_folder_for(file_path: Path) -> str:
    m = re.match(r"^(\d{4})(\d{2})(\d{2})_", file_path.name)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return dt.datetime.fromtimestamp(file_path.stat().st_mtime).strftime("%Y-%m-%d")


def process_raw_files() -> None:
    """将 RAW_DIR 里的原图等比缩放到长边<=1920（严禁旋转）存入 BATCH_DIR，并立即删原图。"""
    resample = getattr(Image, "Resampling", Image).LANCZOS
    for src in list_jpgs(RAW_DIR):
        dst = BATCH_DIR / f"{src.stem}.jpg"
        tmp = BATCH_DIR / f".{src.stem}.jpg.part"
        try:
            with Image.open(src) as img:
                if img.mode != "RGB":
                    img = img.convert("RGB")
                w, h = img.size
                if max(w, h) > TARGET_MAX_EDGE:
                    scale = TARGET_MAX_EDGE / float(max(w, h))
                    img = img.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), resample)
                img.save(tmp, format="JPEG", quality=JPEG_QUALITY, optimize=True)
            os.replace(tmp, dst)
            src.unlink(missing_ok=True)
        except Exception as exc:
            logging.error("压缩失败 %s: %s", src.name, exc)
            tmp.unlink(missing_ok=True)


def spill_to_fallback(force_all: bool = False) -> None:
    """当 /dev/shm 可用空间低于阈值或退出上传失败时，将 BATCH_DIR 溢出到闪存兜底。"""
    if not force_all and get_free_mb(BATCH_DIR) >= SHM_MIN_FREE_MB:
        return
    files = list_jpgs(BATCH_DIR)
    if not files:
        return
    moved = 0
    for src in files:
        if not force_all and get_free_mb(BATCH_DIR) >= (SHM_MIN_FREE_MB + 10):
            break
        dst = FALLBACK_DIR / src.name
        tmp = FALLBACK_DIR / f".{src.name}.part"
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
            src.unlink(missing_ok=True)
            moved += 1
        except Exception as exc:
            logging.error("溢出落盘失败 %s: %s", src.name, exc)
            tmp.unlink(missing_ok=True)
            break
    if moved > 0:
        logging.warning("已将 %d 张压缩图溢出转存到闪存兜底目录（内存盘剩余 %.1f MB）", moved, get_free_mb(BATCH_DIR))


def ensure_webdav_dir(session: requests.Session, date_str: str, created_dirs: set) -> bool:
    if date_str in created_dirs:
        return True
    target_url = f"{WEBDAV_URL}/{date_str}/"
    r = session.request("MKCOL", target_url, timeout=15, allow_redirects=False)
    if r.status_code in (201, 405):
        created_dirs.add(date_str)
        return True

    if r.status_code == 409:
        parts = urlsplit(WEBDAV_URL)
        cur = f"{parts.scheme}://{parts.netloc}"
        for seg in [seg for seg in parts.path.split("/") if seg]:
            cur = f"{cur}/{seg}"
            session.request("MKCOL", cur + "/", timeout=15, allow_redirects=False)
        r = session.request("MKCOL", target_url, timeout=15, allow_redirects=False)
        if r.status_code in (201, 405):
            created_dirs.add(date_str)
            return True

    logging.error("创建远端目录 %s 失败: HTTP %s %s", target_url, r.status_code, r.text[:120])
    return False


def flush_to_webdav() -> bool:
    session = requests.Session()
    session.auth = (WEBDAV_USER, WEBDAV_PASSWORD)
    session.verify = WEBDAV_VERIFY_SSL
    created_dirs = set()
    uploaded = 0
    try:
        for folder in (FALLBACK_DIR, BATCH_DIR):
            for fpath in list_jpgs(folder):
                date_str = date_folder_for(fpath)
                if not ensure_webdav_dir(session, date_str, created_dirs):
                    return False
                remote_url = f"{WEBDAV_URL}/{date_str}/{fpath.name}"
                with open(fpath, "rb") as f:
                    r = session.put(remote_url, data=f, timeout=30, allow_redirects=False)
                if r.status_code in (201, 204):
                    fpath.unlink(missing_ok=True)
                    uploaded += 1
                else:
                    logging.error("上传失败 %s -> HTTP %s %s", fpath.name, r.status_code, r.text[:120])
                    return False
        if uploaded > 0:
            logging.info("批量上传完成：共 %d 张已安全传至 NAS WebDAV", uploaded)
        return True
    except Exception as exc:
        logging.error("WebDAV 上传异常（已完成 %d 张）: %s", uploaded, exc)
        return False
    finally:
        session.close()


def main() -> None:
    logging.info(
        "图片压缩与批量转存启动：进水=%s 攒批=%s 兜底=%s 触发=%.0fMB 内存保底=%.0fMB",
        RAW_DIR, BATCH_DIR, FALLBACK_DIR, BATCH_TRIGGER_MB, SHM_MIN_FREE_MB,
    )
    last_upload_fail_ts = 0.0

    while not stop_requested:
        process_raw_files()
        batch_mb = get_dir_size_mb(BATCH_DIR)
        free_mb = get_free_mb(BATCH_DIR)
        has_fallback = len(list_jpgs(FALLBACK_DIR)) > 0

        need_upload = (batch_mb >= BATCH_TRIGGER_MB) or (free_mb < SHM_MIN_FREE_MB) or has_fallback
        if need_upload and (time.monotonic() - last_upload_fail_ts >= UPLOAD_RETRY_COOLDOWN):
            logging.info("触发批量上传（攒批 %.1f MB，内存盘剩余 %.1f MB）", batch_mb, free_mb)
            if flush_to_webdav():
                last_upload_fail_ts = 0.0
            else:
                last_upload_fail_ts = time.monotonic()

        spill_to_fallback(force_all=False)
        for _ in range(int(max(1, SCAN_INTERVAL * 2))):
            if stop_requested:
                break
            time.sleep(0.5)

    process_raw_files()
    if list_jpgs(BATCH_DIR) or list_jpgs(FALLBACK_DIR):
        logging.info("退出前冲刷剩余图片至 WebDAV...")
        if not flush_to_webdav():
            spill_to_fallback(force_all=True)
    logging.info("已优雅退出。")


if __name__ == "__main__":
    main()
