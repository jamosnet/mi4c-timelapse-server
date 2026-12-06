# 05 · 夜间零功耗：高通 qpnp_rtc 定时开关机

> 场景：手机挂在窗外拍延时，夜里全黑拍不到东西——关机最省电。但普通手机"彻底关机后怎么自己开机"是个大问题，这台 2015 年的小米 4c 给出了完美答案：**高通 PMIC 的关机闹钟（poweron_alarm）**。

## 一、结论先行

- 小米 4c（骁龙 808，内核 3.10）**支持关机闹钟**：关机后 RTC 独立供电，到点硬件级唤醒，完全不依赖任何软件存活。
- 实测闭环：写闹钟 → `reboot -p` 关机 → 3 分钟后自动开机 → chroot/sshd/supervisord/全部抓拍任务自动恢复，全程零人工。
- 门槛只有一个：**写 RTC 闹钟必须在"关机前确认写成功"，否则手机可能一睡不醒。**

## 二、原理

高通平台（qpnp_rtc）的关机闹钟由 PMIC 独立供电维持，开关流程：

1. `echo Y > /sys/module/qpnp_rtc/parameters/poweron_alarm` 开启关机闹钟功能
2. 向 `/dev/rtc0` 写入唤醒时间（`RTC_WKALM_SET` 或 `RTC_ALM_SET` + `RTC_AIE_ON`）
3. `reboot -p` 正常关机
4. 到点 PMIC 硬件拉电开机，从头走 Android 启动 → init.d → chroot → supervisor，全套自动恢复

**坑：时区。** 系统 `date` 显示 CST（北京时间），而 RTC 芯片走 UTC。直接把"明早 05:45 的本地时间"塞进闹钟必然错 8 小时。解法不是换算时区，而是**算差值**：读出 RTC 当前时间，换算成 epoch，加上"距目标还有多少秒"再写回——彻底免疫系统时区与硬件 UTC 的偏差。

## 三、aarch64 上的 ioctl

Python 的 `fcntl.ioctl` 需要自己拼请求码。以下常量是 **aarch64 (ARM64)** 架构下的正确取值（x86 的值不一样，别抄错）：

```python
RTC_RD_TIME   = 0x80247009
RTC_ALM_SET   = 0x40247007
RTC_ALM_READ  = 0x80247008
RTC_AIE_ON    = 0x00007001
RTC_WKALM_SET = 0x4028700f   # wakeup alarm（支持 enabled 标志位，可读回校验）
RTC_WKALM_RD  = 0x80287010
```

注意魔趣 Android 9 的 `/dev` 下**没有** `/dev/alarm`（一些老教程会提到），直接 `os.open("/dev/rtc0", os.O_RDWR)` 配上面的常量即可。

## 四、power_schedule.py：四重保险

