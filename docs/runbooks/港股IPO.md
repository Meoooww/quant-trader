# 港股 IPO

### 配置

使用 [configs/local/ipo-hk.toml](../../configs/local/ipo-hk.toml)，完整模板见 [configs/examples/ipo-hk.toml](../../configs/examples/ipo-hk.toml)。Cibo 公开接口无需注册或密钥；推送复用 `configs/local/notifications.toml` 的 Pushover 通道。

`[watch]` 中设置 `enabled = true`，`send_time` 为每日推送时间，默认北京时间 `11:00`。`codes = []` 自动发现未来 31 天内预计上市的港股，逐只读取招股期，只评估尚未截止的事项；也可指定 `codes = ["06800"]`。运行中自动重读配置，已入队的当日消息不因改配置重发。

现有资金、手续费、融资参数继续使用；每只新股的估值同行需人工选定。例如下面只是填写格式，并非晶存科技的估值建议：

```toml
[stocks."06800"]
methods = ["pe", "ps"]
pe_range = [10.0, 15.0]
ps_range = [2.0, 3.0]
risk_reviewed = false
```

- **PE**：填写 `pe_range`，或用 `pe_peers = ["HK.五位代码"]` 指定同行，经本机 OpenD 读取静态 PE。默认取 Cibo 最新完整年度归母净利润，不把半年利润作为全年。
- **PS**：填写人工选定的 `ps_range`，使用同年度收入；PE、PS 可并列计算。
- **A+H**：填写 `methods = ["ah"]`、`a_symbol = "SH.六位代码"`，并提供 `ah_discount_range`，或 `ah_peers = [{a = "SH.六位代码", h = "HK.五位代码"}]`。A/H 价格通过 OpenD 查询，需启动 OpenD 并具备行情权限。
- **币种**：财报与 A 股金额自动按 Yahoo 汇率转换为港元；也可填写 `hkd_per_cny` 和带时区的 `fx_as_of`。报价超过 `quote_max_age_hours`（默认 120 小时）不参与估值。
- **分配假设**：默认初始公配、甲乙各半、乙组需求为甲组 3.5 倍。可按个股覆盖 `a_share_ratio`、`b_to_a_demand_ratio`；填写 `reallocated_shares` 时必须同时填写 `allocation_note`，说明招股书依据或人工情景，不自动推测未来调拨。
- **未补估值**：仍可取数和计算平均获配率，一手净利润显示“待配置估值同行”。`risk_reviewed` 仅记录人工复查状态，不代表保证盈利。

### 启动

先开启本机代理（端口 `7890`），再在终端执行：

```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader
../.venv/bin/python scripts/ipo_watch.py start
../.venv/bin/python scripts/ipo_watch.py status
../.venv/bin/python scripts/ipo_watch.py stop
```


### 验证

立即取数并发送一次（每次调用均是新的手动推送，不占用每日定时名额）：

```bash
PYTHONPATH=src ../.venv/bin/python -m quant_trader ipo-watch send --wait 30
```


### 记录与排障

| 位置 | 内容 |
| --- | --- |
| `var/services/ipo-watch/main/evaluations.sqlite3` | 原始响应、规则版本、所用配置、计算输入、各估值方法与利润、异常原因；原始数据保留 7 天，定时及手动发送的评估摘要长期保留 |
| `var/services/ipo-watch/main/status.json` | 调度心跳及最近状态 |
| `var/services/notifications/ipo-watch/notifications.sqlite3` | 推送原文、分段及投递状态；与普通每日通知隔离 |
| `var/logs/ipo-watch.stdout.log`、`ipo-watch.stderr.log`、`runtime.log` | 启停和异常日志 |

用 `PYTHONPATH=src ../.venv/bin/python -m quant_trader ipo-watch export --report-id 编号 --output /tmp/ipo-report.json` 导出评估及尚在保留期的原始响应；也可在 `preview` 时直接加 `--output /tmp/ipo-report.json`。

孖展超过 `margin_max_age_hours`（默认 24 小时）会显示待补数据，不使用 Cibo 的另一个模型预测替代。Cibo 429/连接错误有有限重试，持续失败会留档并等待下一轮。推送 `accepted` 只表示 Pushover 已接受；发送超时可能发生服务已收到但回执丢失，沿用现有通知队列的重试机制，不能保证设备端严格只收到一次。

本功能只评估和提醒，不申购、不卖出。`markets` 可加入 `US`、`CN`，共用采集与评估记录；目前分别复用 OpenD 美股近期名单、东方财富 A 股日历，缺少对应市场规则时记录“待导入本市场规则”，不套用港股公式，也不混入“港股IPO”推送。
