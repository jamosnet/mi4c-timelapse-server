# 02 · 供电博弈：充电开关、功耗实测与倍思充电宝的 33 秒休眠坑

> 这是整个项目里最"物理"的一章：软件写不出来，全靠功率计、电量曲线和一次次插拔试出来的。

## 一、高通电池 sysfs：所有控制的入口

小米 4c 的电池控制全在 `/sys/class/power_supply/battery/` 下：

| 节点 | 含义 |
| --- | --- |
| `capacity` | 电量百分比 |
| `status` | Charging / Discharging / Not charging |
| `voltage_now` / `current_now` | 电压（µV）/ 电流（µA，负值=放电） |
| `charging_enabled` | **充电开关，echo 0/1 直接生效** |
| `constant_charge_current_max` | 最大充电电流（µA） |
| `temp` | 电池温度（0.1°C） |

一行命令看全状态：

```bash
# [Ubuntu Shell]#
python3 -c "
p='/sys/class/power_supply/battery/'
r=lambda f: open(p+f).read().strip()
v=int(r('voltage_now'))/1e6
c=int(r('current_now'))/1e3
print(f'状态:{r(\"status\")}  电量:{r(\"capacity\")}%  充电开关:{r(\"charging_enabled\")}  功率:{v*abs(c)/1000:.2f}W')
"
```

**ACC（Advanced Charging Controller）在这台机器上不必装**——直接写 sysfs 就够用，一个 30 秒轮询的 shell 循环（见 `configs/android/userinit.sh`）就是最朴素的 ACC。

## 二、功耗实测

插座功率计量实测（熄屏、Wi-Fi 开、定时拍照运行中）：

| 场景 | 输入功率 |
| --- | --- |
| 待机 + 定时抓拍 | **2.0 ~ 2.15 W** |
| `echo 0 > charging_enabled` 后 | 约 0 W（不充电，纯电池供电待机） |

一天约 0.05 度电，比树莓派全套（板+UPS HAT+散热）省到姥姥家了。

## 三、倍思 PPMD20 移动电源：三次翻车实录

这是全项目最有价值的一段踩坑。接上 20000mAh 的倍思 PPMD20 之后，发现**手机电量从 100% 一路耗到关机，充电宝还剩 86%**——它在需要充电的时候根本没有输出。

### 翻车 1：负载消失 33 秒即休眠

用 Gatus 的电池电量曲线（详见文档 03 的监控魔改）把每次电量变化记录下来，画出来就是一张"充电宝饿死心电图"：

![battery-percent 7天曲线：电量锯齿](assets/battery-percent-7d.png)

- 手机把充电区间限到 40%~60% → 到 60% 停充 → **负载电流消失约 33 秒后，充电宝判定"没人了"，自动休眠断输出**
- 手机电量掉回充电区间后想充电？输出已经断了，充不上了

### 翻车 2：重启手机不能重新激活充电

直觉方案：检测到"该充但没充"就 `reboot` 激活。**实测无效**——重启前后充电宝都不恢复输出。

### 翻车 3：长按电源键的"小电流模式"只能撑 2 小时

倍思官方的小电流常供电模式（数显最后一位转圈），实测只能维持约 2 小时，撑不过一天，且和手机充电策略叠加后行为不可预测。

【截图占位：小电流模式转圈数显照片】

数显实拍（22.5W 款，屏显电量）：

https://github.com/user-attachments/assets/83594503-243d-451d-8854-6e3fe90f53eb

### 最终方案：让负载永不消失

逻辑反转——**不是想办法唤醒充电宝，而是不让它睡**：

1. 取消充电上限策略，`charging_enabled` 永远为 1（`userinit.sh` 里的轮询循环改成始终 `echo 1`）
2. 手机满电后仍有很小的涓流维护电流，负载不归零 → 充电宝不进入 33 秒休眠判定
3. 代价：电池长期满电浮充。3.10 老内核不支持旁路供电（idle mode），这是当前硬件下的取舍——定期用手摸后盖监控温度，鼓包风险自担；也可以接受"40%~60% 区间 + 墙插"的替代组合

> 备选方案：市面上有"USB 脉冲防休眠小插头"（模拟负载脉冲），插在充电宝上可保输出不断，适合坚持限充区间的场景。

## 四、夜间关机与充电宝的相互作用（待验证）

配合文档 05 的定时开关机：手机 19:30 关机后负载完全消失，充电宝大概率也会休眠。**次日 05:45 RTC 闹钟唤醒时，如果 USB-A 口叫不醒睡死的充电宝，白天就只剩手机内置电池**。

应对：

- 窗外部署前先完整试跑"一整夜 + 次日白天"，用 Gatus 观察充电宝是否正常续电
- 不行就拉墙插延长线，或加 USB 脉冲防休眠小插头

## 五、摄像头 App 的功耗取舍

采集端用的是 Android 端 IP Webcam 类应用（HTTPS 快照接口，Basic Auth）：

- `recording_mode=off`（按需取帧）：待机功耗约 0.1~0.2W，**但单次快照对焦明显差于常开模式**
- `recording_mode=always_on`：画面更清晰，功耗更高
- `night_mode=on` 实测快照返回 no frame，只能关掉
- 手动曝光/ISO 不可用（`manual=false`），这是 App 层的限制

**这是"省电"和"画质"之间的硬取舍，正式拍摄前务必先确认 off 模式的成片焦点可接受。**

## 本文档对应的配置文件

- `configs/android/userinit.sh`（充电轮询循环）
- `configs/scripts/battery_gatus.py`（功耗/温度/电量采样与上报）
- `configs/chroot/supervisor/conf.d/timelapse_capture.conf`（采集参数）
