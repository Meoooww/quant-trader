# quant-trader

在本目录运行，使用父目录已有 Python 环境。

## 本机配置

本机配置统一放在 `configs/local/`，按用途保留四个文件：

| 文件 | 内容 |
| --- | --- |
| `setting.toml` | 策略参数、资金、风险阈值和通知开关/保留期 |
| `ipo.toml` | IPO一（港股 IPO 估值与盯盘）、IPO二（发行供给与孖展历史）及每日通知的 IPO 日历配置 |
| `daily-digest.toml` | 每日行情通知名单、时间、重点标记和小数位；独立的“mac备忘录”目标、时间和过期秒数写在 `[mac_notes]` |
| `api.toml` | Binance/OKX 凭据、Pushover 通道、行情密钥、OpenD 主机/端口、[全局网络代理](docs/runbooks/网络代理.md) |

初次安装可从 `configs/examples/` 复制同名模板；不要覆盖已有配置：

```bash
mkdir -p configs/local
cp -n configs/examples/*.toml configs/local/
chmod 600 configs/local/*.toml
```

`--config` 为每日通知和 mac备忘录指定 `daily-digest.toml`，为 IPO一、IPO二指定 `ipo.toml`；每日通知的 IPO 日历也从同目录 `ipo.toml` 读取。通知开关/保留期固定从同目录 `setting.toml` 读取，外部接入从 `api.toml` 读取。mac备忘录的手机过期时间单独取 `[mac_notes].retention_seconds`。凭据不写入用户设定，所有本机文件均被 Git 忽略。

当前旧后台进程仍读取旧路径，切换暂被 launchd 的 `141: Reentrancy avoided` 阻塞。新配置与源码已准备好，旧 TOML 仅在全部原进程安全重启后清理。在能正常访问用户 launchd 的终端执行：

```bash
../.venv/bin/python .runtime-backups/config-three-20261212-090338/deploy.py --apply
```

该脚本保留已安装服务的合约、原结束时间和账户，先核验配置未变化，再逐个重启；全部成功后移除根目录旧 `setting.toml` 与多余的本机 TOML。旧单文件迁移脚本已停用。 脚本记录已完成服务，支持中断后续跑；重新加载失败时尝试用相同参数临时恢复工作进程，保留旧配置。临时进程尚无 launchd 托管，仍需在正常终端重跑以完成切换。

## 服务与看板

```bash
../.venv/bin/python scripts/okx_watch.py status
../.venv/bin/python scripts/cross_watch.py status
../.venv/bin/python scripts/daily_digest.py status
../.venv/bin/python scripts/ipo_watch.py status
../.venv/bin/python scripts/mac_notes.py status
../.venv/bin/python scripts/dashboards.py status
```

入口共用 `monitoring/services.py`，支持 `plan/install/start/restart/status/stop`；总停止入口为 `scripts/services.py stop-all`。重启沿用已安装的合约和结束时间。启动及交易操作见[期现](docs/runbooks/期现套利.md)、[跨平台](docs/runbooks/跨平台套利.md)、[每日通知](docs/runbooks/每日通知.md)、[IPO](docs/runbooks/港股IPO.md)、[mac备忘录](docs/runbooks/mac备忘录.md)手册。


期现、跨平台、每日通知分别使用本机端口 18765、18766、18777，共用 HTTP 服务、表格及盈亏组件。保留当前扫描、敞口处置和成交明细。页面导航提供独立策略历史 `/performance`；接口 `/api/strategies` 列出策略身份，`/api/performance?strategy=策略/环境/实例` 查询盈亏及权益历史，可用毫秒时间戳 `start`、`end` 限定范围。未分配本金的策略只展示盈亏，不虚构权益。

共享实现包括 `settings.py`（配置）、`storage.py`（事务、锁与原子写入）、`notifications/jobs.py`（通知任务生命周期）和 `monitoring/`（后台管理、历史、页面）。逐股 PE/PS、同行估值与 A/H 折价能力全部保留。

## 全部停止

../.venv/bin/python scripts/services.py stop-all