完整实现在 `configs/scripts/power_schedule.py`，作为 Supervisor 任务常驻，环境变量控制时间：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SHUTDOWN_TIME` | 19:30 | 每晚关机时间 |
| `WAKEUP_TIME` | 05:45 | 次日开机时间（比日出早 15 分钟） |
| `TRIGGER_WINDOW_MINUTES` | 10 | 触发窗口（见保险 4） |
| `MIN_UPTIME_SECONDS` | 120 | 最小开机时长（见保险 4） |
| `STOP_PROGRAMS` | 抓拍/转存服务列表 | 关机前优雅停止的服务，**先停拍、再停传** |

### 保险 1：时区自校准闹钟
用 RTC 当前读数 + delta 秒数写闹钟（见上文），`calendar.timegm` 处理 UTC epoch，不碰任何时区假设。

### 保险 2：先写闹钟并读回校验，失败就拒绝关机
`RTC_WKALM_SET` 写入后立即 `RTC_WKALM_RD` 读回，`enabled != 1` 直接报错中止——**绝不让手机一睡不醒**。老内核不支持 WKALM 时回退 `RTC_ALM_SET` + `RTC_AIE_ON` + `RTC_ALM_READ` 校验。

### 保险 3：优雅收尾再断电
关机前依次 `supervisorctl stop` 停掉抓拍和 capt_sync（顺序：`supervisorctlupdate60s, timelapse_capture, capt_sync`——先停拍再停传，触发内存盘照片全部冲刷上传/落盘兜底），然后 `os.sync()` → `nsenter -t 1 -m -- /system/bin/reboot -p`。

### 保险 4：防"半夜手动开机被秒关"
只会在 `19:30 ~ 19:40` 窗口触发，且要求本次开机运行时长超过 120 秒。半夜想手动开机取文件，不会被脚本反手关回去。

## 五、Supervisor 接入

`configs/chroot/supervisor/conf.d/power_schedule.conf`：

```ini
[program:power_schedule]
command=/usr/bin/python3 /opt/battery-gatus/power_schedule.py
directory=/opt/battery-gatus
environment=PYTHONUNBUFFERED="1",SHUTDOWN_TIME="19:30",WAKEUP_TIME="05:45",STOP_PROGRAMS="supervisorctlupdate60s,timelapse_capture,capt_sync"
autostart=true
autorestart=true
stopsignal=TERM
stopwaitsecs=10
priority=800
```

好处：正常外出拍摄时在 9001 面板保持它 RUNNING；哪天想通宵调试不想半夜自动关机，**面板上点一下 Stop 就取消了**。

## 六、4 分钟全流程测试法

不用真等晚上：

1. 临时把参数改成 `SHUTDOWN_TIME="当前+2分钟", WAKEUP_TIME="当前+6分钟", TRIGGER_WINDOW_MINUTES="2"`（确保开机窗口和关机窗口错开，不会二次触发）
2. `supervisorctl update`，等它自动：写闹钟 → 停服务 → 冲刷照片 → 关机 → 到点开机 → 全套任务恢复
3. 确认成功后改回 `19:30` / `05:45` 再 `supervisorctl update`

注意刚开机不足 120 秒不会触发（保险 4），测试前确认 `uptime` 已超过 2 分钟。

**真实运行日志**（`/opt/apps/logs/power_schedule.out.log`，2026-12-07 晚的一轮完整周期，`……` 处省略了与主线无关的服务行）：

```text
2026-12-07 14:47:16,558 [INFO] 定时开关机守护启动：关机=19:30，次日开机=05:45
2026-12-07 19:30:07,690 [INFO] 硬件开机闹钟设定成功：36892 秒后唤醒 (RTC UTC 2026-12-07 21:44:59)
2026-12-07 19:30:07,691 [INFO] 正在优雅停止 Supervisor 服务: supervisorctlupdate60s ...
supervisorctlupdate60s: stopped
2026-12-07 19:30:08,392 [INFO] 正在优雅停止 Supervisor 服务: timelapse_capture ...
timelapse_capture: stopped
……
2026-12-07 19:30:17,761 [INFO] 正在优雅停止 Supervisor 服务: capt_sync ...
capt_sync: stopped
2026-12-07 19:30:21,599 [WARNING] 所有数据已安全收尾，即将执行 Android 关机 (计划明早 2026-12-08 05:45 开机)...
2026-12-07 19:30:21,684 [INFO] 收到停止信号 (15)，退出定时开关机守护。
2026-12-07 20:24:43,039 [INFO] 定时开关机守护启动：关机=19:30，次日开机=05:45   ← 重启后守护被 supervisord 自动拉起
```

要点核对：19:30:07 写入 RTC 闹钟（36892 秒 ≈ 10.25 小时后，正好落在次日 05:45），随后先停抓拍再停传输（触发内存盘冲刷），9 秒后确认安全收尾、执行关机；重启后 `supervisord` 自动拉起守护，开始新一轮值守。

## 七、遗留风险

- **夜间关机后充电宝休眠**：关机 = 负载消失 = 倍思 33 秒后休眠，次日开机时 USB 供电可能叫不醒它。观察一晚 Gatus 曲线再决定上墙插还是脉冲防休眠插头（详见文档 02）。
- 关机期间 WebDAV/监控面板当然全部离线，这是纯断电方案的固有代价——换来的是夜间整机接近 0W。

## 本文档对应的配置文件

- `configs/scripts/power_schedule.py`
- `configs/chroot/supervisor/conf.d/power_schedule.conf`
