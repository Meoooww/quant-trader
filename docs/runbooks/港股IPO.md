# 港股 IPO

### 配置

使用 [ipo.toml](../../configs/local/ipo.toml)，模板见 [configs/examples/ipo.toml](../../configs/examples/ipo.toml)。配置段标注为“IPO一”；通知开关/保留期仍从同目录 `setting.toml` 读取。Cibo 公开接口无需注册或密钥；推送凭据位于同目录 `api.toml` 的 `[pushover]`，Cibo 和推送统一使用该文件的全局代理配置 `[network].proxy`。

`[ipo.watch]` 中设置 `enabled = true`，`send_time` 为每日推送时间，默认北京时间 `11:00`。`codes = []` 自动发现未来 31 天内预计上市的港股，逐只读取招股期，只评估尚未截止的事项；也可指定 `codes = ["06800"]`。运行中自动重读配置，已入队的当日消息不因改配置重发。

资金、手续费、融资参数位于 `[ipo.account]`、`[ipo.fees]`、`[ipo.financing]`。同行筛选规则位于同一文件：

```toml
[ipo.valuation]
mode = "peer_median"
peer_count = 10
cap_ratio = 2.0
min_peers = 3
```

### 同规模同行估值

链条为：新股行业 → 同行业港股 → 市值相近的最多 10 家 → 分别取有效 PE、PS 中位数 → 新股参考估值。行业优先使用富途个股 `INDUSTRY` 归属；缺失时用 Cibo 招股资料的 `industry_zh` / `industry` 名称精确匹配富途行业目录。不使用概念板块、热度榜或模糊匹配；无法唯一匹配时记录原因，不自动猜测。

- **规模筛选**：新股发行市值为招股价（未定价用上限）×发行后总股数；同行使用富途快照总市值。先排除停牌、未上市、过期或无效行情，再限制同行市值在新股的 `1/cap_ratio` 至 `cap_ratio` 倍内，按 `max(同行市值/新股市值, 新股市值/同行市值)` 从小到大取最多 `peer_count` 家。默认范围为 0.5～2 倍，不为凑够 10 家扩大范围；并列时按代码排序。
- **有效倍数**：PE、PS 使用同一组规模样本，各自排除非正数及缺失值。有效样本不足 `min_peers` 家时仅该项显示 `None`，不用规模更远的公司补位。PE 使用快照 `pe_ttm_ratio`，PS 使用板块估值列表并读取全部分页；不使用预测倍数或平台板块均值。
- **参考价格**：最新完整年度归母净利润或收入（折港元）÷发行后总股数×对应同行中位数。PE、PS 独立展示，不取平均；亏损、零利润或缺少利润时不计算 PE，不影响数据完整的 PS。
- **财务口径**：同行使用 TTM 倍数，新股仍使用最新完整年度财报，属于不同期间的参考估值，不能解释为严格同期间比较。财报期间和估值来源留在详细记录中；不把半年利润直接当全年。
- **一手净利润**：分别用 PE、PS 参考卖出价计算，减买卖费用、申购手续费和融资利息；现金与融资分别展示。
- **缺失数据**：缺行业、同行不足、财报、股数、汇率或接口异常时，受影响项显示 `None`，具体原因保存在评估记录中；中位数模式不回退固定 PE、PS。
- **币种与时效**：财报金额按 Yahoo 汇率转为港元，也可逐股填写 `hkd_per_cny` 和带时区的 `fx_as_of`。行情或汇率超过 `quote_max_age_hours`（默认 120 小时）不参与估值。
- **分配假设**：默认初始公配、甲乙各半、乙组需求为甲组 3.5 倍；可逐股覆盖 `a_share_ratio`、`b_to_a_demand_ratio`。填写 `reallocated_shares` 时必须同时填写招股书依据或人工情景 `allocation_note`，不自动推测未来调拨。
- **配置与记录**：每轮重读配置，已入队的当日消息不因改配置重发。全局中位数模式优先于个股的 `methods`、固定区间和人工同行；财务、分配、汇率与风险复查仍逐股处理。原始板块、成分股、快照、PS 分页和筛选样本随评估记录留档。`risk_reviewed` 仅记录人工复查，不保证盈利。

**行业补全与边界（2026-12-12 实测）**：晶存科技（06800）、坦博尔（02437）、保济元和（07682）均未返回富途行业归属。Cibo 已有行业字段：晶存科技的“半导体”能精确匹配富途 `HK.LIST1013`，不需 LLM 或人工同行名单；坦博尔的“专业户外服饰”、保济元和的“医疗健康”与富途细分行业不一致，不能凭宽泛名称强行归类。无法匹配及有效样本不足时消息显示 `None`，详细记录保留具体原因。

仍兼容主动配置的固定模式：用 `pe`、`ps` 两项替换中位数模式四项，不得混用；该模式明确标为预设值。不设置 `[ipo.valuation]` 时沿用逐股 `methods`、`pe_range` / `pe_peers`、`ps_range`；A+H 可填写 `a_symbol` 和 `ah_discount_range` / `ah_peers`。完整字段见主配置模板。

### 通知格式

每只股票按以下四行展示，PE、PS 位于一手净利润之后；说明仅在整条消息末尾出现一次。以下均为占位符，实际保留大票、中票、小票分类：

```text
{大票/中票/小票}：HK-{公司名称}（{MM-DD}截止）
甲组平均中签概率：{计算结果}
一手净利润：{PE、PS各自的现金/融资计算结果，港元}
PE = {该股同行中位数}, PS = {该股同行中位数}

{大票/中票/小票}：HK-{公司名称}（{MM-DD}截止）
甲组平均中签概率：{计算结果}
一手净利润：{PE、PS各自的现金/融资计算结果，港元}
PE = {该股同行中位数}, PS = {该股同行中位数}

(一手净利润，采用非A+H，PE,PS取同规模中位数)
```

公司名称、分类、截止日期和数值动态生成；缺项显示 `None`，不在消息中展开技术原因及样本人数。截止日取招股截止日期，不取上市日；缺日期时显示“截止日期待确认”。第二行沿用通知名称，实际为甲组平均获配率，不是个人至少中一手的概率。具体样本、有效家数、财务口径、风险复查和异常原因在详细记录中查看。

### 启动

先开启[本机代理](网络代理.md)，再在终端执行：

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

孖展超过 `margin_max_age_hours`（默认 24 小时）会显示 `None`，不使用 Cibo 的另一个模型预测替代。Cibo 429/连接错误有有限重试，持续失败会留档并等待下一轮。推送 `accepted` 只表示 Pushover 已接受；发送超时可能发生服务已收到但回执丢失，沿用现有通知队列的重试机制，不能保证设备端严格只收到一次。

本功能只评估和提醒，不申购、不卖出。`markets` 可加入 `US`、`CN`，共用采集与评估记录；目前分别复用 OpenD 美股近期名单、东方财富 A 股日历，缺少对应市场规则时记录“待导入本市场规则”，不套用港股公式，也不混入“港股IPO”推送。
