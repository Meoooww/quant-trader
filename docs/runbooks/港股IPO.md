# 港股 IPO

### 配置

使用 [configs/local/ipo-hk.toml](../../configs/local/ipo-hk.toml)，完整模板见 [configs/examples/ipo-hk.toml](../../configs/examples/ipo-hk.toml)。Cibo 公开接口无需注册或密钥；推送复用 `configs/local/notifications.toml` 的 Pushover 通道。

`[watch]` 中设置 `enabled = true`，`send_time` 为每日推送时间，默认北京时间 `11:00`。`codes = []` 自动发现未来 31 天内预计上市的港股，逐只读取招股期，只评估尚未截止的事项；也可指定 `codes = ["06800"]`。运行中自动重读配置，已入队的当日消息不因改配置重发。

现有资金、手续费、融资参数继续使用。在主配置的第一个 TOML 表之前设置：

```toml
valuation_config = "settings/hk-ipo.toml"
```

路径相对主配置文件解析，因此本机读取 [configs/local/settings/hk-ipo.toml](../../configs/local/settings/hk-ipo.toml)。模板见 [configs/examples/settings/hk-ipo.toml](../../configs/examples/settings/hk-ipo.toml)：

```toml
pe = 12.0
ps = 1.0
```

所有港股 IPO 统一使用这两个倍数，不再逐股选择 PE/PS 同行。当前取值是固定试算假设：PE 12 倍对应约 8.33% 的盈利收益率，PS 1 倍对应市值等于全年收入；不是实时市场平均值，也不代表每家公司的合理估值。两个文件每轮自动重读，已入队的当日消息不重发。

- **PE**：最新完整年度归母净利润（折港元）÷发行后总股数×统一 PE，得到参考卖出价。亏损、零利润或缺少数据时不计算 PE，不把半年利润直接当全年。
- **PS**：同年度收入（折港元）÷发行后总股数×统一 PS，得到参考卖出价。PE、PS 独立展示，不取平均；PE 无法计算不影响数据完整的 PS。
- **一手净利润**：分别用 PE、PS 参考卖出价计算，减买卖费用、申购手续费和融资利息；现金与融资分别展示。
- **统一取值优先**：启用 `valuation_config` 后，所有港股统一按非 A+H 的 PE、PS 两种方法计算，个股的 `methods`、`pe_range`、`ps_range`、`pe_peers` 不覆盖统一设置。个股财务年度、分配、汇率与风险复查配置仍有效。
- **币种**：财报金额自动按 Yahoo 汇率转换为港元；也可在个股配置填写 `hkd_per_cny` 和带时区的 `fx_as_of`。行情或汇率超过 `quote_max_age_hours`（默认 120 小时）不参与估值。
- **分配假设**：默认初始公配、甲乙各半、乙组需求为甲组 3.5 倍。可按个股覆盖 `a_share_ratio`、`b_to_a_demand_ratio`；填写 `reallocated_shares` 时必须同时填写 `allocation_note`，说明招股书依据或人工情景，不自动推测未来调拨。
- **缺失数据**：财报、发行股数或汇率不足时显示待补数据，原因保存在评估记录中。统一配置文件缺失或倍数非正数时报错，不悄悄使用旧值。`risk_reviewed` 仅记录人工复查状态，不代表保证盈利。

兼容未启用 `valuation_config` 的旧配置：逐股填写 `[stocks."五位代码"]` 的 `methods`，以及 `pe_range` / `pe_peers`、`ps_range`；未填写时显示“待配置估值同行”。A+H 使用 `methods = ["ah"]`、`a_symbol` 以及 `ah_discount_range` 或 `ah_peers`，行情由 OpenD 获取。完整字段见主配置模板。

### 通知格式

消息开头展示实际读取的统一倍数及估值口径，随后每只股票按实际数据生成三行。下面均为占位符：

```text
PE = {配置pe}，PS = {配置ps}
（一手净利润采用非A+H估值，PE、PS为预设值）

{大票/中票/小票}：HK-{公司名称}（{申购截止日期MM-DD}截止）
甲组平均中签概率：{计算结果}
一手净利润：{PE、PS各自的现金/融资计算结果，港元}
```

公司名称、大小票分类、截止日期和计算结果均动态生成，不使用固定公司或示例日期。截止日取招股截止日期，不取上市日；缺少日期则显示“截止日期待确认”。第二行沿用通知名称，实际口径为甲组平均获配率，不是个人至少中一手的概率。固定倍数产生单点利润，不重复显示相同上下限。详细日程、所用统一倍数、风险复查状态及异常原因保存在评估记录中。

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
