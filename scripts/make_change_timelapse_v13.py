#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一体化预分析 + 延时视频合成（Python 3.7）

版本日志
--------
版本号规则：文件名 = 内部版本号（如 make_change_timelapse_v13.py 对应下面的 V13），
不维护两套标记。

V13 | 2026-12-06
- 新增 --static-stride K：静止段抽稀。
  连续被判为静止（SKIPPED_HASH / NO_SIGNIFICANT_CHANGE）的照片，每 K 张只输出 1 帧；
  判为变化（GLOBAL / LOCAL）的照片一律保留，一帧都不抽；
  每段静止的首帧与末帧强制保留，保证与前后变化段衔接；
  K=1（默认）等于关闭，与旧版行为完全一致。
- 全部 36 个命令行参数补充详细中文行内注释（按 7 组拆分）与 help 文本。
- 修复 --help 崩溃：help 文本中含有单个 % 会触发 ValueError，已改为 %%。
- 合成循环中的照片行查找由 O(n^2) 线性扫描改为字典查找。

V10 | 2026-12-01
- 修复崩溃：同一批照片混有不同分辨率/宽高比时，cv2.absdiff 报
  (-209:Sizes of input arguments do not match)。detect_change 现在先对齐到后一张的尺寸再比较。
- 分辨率发生变化时不再因哈希相近而跳过比较（画面基准已变）；并打印提示（最多 20 条）。
- 单帧比较若抛 cv2.error，降级为"整体变化"并继续，不再中断整批分析（避免跑了几千张白费）。

V9 | 2026-12-01
- 新增画面左上角时间戳：从文件名解析 YYYYMMDD_HHMMSS，按秒显示（如 2026-11-29 11:07:30）。
  白字 + 黑描边，字号随分辨率自动缩放；解析失败则不显示。可用 --no-timestamp 关闭。
- 说明：时间戳直接画在合成画面上；若最终做 90/270 旋转，文字会随之旋转（属预期，正常拍摄 rotate=0 不受影响）。

V8 | 2026-12-01
- 新增 --fit {source,pad,crop}，默认 source：画布宽高比跟随原图，画面铺满、无模糊边、不裁切。

V7 | 2026-12-01
- 修复严重方向 bug：--width/--height 现在表示"最终输出"画布尺寸。
  当 90/270 旋转时，中转画布自动转置为竖屏（宽高互换），旋转后得到用户要的横屏。
  旧版用横屏尺寸做中转画布再旋转，输出变成竖屏，与真实方向相反。

V6 | 2026-12-01
- 改为严格两阶段：先完整编码未旋转的 1920x1080（或指定画布）中间视频，
  等中间视频编码结束后，再由第二次 FFmpeg 调用旋转整个 MP4 并输出最终文件。
- 90/270 度旋转后交换最终宽高；180 度保持宽高不变。
- 旋转为 0 时直接输出，不生成中间文件。
- 预分析、画面适配、局部事件延长及淡入淡出逻辑保持不变。

V5 | 2026-12-01
- 尝试在最终编码阶段通过输出滤镜旋转整幅画面；但用户实测画面仍未正确旋转。

