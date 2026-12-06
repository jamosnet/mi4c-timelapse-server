# 03 · 监控魔改：从 Uptime Kuma 到魔改 Gatus

> 3GB RAM 的机器上，监控工具本身也得是个轻量级选手；选完还得自己动手改源码，因为默认的图真的不够看。

## 一、为什么弃 Uptime Kuma

Uptime Kuma 是 Node.js 全家桶，在这台机器上明显偏重。换 **Gatus**：Go 单文件二进制 + SQLite，资源占用小一个量级，且天生支持 **external endpoint（外部心跳推送）**——正好用来承接电池数据。

## 二、arm64 二进制怎么搞

Gatus 官方 GitHub Releases **不提供预编译二进制**。三条路：

1. **直接从官方多架构容器镜像里"生掏"**（最快，2 条命令）：
   ```bash
   # 在任意有 crane 的机器上（比如美国 VPS，国内网络下载 ghcr 会很慢）
   crane export --platform linux/arm64 ghcr.io/twin/gatus:latest - | tar -xvf - gatus -C /tmp
   # 得到官方编译好的纯静态单文件 /tmp/gatus，adb push 到手机
   ```
2. **GitHub Actions 在线编译**：不需要 fork 仓库，在自己的任意仓库里建 `.github/workflows/patch-build.yml`，checkout TwiN/gatus 源码 + 打补丁 + `go build` 即可（魔改版走这条路，现成的工作流见 [`patches/gatus-patch-build.yml`](../patches/gatus-patch-build.yml)）。
3. 自己装 Go 交叉编译（最慢，不推荐）。

## 三、电池监控：external endpoint 心跳

Gatus 的 external endpoint 可以接收外部推送并画历史曲线。关键技巧：**数值映射成 Go Duration**，`1000ms = 1W`、`1000ms = 1°C`，直接复用响应时间坐标系：

```yaml
# configs/chroot/gatus/config.yaml（节选）
external-endpoints:
  - name: battery-power
    group: android
    token: "CHANGE_ME_POWER_TOKEN"
    heartbeat:
      interval: 1m
  - name: battery-temperature
    group: android
    token: "CHANGE_ME_TEMP_TOKEN"
    heartbeat:
      interval: 1m
  - name: battery-percent
    group: android
    token: "CHANGE_ME_PERCENT_TOKEN"
    heartbeat:
      interval: 1m
```

`configs/scripts/battery_gatus.py` 每 10 秒读一次 sysfs，把功耗/温度/电量推给 Gatus。这张图后来成了整个供电调试的"心电图仪"（文档 02 的 33 秒休眠就是靠它确诊的）。

## 四、魔改 1：状态条等高 → 柱高=响应时间

Gatus 首页的绿色状态条**全部等高**，只表达成功/失败，不表达快慢。观察源码（`web/app/src/components/EndpointCard.vue`）后魔改：让柱高随响应时间变化，一眼看出抖动。battery-percent / battery-temperature 是恒定值（100000ms）所以等高满格，battery-power 的柱高起伏就是实时功耗：

![魔改后：柱高随数值变化](../assets/gatus-dashboard.png)

## 五、魔改 2：折线图粒度从小时级到 1 分钟

24 小时折线图默认只有 24 个点（按小时聚合），对于排查"33 秒休眠"这种秒级事件完全不够。改动涉及：

- `web/app/src/components/ResponseTimeChart.vue`（折线图组件）
- `web/app/src/views/EndpointDetails.vue`（给折线图传参）
- `storage/common.go` / `storage/config.go`（后端聚合查询，把小时桶改成分钟桶）

目标：24h 图 = 24×60 个点，1h 图 = 60 个点。

当前 7 天折线仍是小时粒度（下图，battery-power 的 0-3.5W 功耗曲线），分钟粒度改造后"33 秒休眠"这类秒级事件将直接可见：

![battery-power 7天曲线（小时粒度）](../assets/battery-power-7d.png)

## 六、魔改版编译与数据迁移的坑

- 用 GitHub Actions 编译魔改版替换二进制后，**旧的监控记录没了**：新程序启动后只有新数据。原因是存储路径/SQLite 结构变化导致历史库没有接上。如果在意历史数据，替换时保留原 `data.db` 并确认新版 storage 的 schema 兼容。
- 迭代多版时给二进制留编号（`gatus-1` / `gatus-2`），方便回滚。

## 七、本机监控面板全家福

| 服务 | 端口 | 用途 |
| --- | --- | --- |
| gatus | 8082 | 监控面板（魔改版） |
| filebrowser | 8081 | 文件管理（支持多选打包下载 zip） |
| supervisor Web | 9001 | 全部任务一键启停 |
| photo_viewer | 8083 | 内存盘照片浏览 |

## 本文档对应的配置文件

- `configs/chroot/gatus/config.yaml`
- `configs/scripts/battery_gatus.py`
- `configs/chroot/supervisor/conf.d/gatus.conf`、`battery-gatus.conf`

> 魔改的完整载体是 [`patches/gatus-patch-build.yml`](../patches/gatus-patch-build.yml)：一个 GitHub Actions 工作流，用 Python 对 `EndpointCard.vue` 做 3 处带 assert 校验的精确替换（这就是魔改 1 的全部源码改动），然后编译 arm64 单文件。Go 侧源码**零修改**——历史持久化只是 config.yaml 的 3 行 storage 配置（见上文）。复制到任意个人仓库的 `.github/workflows/` 下手动触发即可复现。
