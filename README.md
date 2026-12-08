# mi4c-timelapse-server

> 一台 2015 年的破屏小米 4c，零成本改造成 7×24 小时延时摄影服务器：
> 魔趣 Android 9 + Ubuntu 22.04 chroot + Supervisor + 魔改 Gatus + 高通 RTC 硬件闹钟定时开关机。
>
> **第一次来？不确定这是不是你想找的项目？先读 [FAQ](docs/06-faq.md)——10 个问题就能搞懂全貌。**

![窗边部署正面效果](assets/deploy-window.jpg)

> 手机装在京东快递盒做的外壳里，挂在窗边防盗网上，7×24 小时对准窗外自动拍摄。
> 起点：[《我有一部旧手机，为什么还要买昂贵的树莓派？》](https://so.long.thanks.fish/why-pi-when-i-have-an-old-phone/)

## 缘起

读到上面这篇博客后开始琢磨：手头正好有一台**屏幕右侧 5mm 触摸失灵**的小米 4c（32G），一直因为屏幕耗电和电池满充问题没敢长期插电使用。屏幕坏了反而是做无头服务器（Headless Server）的好机会——配置好 SSH 之后，日常使用基本不用再碰屏幕，偶尔重启按一下电源键就够了。

最终方案不是刷原生 Linux（这台机器没有主线适配，摄像头/基带全废），而是**保留 Android 作硬件驱动层，chroot 跑 Ubuntu 承载全部业务**：

| 需要什么 | 小米 4c 方案 | 树莓派 4 方案 |
| --- | --- | --- |
| 电脑 | 已有（闲置旧手机） | ¥880 起 |
| 摄像头 | 自带 1300 万 | Arducam ¥400+ |
| UPS | 自带电池天然就是 UPS | UPS HAT ¥130+ 电池 |
| 触摸屏 | 自带 | ¥250+ |
| 时钟 | RTC + 关机闹钟 | RTC HAT ¥80+ |
| 无线 | 自带 Wi-Fi | 另配 |

## 最终架构

```text
Android 9（魔趣，已 root，adb tcp:5555）
└── /data/local/userinit.sh          ← MoKee sysinit 开机脚本（init.d 机制）
    ├── 熄灭背光 / wake_lock 防休眠 / dumpsys deviceidle disable 关 Doze
    ├── iw dev wlan0 set power_save off（Wi-Fi 保持高性能）
    ├── 挂载 proc/sysfs/dev/dev/shm(256M tmpfs) → /data/local/ubuntu
    └── chroot 拉起 Ubuntu 22.04
        ├── sshd（SSH 直连 22 端口）
        └── /root/autostart.sh → supervisord（Web 面板 :9001）
            ├── timelapse_capture      每 30s 抓拍 IP Webcam 快照 → /dev/shm/capt_raw
            │                          （重点拍摄时段 6:00-8:00 / 15:00-19:00 提速到 10s）
            ├── capt_sync              长边压到 1920（不旋转）→ 暂存 80MB → WebDAV 传黑群晖
            ├── photo_viewer_8083      内存盘照片快速浏览
            ├── battery-gatus          电池功耗/温度/电量 → Gatus external endpoint
            ├── gatus (:8082)          魔改版监控（柱高=响应时间）
            ├── filebrowser (:8081)    文件管理
            ├── power_schedule         19:30 写 RTC 闹钟 → 关机；次日 05:45 硬件自唤醒
            └── warp / init-dns / supervisorctlupdate60s
```

## 成果：第一段延时成片

**朝东的窗户 · 清晨**（13 秒，30s/10s 间隔抓拍合成，1920×1440@30fps）：

https://github.com/user-attachments/assets/46cd07de-90a5-43d4-abbc-c0563672c04e

**西边朝南的窗户 · 傍晚**（20 秒）：

https://github.com/user-attachments/assets/9dab2879-e354-4f7c-b501-e8beb77fcaa1

> 视频托管在 GitHub 的 CDN（拖拽上传时生成），可内联播放；原始文件也保留在 `assets/` 目录里，供下载留档。

## 监控面板

魔改版 Gatus：柱高随响应时间变化，battery-* 是外挂心跳端点（1000ms = 1W / 1°C / 1%）：

![Gatus Dashboard](assets/gatus-dashboard.png)

- battery-power 曲线（0-3.5W）：能清晰看到定时关机归零和抓拍尖峰
- battery-percent 曲线（电量锯齿）：[02 文档](docs/02-power-and-powerbank.md)用它确诊了充电宝 33 秒休眠

![battery-power 7天曲线](assets/battery-power-7d.png)

## 实测数据一览

- 整机待机+定时拍照功耗约 **2.0~2.15W**（插座功率计实测），一天约 0.05 度电
- 倍思 PPMD20 移动电源：负载消失 **33 秒**即休眠断输出；"小电流模式"只能撑约 2 小时 —— 详见 [02-供电博弈](docs/02-power-and-powerbank.md)
- 关机后靠高通 `qpnp_rtc` 硬件闹钟唤醒，3 分钟周期开关机测试全通过，Supervisor 任务开机全自动恢复 —— 详见 [05-RTC 定时开关机](docs/05-rtc-auto-power.md)

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [docs/01-android-ubuntu-chroot.md](docs/01-android-ubuntu-chroot.md) | 系统底座：魔趣 9 + Ubuntu 22.04 chroot（3.10 内核踩坑）+ 开机自启 + 瘦身熄屏 |
| [docs/02-power-and-powerbank.md](docs/02-power-and-powerbank.md) | 供电博弈：充电 sysfs 开关、倍思充电宝 33 秒休眠坑与对策 |
| [docs/03-gatus-custom-build.md](docs/03-gatus-custom-build.md) | 监控魔改：为什么弃 Kuma、arm64 二进制获取、GitHub Actions 编译魔改版 |
| [docs/04-ramdisk-webdav-sync.md](docs/04-ramdisk-webdav-sync.md) | 照片流转：内存盘暂存、适配 NAS 硬盘休眠、WebDAV 优雅上传 |
| [docs/05-rtc-auto-power.md](docs/05-rtc-auto-power.md) | 夜间零功耗：高通 qpnp_rtc 定时开关机与防误关机设计 |
| [docs/06-faq.md](docs/06-faq.md) | **FAQ**：新手常见疑问 30+ 条（是什么/为什么/怎么选/怎么救），先读这个可以少走弯路 |

## 相关项目与同类讨论

- [warp-socks-pool](https://github.com/jamosnet/warp-socks-pool)：同一作者的另一个开源项目——本方案架构图里 `warp` 任务的独立完整版（Cloudflare WARP SOCKS5 出口池），可配合本方案的 chroot 环境使用。
- [Reddit r/selfhosted：《Raspberry Pi is too expensive, I self host on an old Android phone》](https://www.reddit.com/r/selfhosted/comments/1mb46qi/raspberry_pi_is_too_expensive_i_self_host_on_an/)：与本方案类似的思路讨论，评论区对**成本对比**和**旧手机电池长期浮充的鼓包/爆炸风险**有很充分的争论，正好对应本仓库 [02 文档](docs/02-power-and-powerbank.md)和 [FAQ 电池鼓包一条](docs/06-faq.md)的取舍。

## 仓库结构

```text
mi4c-timelapse-server/
├── README.md
├── assets/                            # 截图与延时成片
├── configs/
│   ├── android/userinit.sh            # Android 开机脚本（init.d）
│   ├── chroot/autostart.sh            # chroot 内自启 cron + supervisord
│   ├── chroot/supervisor/conf.d/      # 全部 Supervisor 任务配置（已脱敏）
│   ├── chroot/gatus/config.yaml       # Gatus 监控配置
│   └── scripts/                       # 手机端实际跑通的全部 Python 脚本
├── scripts/
│   └── make_change_timelapse_v13.py   # PC 端延时视频合成（预分析+静止段抽稀）
└── docs/                              # 5 篇分支文档
```

配置文件中的账号、密码、域名等均为示例值，使用前请替换为你自己环境中的真实信息。

## 硬件与软件版本

- 小米 4c（libra）：骁龙 808（2×A57 + 4×A53），3GB RAM，32G 存储，屏幕触摸部分失灵
- 系统：魔趣（MoKee）Android 9，已 root，SELinux Permissive，adb 已开启网络调试 5555
- chroot：ubuntu-base-22.04.5-base-arm64（为什么是 Ubuntu 22.04 见文档 01）
- 移动电源：倍思 PPMD20 20000mAh
- 外壳：京东快递纸盒 + 挂绳（盒面挖孔露出摄像头）

![盒内布局：手机 + 倍思充电宝 + 挂绳](assets/box-inside.jpg)

![外壳正面](assets/box-front.jpg)

![盒面挖孔露出摄像头](assets/camera-hole.jpg)

## 状态

- [x] chroot 系统底座 + Supervisor 全家桶
- [x] 延时采集 + 内存盘暂存上传 NAS
- [x] 电池功耗/温度监控（Gatus 心电图）
- [x] 定时关机 + RTC 硬件唤醒（19:30 关机 / 05:45 开机）
- [x] 首批延时成片合成
- [ ] 窗外整夜 + 次日白天连跑验证（充电宝夜间休眠问题观察中）

---

本项目由两个 AI 助手接力完成：

- **原始方案与实机调试**（chroot 底座、供电博弈、Gatus 魔改、RTC 定时开关机等全部踩坑过程）：在 Google AI Studio 中与 **Gemini** 对话完成；
- **本仓库**（经历整理成文、脚本脱敏归档、FAQ、素材处理）：在 **GLM-5.3-Flash**（智谱）辅助下完成。