V4 | 2026-12-01
- 集成照片预分析与延时视频合成；增加最终旋转角度参数。
"""

import argparse
import csv
import datetime
import math
import re
import subprocess
import traceback
from pathlib import Path

import cv2
import numpy as np

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def imread_unicode(path, reduced=1):
    """Unicode 安全的读图：cv2.imread 在 Windows 中文路径下会失败，
    改用 np.fromfile + cv2.imdecode 绕过路径编码问题。
    reduced=1 原分辨率；2/4 为按 1/2、1/4 降采样解码（省内存、更快）。
    原分辨率解码若内存不足，会自动降级到 1/2 解码。"""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except (OSError, IOError):
        return None
    if data.size == 0:
        return None
    flags = {1: cv2.IMREAD_COLOR,
             2: cv2.IMREAD_REDUCED_COLOR_2,
             4: cv2.IMREAD_REDUCED_COLOR_4}.get(reduced, cv2.IMREAD_COLOR)
    try:
        return cv2.imdecode(data, flags)
    except cv2.error:
        if reduced == 1:
            try:
                return cv2.imdecode(data, cv2.IMREAD_REDUCED_COLOR_2)
            except cv2.error:
                return None
        return None


def natural_key(path):
    return [int(x) if x.isdigit() else x.lower()
            for x in re.split(r"(\d+)", path.name)]


def resize_for_analysis(img, max_width):
    h, w = img.shape[:2]
    if w <= max_width:
        return img
    scale = float(max_width) / w
    return cv2.resize(img, (max_width, max(1, int(round(h * scale)))),
                      interpolation=cv2.INTER_AREA)


def bits_distance(a, b):
    return bin(int(a) ^ int(b)).count("1")


def calc_ahash(gray):
    small = cv2.resize(gray, (8, 8), interpolation=cv2.INTER_AREA)
    mean_value = float(np.mean(small))
    value = 0
    for pixel in small.flatten():
        value = (value << 1) | int(float(pixel) >= mean_value)
    return value


def calc_dhash(gray):
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    value = 0
    for y in range(8):
        for x in range(8):
            value = (value << 1) | int(small[y, x] > small[y, x + 1])
    return value


def calc_phash(gray):
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA)
    dct = cv2.dct(np.float32(small))
    low = dct[:8, :8].copy()
    median_value = float(np.median(low.flatten()[1:]))
    value = 0
    for item in low.flatten():
        value = (value << 1) | int(float(item) > median_value)
    return value


def calculate_hashes(img):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return calc_phash(gray), calc_dhash(gray), calc_ahash(gray)


def detect_change(img_a, img_b, pixel_threshold, min_area, blur_size):
    # 同一批照片里可能混有不同分辨率/宽高比（换摄像头、改画质、横竖拍切换）。
    # resize_for_analysis 只固定宽度，高度随比例变化，两张分析图尺寸就对不上了，
    # cv2.absdiff 会直接抛 (-209:Sizes of input arguments do not match)。
    # 这里先以后一张的尺寸为准对齐，保证逐帧比较总能进行。
    if img_a.shape[:2] != img_b.shape[:2]:
        img_a = cv2.resize(img_a, (img_b.shape[1], img_b.shape[0]),
                           interpolation=cv2.INTER_AREA)
    gray_a = cv2.cvtColor(img_a, cv2.COLOR_BGR2GRAY)
    gray_b = cv2.cvtColor(img_b, cv2.COLOR_BGR2GRAY)
    if blur_size >= 3:
        k = blur_size if blur_size % 2 else blur_size + 1
        gray_a = cv2.GaussianBlur(gray_a, (k, k), 0)
        gray_b = cv2.GaussianBlur(gray_b, (k, k), 0)
    diff = cv2.absdiff(gray_a, gray_b)
    _, mask = cv2.threshold(diff, pixel_threshold, 255, cv2.THRESH_BINARY)
    kernel = np.ones((3, 3), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    h, w = mask.shape
    ratio = cv2.countNonZero(mask) / float(w * h)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(
        mask, connectivity=8)
    components = []
    for i in range(1, count):
        x, y, bw, bh, area = stats[i]
        if area >= min_area:
            components.append({
                "x": int(x), "y": int(y), "w": int(bw), "h": int(bh),
                "area": int(area)
            })
    return ratio, components, mask


def analyze_images(files, args, analysis_dir):
    preview_dir = analysis_dir / "previews"
    preview_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    tracks = []
    next_track = 1
    previous = None
    hash_skipped = 0
    cv_count = 0
    size_changed_count = 0

    for idx, path in enumerate(files):
        original = imread_unicode(path, reduced=2)
        if original is None:
            print("警告：无法读取，跳过 {}".format(path.name), flush=True)
            continue
        small = resize_for_analysis(original, args.max_width)
        hashes = calculate_hashes(small)

        if previous is None:
            previous = (path, small, hashes)
            continue

        prev_path, prev_img, prev_hashes = previous
        pd = bits_distance(prev_hashes[0], hashes[0])
        dd = bits_distance(prev_hashes[1], hashes[1])
        ad = bits_distance(prev_hashes[2], hashes[2])
        size_changed = prev_img.shape[:2] != small.shape[:2]
        if size_changed:
            size_changed_count += 1
            if size_changed_count <= 20:
                print("提示：分辨率变化 {} ({}x{}) -> {} ({}x{})，已自动对齐后再比较。"
                      .format(prev_path.name, prev_img.shape[1], prev_img.shape[0],
                              path.name, small.shape[1], small.shape[0]), flush=True)
        # 分辨率变了说明画面基准整体变了，不能因为哈希相近就跳过比较。
        skip = (not size_changed and
                pd <= args.phash_threshold and
                dd <= args.dhash_threshold and
                ad <= args.ahash_threshold)

        ratio = 0.0
        components = []
        focus_boxes = []
        track_id = ""

        if skip:
            kind = "SKIPPED_HASH"
            hash_skipped += 1
            preview = small.copy()
        else:
            try:
                ratio, components, mask = detect_change(
                    prev_img, small, args.pixel_threshold,
                    args.min_component_area, args.blur_size)
            except cv2.error as exc:
                # 单帧比较失败（异常图、通道数不一致等）不该让整批分析白跑。
                # 退化成“整体变化”，最终仍由延长策略决定保留几帧。
                first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else "cv2.error"
                print("警告：{} 与 {} 比较失败（{}），按整体变化处理。".format(
                    prev_path.name, path.name, first_line), flush=True)
                ratio, components = 1.0, []
                mask = np.full(small.shape[:2], 255, dtype=np.uint8)
            cv_count += 1
            h, w = mask.shape
            area = float(w * h)
            for comp in components:
                bbox_ratio = comp["w"] * comp["h"] / area
                fill_ratio = comp["area"] / float(max(1, comp["w"] * comp["h"]))
                if bbox_ratio <= args.max_local_box_ratio and fill_ratio >= 0.015:
                    focus_boxes.append((comp["x"], comp["y"], comp["w"], comp["h"]))

            if ratio >= args.global_ratio or len(components) > args.max_local_components:
                kind = "GLOBAL"
            elif focus_boxes:
                kind = "LOCAL"
            elif components:
                kind = "GLOBAL"
            else:
                kind = "NO_SIGNIFICANT_CHANGE"

            # 沿用 V3 的最近位置轨迹关联逻辑。
            diagonal = math.hypot(w, h)
            for box in focus_boxes:
                cx, cy = box[0] + box[2] / 2.0, box[1] + box[3] / 2.0
                found = None
                for tr in tracks:
                    if idx - tr["last_idx"] > 6:
                        continue
                    ox, oy, ow, oh = tr["box"]
                    ocx, ocy = ox + ow / 2.0, oy + oh / 2.0
                    iou_x1, iou_y1 = max(ox, box[0]), max(oy, box[1])
                    iou_x2 = min(ox + ow, box[0] + box[2])
                    iou_y2 = min(oy + oh, box[1] + box[3])
                    inter = max(0, iou_x2 - iou_x1) * max(0, iou_y2 - iou_y1)
                    union = ow * oh + box[2] * box[3] - inter
                    iou = inter / float(union) if union else 0.0
                    dist = math.hypot(cx - ocx, cy - ocy)
                    if iou > 0.02 or dist <= diagonal * args.near_ratio:
                        found = tr
                        break
                if found is None:
                    found = {"id": next_track, "last_idx": idx, "box": box,
                             "observations": 0}
                    tracks.append(found)
                    next_track += 1
                found["last_idx"] = idx
                found["box"] = box
                found["observations"] += 1
                if not track_id:
                    track_id = found["id"]

            preview = small.copy()
            for x, y, bw, bh in focus_boxes:
                cv2.rectangle(preview, (x, y), (x + bw, y + bh), (0, 0, 255), 2)

        sh, sw = small.shape[:2]
        oh, ow = original.shape[:2]
        sx, sy = ow / float(sw), oh / float(sh)
        original_boxes = [
            (int(round(x * sx)), int(round(y * sy)),
             int(round(bw * sx)), int(round(bh * sy)))
            for x, y, bw, bh in focus_boxes
        ]
        main_box = max(original_boxes, key=lambda b: b[2] * b[3]) if original_boxes else None

        rows.append({
            "pair_index": idx,
            "from_image": prev_path.name,
            "to_image": path.name,
            "phash_distance": pd, "dhash_distance": dd, "ahash_distance": ad,
            "opencv_processed": 0 if skip else 1,
            "change_ratio": "{:.6f}".format(ratio),
            "component_count": len(components),
            "change_kind": kind,
            "track_id": track_id,
            "focus_box_original_xywh": "" if main_box is None else ",".join(map(str, main_box)),
            "focus_boxes_original_xywh": ";".join(",".join(map(str, b)) for b in original_boxes)
        })

        label = ("HASH SKIP" if skip else "{} {:.2%}".format(kind, ratio))
        cv2.putText(preview, label, (8, 22), cv2.FONT_HERSHEY_SIMPLEX,
                    0.42, (0, 0, 255), 1, cv2.LINE_AA)
        cv2.imwrite(str(preview_dir / "{:06d}_{}_change.jpg".format(idx, path.stem)),
                    preview)

        if idx % 50 == 0:
            print("预分析 {}/{}：{}（OpenCV={}，哈希跳过={}）".format(
                idx, len(files) - 1, path.name, cv_count, hash_skipped), flush=True)
        previous = (path, small, hashes)

    analysis_dir.mkdir(parents=True, exist_ok=True)
    csv_path = analysis_dir / "frame_changes.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        fields = list(rows[0].keys()) if rows else []
        writer = csv.DictWriter(f, fieldnames=fields)
        if fields:
            writer.writeheader()
            writer.writerows(rows)
    print("预分析完成：OpenCV={} 组，哈希跳过={} 组；CSV={}".format(
        cv_count, hash_skipped, csv_path), flush=True)
    return rows, csv_path


def parse_boxes(value):
    result = []
    for item in (value or "").split(";"):
        try:
            x, y, w, h = [int(float(v)) for v in item.split(",")]
            if w > 0 and h > 0:
                result.append((x, y, w, h))
        except (ValueError, TypeError):
            pass
    return result


def box_center(box):
    x, y, w, h = box
    return x + w / 2.0, y + h / 2.0


def build_local_events(rows, image_width, image_height, max_gap, distance_ratio):
    max_distance = math.hypot(image_width, image_height) * distance_ratio
    detections = []
    for row in rows:
        if row.get("change_kind") != "LOCAL":
            continue
        boxes = parse_boxes(row.get("focus_boxes_original_xywh", ""))
        boxes = [b for b in boxes if b[2] >= 24 and b[3] >= 24 and b[2] * b[3] >= 1000]
        if not boxes:
            continue
        box = max(boxes, key=lambda b: b[2] * b[3])
        try:
            pair_idx = int(row.get("pair_index") or 0)
            ratio = float(row.get("change_ratio") or 0)
        except ValueError:
            continue
        detections.append({
            "pair_index": pair_idx, "to_image": row.get("to_image", ""),
            "ratio": ratio, "track_id": str(row.get("track_id") or ""),
            "box": box
        })
    detections.sort(key=lambda d: d["pair_index"])
    events = []
    for det in detections:
        matched = None
        for event in reversed(events):
            gap = det["pair_index"] - event["last_pair"]
            if gap > max_gap:
                break
            same_track = det["track_id"] and det["track_id"] == event["last_track"]
            cx, cy = box_center(det["box"])
            near = any(math.hypot(cx - box_center(b)[0], cy - box_center(b)[1])
                       <= max_distance for b in event["recent"][-4:])
            if same_track or near:
                matched = event
                break
        if matched is None:
            matched = {"items": [], "last_pair": det["pair_index"],
                       "last_track": det["track_id"], "recent": []}
            events.append(matched)
        matched["items"].append(det)
        matched["last_pair"] = det["pair_index"]
        matched["last_track"] = det["track_id"]
        matched["recent"].append(det["box"])

    peak_map = {}
    for number, event in enumerate(events, 1):
        peak = max(event["items"], key=lambda d: d["ratio"])
        peak_map[peak["to_image"]] = number
    return events, peak_map, len(detections)


def build_static_stride_keep(files, rows, stride):
    """计算“静止段抽稀”后仍要输出画面的照片索引集合。

    规则（只在 stride > 1 时生效）：
    - 连续被判为静止（SKIPPED_HASH / NO_SIGNIFICANT_CHANGE）的照片，每 stride 张只保留 1 张；
    - 被判为变化（GLOBAL / LOCAL）的照片一律保留，一帧都不丢；
    - 每个静止段的首帧和末帧强制保留，保证与前后变化段衔接自然；
    - stride <= 1 时返回全部索引，等于关闭该功能（与旧版行为完全一致）。

    这样压缩掉的只有“画面没变、只剩时间戳在走”的那部分，时长不会被硬性截断。
    """
    n = len(files)
    if stride <= 1:
        return set(range(n))

    static_kinds = ("SKIPPED_HASH", "NO_SIGNIFICANT_CHANGE")
    # pair_index = idx 表示第 idx 张照片相对前一张的变化类型
    kind_of = {0: "FIRST"}
    for row in rows:
        try:
            idx = int(row.get("pair_index") or 0)
        except (TypeError, ValueError):
            continue
        kind_of[idx] = row.get("change_kind", "")

    keep = {0}
    i = 1
    while i < n:
        if kind_of.get(i, "") not in static_kinds:
            keep.add(i)
            i += 1
            continue
        j = i
        while j < n and kind_of.get(j, "") in static_kinds:
            j += 1
        seg_start, seg_end = i, j - 1
        keep.add(seg_start)
        keep.add(seg_end)
        for k in range(seg_start + stride, seg_end, stride):
            keep.add(k)
        i = j
    return keep


def cover_resize(img, out_w, out_h):
    h, w = img.shape[:2]
    scale = max(float(out_w) / w, float(out_h) / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(img, (nw, nh),
                         interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    x, y = max(0, (nw - out_w) // 2), max(0, (nh - out_h) // 2)
    return resized[y:y + out_h, x:x + out_w]


def contain_resize(img, out_w, out_h):
    h, w = img.shape[:2]
    scale = min(float(out_w) / w, float(out_h) / h)
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    return cv2.resize(img, (nw, nh),
                      interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)


def frame_time_label(path):
    """从文件名解析时间，返回 'YYYY-MM-DD HH:MM:SS'；失败返回 None。
    支持 20261129_110730 / 20261129-110730 / 20261129110730 等格式。"""
    name = path.name
    m = re.search(r"(\d{4})(\d{2})(\d{2})[_\-\s]?(\d{2})(\d{2})(\d{2})", name)
    digits = "".join(m.groups()) if m else None
    if not digits:
        m2 = re.search(r"(\d{14})", name)
        digits = m2.group(1) if m2 else None
    if not digits:
        return None
    try:
        dt = datetime.datetime.strptime(digits, "%Y%m%d%H%M%S")
    except ValueError:
        return None
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def add_timestamp(img, text):
    """在左上角画白字黑边时间戳，字号随画面高度缩放。"""
    if not text:
        return img
    h, w = img.shape[:2]
    scale = max(0.6, h / 1000.0 * 0.9)
    thickness = max(1, int(round(scale * 1.8)))
    x = int(w * 0.018)
    y = int(h * 0.035) + int(22 * scale)
    cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale,
                (0, 0, 0), thickness + 2, cv2.LINE_AA)
    cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale,
                (255, 255, 255), thickness, cv2.LINE_AA)
    return img


def compose_frame(img, out_w, out_h, label=None):
    # 画布比例与原图基本一致时，contain 结果已接近铺满，直接 cover 铺满，
    # 避免因取整在四周留下 1~2 像素的模糊细边。
    fg = contain_resize(img, out_w, out_h)
    fh, fw = fg.shape[:2]
    if fw >= out_w - 2 and fh >= out_h - 2:
        return add_timestamp(cover_resize(img, out_w, out_h), label)
    bg = cover_resize(img, out_w, out_h)
    bg = cv2.GaussianBlur(bg, (0, 0), 28)
    bg = (bg.astype(np.float32) * 0.48).clip(0, 255).astype(np.uint8)
    x, y = (out_w - fw) // 2, (out_h - fh) // 2
    bg[y:y + fh, x:x + fw] = fg
    return add_timestamp(bg, label)


def main():
    ap = argparse.ArgumentParser(description="一体化预分析和延时视频合成 V6")
    # ==================== 路径与输出 ====================
    # 位置参数（必填）：照片所在目录。按文件名自然排序，所以带时间戳的命名
    # （20261129_110730.jpg）最理想；乱序命名会导致时序错乱。
    ap.add_argument("image_dir", help="照片所在目录（必填，位置参数）")

    # 输出的 MP4 文件路径。父目录不存在会自动创建；同名文件直接覆盖。
    # 相对路径则相对“当前所在目录”，不是相对照片目录。
    ap.add_argument("--output", default="timelapse_v5.mp4",
                    help="输出视频路径，默认当前目录下 timelapse_v5.mp4")

    # 预分析产物目录。跑完后里面会有：
    #   frame_changes.csv —— 每两张照片之间的变化比例、变化类型、局部框坐标
    #   previews/         —— 每对照片的对比缩略图，红框标出检测到的变化区域
    # 默认在照片目录下新建 change_analysis_v4（只新增文件，不动照片）。
    ap.add_argument("--analysis-dir", default=None,
                    help="预分析产物目录；默认 <照片目录>/change_analysis_v4")

    # ==================== 输出画布尺寸 ====================
    # 输出视频宽度（像素）。这是唯一需要关心的尺寸参数：
    #   --fit source（默认）时，高度由原图宽高比自动推导，--height 会被忽略。
    #   例：原图 4160x3120（4:3）时，--width 1920 -> 输出 1920x1440；
    #        --width 4160 -> 输出 4160x3120。
    # 调大 = 更清晰，但文件更大、编码更慢、吃内存更多。
    ap.add_argument("--width", type=int, default=1920,
                    help="最终输出宽度（像素）；默认 1920。source 模式下高度自动按原图比例推导")

    # 输出视频高度（像素）。只在 --fit pad / --fit crop 下生效；
    # --fit source（默认）下这个值被完全忽略。想改尺寸请用 --width。
    ap.add_argument("--height", type=int, default=1080,
                    help="最终输出高度（像素）；仅 pad/crop 模式生效，source 模式被忽略")

    # 画布适配方式，决定照片怎么放进输出画布：
    #   source（默认）：画布宽高比 = 原图宽高比。画面完整、不变形、无模糊边，
    #                   代价是输出比例跟着原图走（4:3 原图就输出 4:3）。
    #   pad    ：强制用 --width x --height，照片等比缩小后居中，四周补模糊背景（旧版行为）。
    #   crop   ：强制用 --width x --height，照片等比放大到铺满，超出部分裁掉。
    ap.add_argument("--fit", choices=["source", "pad", "crop"], default="source",
                    help="source=跟随原图比例(默认,铺满无模糊边)；pad=固定尺寸+模糊边；crop=固定尺寸+裁切铺满")

    # ==================== 帧率与时长（决定视频多长） ====================
    # 输出帧率。总时长 = 总帧数 / fps。30 是通用值；
    # 提高 fps 会让同样的帧数播放得更快（时长变短）。
    ap.add_argument("--fps", type=int, default=30,
                    help="输出帧率，默认 30")

    # ★ 每张照片输出几帧 —— 直接决定视频总长度，最容易算错的一个参数。
    #   总帧数 ≈ 照片数 × frames_per_photo（再叠加下面局部事件额外加的帧）
    #   时长（秒）= 总帧数 / fps
    #   例：718 张 × 2 帧 ÷ 30fps ≈ 47.9 秒；改成 1 帧则 ≈ 23.9 秒。
    #   这个值和“画面动不动”完全无关：静止画面也照样每张出这么多帧。
    #   画面几乎静止的素材建议设 1；想让每个瞬间多停留就调大。
    ap.add_argument("--frames-per-photo", type=int, default=2,
                    help="每张照片输出的帧数，直接决定视频时长，默认 2")

    # 【静止段抽稀】连续画面几乎不变时，每 K 张照片只输出 1 帧，
    # 让“没内容的等待时间”快速流过，而真正有变化的部分一帧都不丢。
    #   1 = 关闭（每张都输出，与最初版本行为一致）
    #   3 = 默认。静止段每 3 张保留 1 帧（相当于静止段 3 倍速）
    #   5 = 更激进，静止段压到 1/5；8 以上时间戳跳跃明显
    # 规则细节：
    #   - 只压缩“被判为静止”的帧（SKIPPED_HASH / NO_SIGNIFICANT_CHANGE）；
    #   - GLOBAL / LOCAL 变化帧永远保留，一帧不抽；
    #   - 每段静止的首帧和末帧强制保留，保证与前后变化段衔接。
    # 因此最终时长不是简单除以 K，而是取决于你素材里静止段占多大比例。
    # 画面静止时唯一在变的只有左上角时间戳，抽稀后时间戳跳得更快，
    # 但仍连续推进，能看出这段时间确实录了、没有被跳过。
    ap.add_argument("--static-stride", type=int, default=3,
                    help="静止段抽稀倍数：连续静止照片每 K 张输出 1 帧（=静止段K倍速），"
                         "默认 3；1=关闭抽稀")

    # 检测到局部变化时，该帧额外输出的帧数（制造“停顿强调”效果）。
    # 只作用于被判为 LOCAL 的帧，不会缩短静止画面。
    ap.add_argument("--event-frames", type=int, default=18,
                    help="局部事件峰值帧输出的帧数，默认 18")

    # 事件合并的间隔上限：两次局部变化之间相隔多少个“照片对”仍算同一段事件。
    # 调大 = 更容易把连续动作并成一段（停顿更长）；调小 = 更容易拆成多段。
    ap.add_argument("--event-gap", type=int, default=6,
                    help="两次局部变化间隔多少帧以内合并为同一事件，默认 6")

    # 事件合并的距离阈值：以画面对角线为基准的比例。
    # 两次变化的中心距离 ≤ 对角线 × 该值，且间隔够近，才并成同一段事件。
    # 0.15 = 对角线 15% 以内算同一处；调大更宽松，调小更严格。
    ap.add_argument("--event-distance-ratio", type=float, default=0.15,
                    help="事件合并的中心距离阈值（相对画面对角线），默认 0.15")

    # ==================== 片头片尾转场 ====================
    # 开头淡入秒数，0 = 不淡入（硬切）。
    ap.add_argument("--fade-in", type=float, default=1.0,
                    help="片头淡入秒数，默认 1.0；填 0 关闭")

    # 结尾淡出秒数，0 = 不淡出（硬切）。
    ap.add_argument("--fade-out", type=float, default=1.5,
                    help="片尾淡出秒数，默认 1.5；填 0 关闭")

    # ==================== 画面方向与叠加文字 ====================
    # 整片最后统一旋转的角度（作用在成片，不是单张照片）：
    #   0  ：不旋转 —— 正常横拍、画面本来就是正的时候用这个。
    #   90 ：顺时针转 90 度 —— 竖屏素材转横屏时用。
    #   270：逆时针转 90 度 —— 横拍但画面侧倒 90 度时用（如 capt07 那个样本）。
    #   180：转 180 度 —— 画面完全倒置时用。
    # 注意：非 0 角度时，左上角时间戳会跟着一起旋转，文字位置和方向都会变。
    ap.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], default=0,
                    help="整片最终旋转角度：0/90/180/270；90=顺时针，270=逆时针")

    # 关闭画面左上角的时间戳（默认开启）。时间取自文件名里的 YYYYMMDD_HHMMSS。
    ap.add_argument("--no-timestamp", action="store_true",
                    help="关闭左上角时间戳（默认显示）")

    # ==================== H.264 编码参数 ====================
    # 画质/体积平衡。取值范围 0~51，越小画质越好、体积越大。
    #   18 视觉无损（默认）；23 体积明显变小但肉眼几乎无差；28 以上开始发糊。
    ap.add_argument("--crf", type=int, default=18,
                    help="x264 画质 0~51，越小越好，默认 18（视觉无损）")

    # 编码线程数。0 = 交给 FFmpeg 自动决定（多核机器最快）。
    # 内存紧张（可用内存 < 2GB）或大分辨率报 malloc 失败时，设 1 或 2。
    ap.add_argument("--threads", type=int, default=0,
                    help="编码线程数；0=自动（默认），内存紧张时设 1 或 2")

    # x264 预设：越慢压缩率越高（同画质体积更小，但耗时更久）。
    #   速度顺序：ultrafast < superfast < veryfast < faster < fast < medium < slow
    #   默认 medium（平衡）。机器慢/内存小用 veryfast；追求小体积用 slow。
    ap.add_argument("--preset", default="medium",
                    help="x264 预设，默认 medium；弱机用 veryfast，压更狠用 slow")

    # x264 额外调优，原样透传给 FFmpeg 的 -tune。
    # 常用 zerolatency：关闭 lookahead 和 B 帧，显著降低内存占用。
    ap.add_argument("--tune", default=None,
                    help="x264 tune，如 zerolatency（降内存）；默认不启用")

    # FFmpeg 可执行文件路径。默认从系统 PATH 里找 ffmpeg；
    # 没装、或想指定某个版本时填完整路径（Windows 路径含空格要加引号）。
    ap.add_argument("--ffmpeg", default="ffmpeg",
                    help="FFmpeg 可执行文件路径，默认使用 PATH 中的 ffmpeg")

    # ==================== 预分析（变化检测）参数 ====================
    # 以下参数只影响“检测到多少变化、要不要给局部动作额外加帧”，
    # 不影响画面的基础清晰度。默认值沿用 V3 实测过的配置，一般不需要改。

    # 分析用的缩放宽度：照片先等比缩到这个宽度再逐像素比较，用于加速和抗噪。
    # 越大越灵敏但越慢；480 是速度与精度的折中。
    ap.add_argument("--max-width", type=int, default=480,
                    help="预分析缩放宽度（像素），默认 480；越大越灵敏也越慢")

    # 像素差异阈值（0~255，按灰度计）：某个像素与前一张相差超过该值才记为“变了”。
    # 调大 = 只对明显变化敏感（抗噪，但可能漏掉细微动作）；
    # 调小 = 更敏感（连光照明暗的缓慢漂移都会被算成变化）。
    # 室内靠日光照明、画面基本静止的素材，建议调到 35~45 抑制误判。
    ap.add_argument("--pixel-threshold", type=int, default=28,
                    help="像素灰度差阈值 0~255，默认 28；调大更抗噪、调小更敏感")

    # 最小连通块面积（分析图坐标系，480 宽下按像素算）：小于该面积的变化块
    # 当作噪点丢弃。调大 = 过滤更多小噪点；调小 = 能捕捉更细微的动作。
    ap.add_argument("--min-component-area", type=int, default=8,
                    help="最小变化连通块面积（像素），默认 8，用于滤掉噪点")

    # “整体变化”判定阈值：变化像素占全图的比例 ≥ 该值，就判为 GLOBAL
    # （大面积变动，例如换场景、镜头被大幅移动）。
    # 0.12 = 12%。调大 = 只有大面积变动才算整体变化；调小 = 更容易判成整体变化。
    ap.add_argument("--global-ratio", type=float, default=0.12,
                    help="整体变化的像素占比阈值，默认 0.12（即 12 个百分点）")

    # 局部连通块数量上限：变化碎块数量超过该值，说明画面碎得不像单一动作，
    # 直接改判为整体变化（GLOBAL）。
    ap.add_argument("--max-local-components", type=int, default=8,
                    help="局部连通块数量上限，超过则判为整体变化，默认 8")

    # 单个局部框的面积占比上限：某一块变化的外接框占全图面积超过该值，
    # 就不算“局部”，按整体变化处理。0.08 = 8%。
    ap.add_argument("--max-local-box-ratio", type=float, default=0.08,
                    help="单个局部变化框占全图面积上限，默认 0.08（即 8%%），超过按整体变化处理")

    # 轨迹关联的距离阈值：相邻检测中心距离 ≤ 分析图对角线 × 该值，且框有重叠，
    # 就认为还是同一个运动目标，沿用同一个 track_id（用于把一段动作串起来）。
    ap.add_argument("--near-ratio", type=float, default=0.12,
                    help="同一目标轨迹关联的距离阈值（相对分析图对角线），默认 0.12")

    # 比较前的灰度高斯模糊核大小（必须是奇数，填偶数会自动 +1）。≥3 才启用。
    # 作用是压制噪点和轻微抖动；填 0 或 1 关闭模糊：
    #   关闭的好处是保留细枝末节，坏处是传感器噪点会被算成变化。
    ap.add_argument("--blur-size", type=int, default=3,
                    help="比较前的模糊核大小（奇数），默认 3；填 0 或 1 关闭模糊")

    # 三种哈希（感知哈希/差异哈希/平均哈希）的汉明距离阈值：
    # 两张照片的三个哈希距离都 ≤ 各自阈值时，直接跳过逐像素比较，判定为“几乎相同”，
    # 用来省时间。0 = 必须完全一致才跳过。
    # 阈值调大 = 跳过更多、更快，但可能漏掉小幅变化（影响局部事件加帧）。
    ap.add_argument("--phash-threshold", type=int, default=0,
                    help="感知哈希汉明距离阈值，≤则跳过逐像素比较，默认 0（只跳过完全一致）")
    ap.add_argument("--dhash-threshold", type=int, default=0,
                    help="差异哈希汉明距离阈值，默认 0（含义同上）")
    ap.add_argument("--ahash-threshold", type=int, default=0,
                    help="平均哈希汉明距离阈值，默认 0（含义同上）")
    args = ap.parse_args()

    if args.fit != "source" and (args.width % 2 or args.height % 2):
        raise SystemExit("输出宽高必须为偶数。")
    if args.frames_per_photo < 1 or args.event_frames < args.frames_per_photo:
        raise SystemExit("帧数参数无效。")
    if args.max_width < 32:
        raise SystemExit("--max-width 至少32。")

    image_dir = Path(args.image_dir)
    if not image_dir.is_dir():
        raise SystemExit("照片目录不存在：" + str(image_dir))
    files = sorted([p for p in image_dir.iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS],
                   key=natural_key)
    if len(files) < 2:
        raise SystemExit("至少需要两张照片。")

    analysis_dir = Path(args.analysis_dir) if args.analysis_dir else image_dir / "change_analysis_v4"
    print("第一阶段：预分析 {} 张照片……".format(len(files)), flush=True)
    rows, csv_path = analyze_images(files, args, analysis_dir)

    first = imread_unicode(files[0])
    if first is None:
        raise SystemExit("无法读取第一张照片。")
    src_h, src_w = first.shape[:2]
    events, peak_map, local_count = build_local_events(
        rows, src_w, src_h, args.event_gap, args.event_distance_ratio)

    print("第二阶段：合成视频。LOCAL 检测={} 条，合并事件={} 段，峰值照片={} 张。".format(
        local_count, len(events), len(peak_map)), flush=True)

    # 第一阶段只生成未旋转的完整中间视频；第二阶段再对整个 MP4 做旋转。
    # 画布尺寸来源：
    #   --fit source（默认）：画布宽高比 = 原图宽高比 -> 画面铺满、无模糊边、不裁切
    #   --fit pad：固定 --width x --height，contain + 模糊边（旧行为）
    #   --fit crop：固定 --width x --height，cover 裁切铺满
    if args.fit == "source":
        # --width 表示最终视频宽度；高度按原图比例（考虑 90/270 旋转的宽高互换）推导
        final_w = args.width
        if args.rotate in (90, 270):
            final_h = int(round(final_w * float(src_w) / float(src_h)))
        else:
            final_h = int(round(final_w * float(src_h) / float(src_w)))
        final_w = max(2, final_w - final_w % 2)
        final_h = max(2, final_h - final_h % 2)
    else:
        final_w, final_h = args.width, args.height

    if args.rotate in (90, 270):
        out_w, out_h = final_h, final_w
    else:
        out_w, out_h = final_w, final_h

    print("画布：最终 {}x{}（fit={}，原图 {}x{}，旋转{}度，中转 {}x{}）".format(
        final_w, final_h, args.fit, src_w, src_h, args.rotate, out_w, out_h),
        flush=True)
    output_path = Path(args.output)
    rotate_filter = {
        90: "transpose=clock",
        180: "hflip,vflip",
        270: "transpose=cclock",
    }.get(args.rotate)
    intermediate_path = output_path.with_name(
        output_path.stem + "_unrotated_temp.mp4"
    ) if rotate_filter else output_path

    # 静止段抽稀：算出哪些照片最终需要出画面（stride=1 时等于全部）
    keep_idx = build_static_stride_keep(files, rows, args.static_stride)
    if args.static_stride > 1:
        print("静止抽稀：{} 张中实际输出 {} 张（每 {} 张静止照片取 1 帧；"
              "变化帧全保留，静止段首尾必留）。".format(
                  len(files), len(keep_idx), args.static_stride), flush=True)

    cmd = [args.ffmpeg, "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", "{}x{}".format(out_w, out_h), "-r", str(args.fps),
           "-i", "-", "-an", "-c:v", "libx264", "-preset", args.preset,
           "-crf", str(args.crf), "-pix_fmt", "yuv420p",
           "-movflags", "+faststart"]
    if args.tune:
        cmd += ["-tune", args.tune]
    if args.threads > 0:
        cmd += ["-threads", str(args.threads)]
    cmd.append(str(intermediate_path))

    print("第一阶段：完整合成未旋转视频 {}x{}（中转画布）。".format(
        out_w, out_h), flush=True)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    total_frames = 0
    peak_count = 0
    last_frame = None
    local_rows = global_rows = other_rows = 0

    try:
        first_frame = compose_frame(
            first, out_w, out_h,
            label=None if args.no_timestamp else frame_time_label(files[0]))
        fade_n = max(1, int(round(args.fade_in * args.fps)))
        for i in range(fade_n):
            alpha = (i + 1) / float(fade_n)
            out = (first_frame.astype(np.float32) * alpha).clip(0, 255).astype(np.uint8)
            proc.stdin.write(out.tobytes())
            total_frames += 1
        last_frame = first_frame

        row_by_name = {r.get("to_image"): r for r in rows}
        skipped_by_stride = 0
        for idx, path in enumerate(files[1:], 1):
            # 静止段抽稀：被判为静止且不在保留集合里的照片直接不出画面
            if idx not in keep_idx:
                skipped_by_stride += 1
                continue
            img = imread_unicode(path)
            if img is None:
                continue
            row = row_by_name.get(path.name, {})
            kind = row.get("change_kind", "SKIPPED_HASH")
            if kind == "LOCAL":
                local_rows += 1
            elif kind == "GLOBAL":
                global_rows += 1
            else:
                other_rows += 1

            nframes = args.event_frames if path.name in peak_map else args.frames_per_photo
            if path.name in peak_map:
                peak_count += 1
            frame = compose_frame(
                img, out_w, out_h,
                label=None if args.no_timestamp else frame_time_label(path))
            data = frame.tobytes()
            for _ in range(nframes):
                proc.stdin.write(data)
                total_frames += 1
            last_frame = frame
            if idx % 50 == 0:
                print("视频合成 {}/{} 张；累计帧数={}".format(
                    idx, len(files) - 1, total_frames), flush=True)

        fade_n = max(1, int(round(args.fade_out * args.fps)))
        for i in range(fade_n):
            alpha = 1.0 - (i + 1) / float(fade_n)
            out = (last_frame.astype(np.float32) * alpha).clip(0, 255).astype(np.uint8)
            proc.stdin.write(out.tobytes())
            total_frames += 1

        proc.stdin.close()
        rc = proc.wait()
        if rc:
            raise RuntimeError("第一阶段 FFmpeg 编码失败，退出码 {}".format(rc))

        # 第二阶段：中间 MP4 已经完整落盘后，再旋转整段视频。
        if rotate_filter:
            rotate_cmd = [
                args.ffmpeg, "-y", "-i", str(intermediate_path),
                "-map", "0:v:0", "-an", "-vf", rotate_filter,
                "-metadata:s:v:0", "rotate=0",
                "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf),
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            ]
            if args.tune:
                rotate_cmd += ["-tune", args.tune]
            if args.threads > 0:
                rotate_cmd += ["-threads", str(args.threads)]
            rotate_cmd.append(str(output_path))
            print("第二阶段：对完整中间视频执行最终旋转 {} 度。".format(
                args.rotate), flush=True)
            print("FFmpeg：{}".format(" ".join(rotate_cmd)), flush=True)
            rotate_rc = subprocess.call(rotate_cmd)
            if rotate_rc:
                raise RuntimeError("第二阶段旋转失败，退出码 {}".format(rotate_rc))
            try:
                intermediate_path.unlink()
            except OSError:
                print("提示：临时文件未能删除：{}".format(intermediate_path))
    except Exception:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.terminate()
        raise

    print("\\nV6 合成完成：{}".format(Path(args.output).resolve()))
    print("最终视频尺寸：{}x{}；{} FPS；最终画面旋转={}度。".format(
        final_w, final_h, args.fps, args.rotate))
    print("时长约 {:.2f} 秒；LOCAL={}，GLOBAL={}，其他={}。".format(
        total_frames / float(args.fps), local_rows, global_rows, other_rows))
    print("局部事件={} 段；实际延长峰值照片={} 张。".format(len(events), peak_count))
    if args.static_stride > 1:
        print("静止抽稀：原 {} 张 → 实际输出 {} 张，抽掉 {} 张静止重复画面"
              "（GLOBAL/LOCAL 变化帧一张都没删）。".format(
                  len(files), len(keep_idx), len(files) - len(keep_idx)))
    print("预分析 CSV：{}".format(csv_path))
    print("预览目录：{}".format(analysis_dir / "previews"))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        input("程序发生错误，按 Enter 退出……")
