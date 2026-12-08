# 04 · 照片流转：内存盘暂存 + WebDAV 上传黑群晖

> ⚠️ **先看这里：本章是"可选优化"，不是必经之路。**
> 这套内存盘暂存 + WebDAV 的设计，动机有两个：① 减少 eMMC 闪存写入损耗；② 适配黑群晖机械硬盘的休眠机制。
> **如果你只是想先跑起来：完全跳过本章的复杂设计**——定时抓拍写到手机自身存储的任意目录（比如 `/sdcard/timelapse/`），隔几天手动或脚本把照片拷走、别把存储占满就行。32G 的机器存几千张 1920 压缩图毫无压力。
> 暂存、内存盘、WebDAV 这些是在"长期无人值守"需求明确之后才值得上的进阶优化；新手一上来就照搬，只会平白增加出问题的环节。

> 设计目标：照片先落内存（快、省闪存、不伤害 eMMC），凑够 80MB 集中传一次；同时兼顾黑群晖机械硬盘的休眠机制——**每 30 秒写一张盘就不会睡，一次写 100 张反而对休眠友好**。

## 一、总体流水线

```text
timelapse_capture
        │ 每 30s 一张原图（约 2~3 MB）
        ▼
/dev/shm/capt_raw          ← 内存盘（tmpfs 256M，userinit.sh 挂载）
        │ capt_sync.py：等比缩放到长边 ≤1920（Lanczos，严禁旋转）
        ▼
/dev/shm/capt_batch        ← 压缩后的暂存区
        │ 触发条件（任一满足）：暂存 ≥ 80MB / 内存盘剩余 < 60MB / 兜底目录有存货
        ▼
WebDAV PUT → 黑群晖 https://nas.example.com:50443/godav/timelapse/YYYY-MM-DD/
        │
        └── 兜底：内存盘吃紧或上传失败时，溢出到 /opt/battery-gatus/capt_fallback（闪存）
```

三个角色一个都不能少：

| 目录 | 作用 | 丢了会怎样 |
| --- | --- | --- |
| `capt_raw` | 原图中转 | 采样数据，丢了无所谓 |
| `capt_batch` | 压缩后暂存 | 极小概率丢一次暂存，可接受 |
| `capt_fallback` | 闪存兜底 | 无论如何不能丢的最后一道防线 |

## 二、关键设计决策

### 1. 缩放：长边最大 1920，保持原比例，绝不旋转

横屏 → 1920×1080，竖屏 → 1080×1920，EXIF 方向信息**原样保留不做任何旋转**。相机横竖混拍时，任何"自作聪明"的旋转算法都会把一批照片搞乱。合成视频用 ffmpeg 时按帧实际尺寸处理即可。

### 2. 集中上传：为 NAS 硬盘休眠让路

黑群晖的 HDD 靠自身机制休眠，频繁的小写入会一直把它吵醒。暂存 + 集中上传（几十 MB 一次）让磁盘"睡 20 分钟 → 醒 1 分钟"，比"每 30 秒写一张"友好得多。**别顺手做"清理老库存"之类的适配**——老照片老办法，一行代码都不浪费。

### 3. WebDAV 递归建目录（HTTP 409 的坑）

黑群晖（SFTPGo）的 WebDAV 对 `MKCOL /a/b/c/` 会返回 **409 Conflict**（父目录不存在时拒绝）。`ensure_webdav_dir()` 的处理：先建日期目录，遇 409 就从根开始逐级 MKCOL。**上线前先用一个独立的测试脚本验证 WebDAV 连通性和建目录**，别把"测试上传"和"正式转存"混在一个文件里改——一次只解决一个问题。

测试：

```bash
# [Ubuntu Shell]#  最小连通性测试
echo "hello" | curl -i -k -u "dav_user:dav_password" -T - "https://nas.example.com:50443/godav/timelapse/test.txt"
# 201 = 成功；409 = 目录不存在（先逐级 MKCOL）；401 = 凭据错误
```

### 4. 优雅退出：SIGTERM 冲刷

Supervisor 停任务 / 定时关机（文档 05）前必须冲刷，否则一次丢掉全部暂存：

- `signal.signal(SIGTERM)` 触发收尾：处理完剩余原图 → 冲刷全部暂存和兜底
- 冲刷失败 → `spill_to_fallback(force_all=True)` 全部落盘保命
- Supervisor 配置里 `stopsignal=TERM`、`stopwaitsecs=10`

### 5. 上传失败冷却

失败后进入 60 秒重试冷却（`UPLOAD_RETRY_COOLDOWN`），防止 NAS 掉线时每 2 秒空转一轮重试风暴。

