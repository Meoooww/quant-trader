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

## 全部开始

```bash
../.venv/bin/python scripts/okx_watch.py start
../.venv/bin/python scripts/cross_watch.py start
../.venv/bin/python scripts/daily_digest.py start
../.venv/bin/python scripts/ipo_watch.py start
../.venv/bin/python scripts/mac_notes.py start
../.venv/bin/python scripts/dashboards.py start
```
## 全部停止

```bash
../.venv/bin/python scripts/services.py stop-all
```