## 三、采集侧

采集端用的是 Android 端的 **IP Camera** 应用（<https://ip-cam.app/>，开源地址 <https://github.com/DigitallyRefined/android-ip-camera>），提供带 Basic Auth 的 HTTPS 快照接口。`timelapse_capture.py` 默认 30 秒抓一张（自签证书 → `ssl._create_unverified_context()`）；**6:00–8:00 与 15:00–19:00（重点拍摄时段，按自己作息自定义的时间段，与日出日落时间无关）自动加速到 10 秒一张**。连续失败 3 次 → `nsenter` 重启 Android 自救（60 秒冷却防重启风暴），快照先写 `.part` 临时文件再原子改名，避免半张图。

按天分目录由文件名时间戳推导（`date_folder_for`），`20261205_xxx.jpg → timelapse/2026-12-05/`。

![盒面挖孔露出摄像头](../assets/camera-hole.jpg)

## 四、成果速览

photo_viewer（8083 端口）直接浏览内存盘里的压缩图，随时在网页上翻最新帧确认拍摄状态；FileBrowser（8081）支持多选打包下载。

查看器是单文件 Python（仅用标准库 + PIL 生成缩略图），移动端和 PC 端自适应布局：手机上两列大图、PC 上多列网格；点击进入大图后支持左右滑动/方向键翻页，自动刷新每 10 秒检查新照片（按钮上显示倒计时，最长连跑 60 分钟自动停止，避免功耗失控），新照片入库不打断正在看的帧。

手机端：

![photo_viewer 手机端界面](../assets/photo-viewer-mobile.png)

PC 端：

![photo_viewer PC 端界面](../assets/photo-viewer-desktop.jpg)

### 合成视频

成片合成不在手机上做——照片传到 NAS 后，在 PC 端合成。两种方式：

**方式一：ffmpeg 一行命令（快速预览用）**

```bash
ffmpeg -framerate 30 -pattern_type glob -i "/path/to/photos/*.jpg" \
  -c:v libx264 -pix_fmt yuv420p -crf 18 timelapse.mp4
```

适合快速确认素材质量。缺点也明显：几千张照片每张都是一帧，静止时段（深夜、阴天）画面长时间不动，成片节奏拖沓。

Windows 下可直接用 [`scripts/timelapse_test.ps1`](../scripts/timelapse_test.ps1)（改开头两个路径即可）：自动生成 FFmpeg concat 清单，一次产出**两个版本**——普通全帧 30fps 版 + `mpdecimate` 去相似帧版，方便对比。`mpdecimate` 相当于"静止段抽稀"的轻量版：删掉相似帧后连续播放，节奏立刻变快，但无法做时间戳、首尾帧衔接和预分析这些精细控制。

**方式二：`scripts/make_change_timelapse_v13.py`（正式成片用）**

成片合成不在手机上做——照片传到 NAS 后，在 PC 端用 [`scripts/make_change_timelapse_v13.py`](../scripts/make_change_timelapse_v13.py) 一键合成。这是一个独立演进了 13 个版本的脚本，核心能力：

- **两阶段流水线**：先完整预分析（CSV 记录每张照片的变化判定），再驱动 FFmpeg 合成，跑几千张不白费；
- **静止段抽稀**（v13 新增）：连续无变化的照片每 K 张只输出 1 帧，画面变化（日出、云动、人车经过）的帧一律全保留，静止段首尾帧强制保留保证衔接；
- **画面时间戳**：从文件名解析拍摄时间，白字黑描边画在左上角，字号随分辨率自适应；
- **旋转/画布正确性**：`--width/--height` 表示最终输出画布，90/270° 旋转时中转画布自动转置，输出方向和真实场景一致（这个 bug 修了两版才彻底）；
- **混分辨率容错**：同一批照片混有不同分辨率/宽高比时自动对齐比较，单帧比较失败降级为"整体变化"继续跑。

合成示例（照片目录作为位置参数，输出目录放照片目录之外）：

```bash
python make_change_timelapse_v13.py /path/to/photos --output timelapse.mp4
# 完整参数见 --help（36 个参数均有中文注释）；默认 --static-stride 3 即静止段抽稀
```

## 本文档对应的配置文件

- `configs/scripts/capt_sync.py`（压缩、暂存、集中上传主程序）
- `configs/scripts/timelapse_capture.py`
- `configs/scripts/photo_viewer_8083.py`
- `configs/chroot/supervisor/conf.d/capt_sync.conf`、`timelapse_capture.conf`、`photo_viewer_8083.conf`
