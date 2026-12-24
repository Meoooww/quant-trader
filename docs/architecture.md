# 代码与运行数据的边界

## 当前结构

`cli.py` 只解析现用服务与订单恢复参数，各 watcher 装配所需策略、网关和通知服务。`strategies/` 放策略，`gateways/` 放自有券商扩展，`monitoring/` 放运行日志与健康检查。交易机制继续复用 vn.py，不重建事件总线或基础订单管理。

策略计算与订单行为保持独立，通用配置、只读历史查询和后台服务管理统一复用。NVDA 专用网关和验证策略已归档到 `var/strategies/nvda/`，不会被当前入口加载；OpenD 行情和 IPO 采集继续使用。

Python 包采用源码可编辑安装。应用日志和后台进程的标准输出、错误输出统一写入 `var/logs/`，策略 JSON、锁文件和 CTA 配置仍由原来的 vn.py 路径函数定位。当前不迁移这些数据，避免已有交易状态丢失。若以后需要 wheel 部署，应先将日志位置改成显式运行配置。

## 后续功能放在哪里

以下是目录约定，不预先建立空模块：

| 位置 | 职责 |
| --- | --- |
| `src/quant_trader/notifications/` | 订阅订单事件、每日通知配置和调度、生成通知、去重、待发存储、重试；`channels/` 放 Pushover 和 Home Assistant 小爱通道 |
| `src/quant_trader/execution/` | 跨策略执行协调、订单核对等新增业务规则 |
| `src/quant_trader/risk/` | 下单前限制与暂停交易规则 |
| `src/quant_trader/portfolio/` | 组合目标和资金分配 |
| `src/quant_trader/data/` | 行情、新闻采集与标准化 |
| `src/quant_trader/backtesting/` | 复用框架的回测装配与评估 |
| `configs/examples/` | setting.toml、ipo.toml、daily-digest.toml、api.toml 四份无密钥模板 |
| `configs/local/` | 四份同名本机配置，全部已加入忽略规则；凭据仅在 api.toml |
| `research/` | 研究实验与 Notebook |
| `var/` | 新增运行数据、通知数据库、回测报告，不提交 Git |

`validation.py` 负责数值校验和十进制文本格式。`market.py` 计算盘口深度和双腿共同数量步长，网关、策略和执行模块直接使用。网关不导入具体策略，期现的短债基准和跨平台的收益判断仍由各自策略负责。

`settings.py` 复用日程字段。各服务在自己的模块中定义 `DailyNotice` 的名称、标题、类别和手机保留时长。`notifications/digest_delivery.py` 负责日期编号和分条投递。每日通知与备忘录在读取内容前检查当日编号，跨日丢弃自动消息，手动发送使用独立编号。两套 IPO 服务各自负责采集、存档和入队时机。

策略产生交易意图，风控负责放行或拦截，网关负责券商通信；通知服务订阅执行结果，不在策略内直接调用推送 API。实际引入风控时统一接入执行路径，避免不同策略漏检。

通知业务方通常只提供消息类别。`notifications/config.py` 从 `setting.toml` 的 `[notifications.retention_seconds]` 加载类别保留秒数；统一服务发送时解析策略，Pushover 通道映射为逐条 `ttl`。未配置类别或值为 `0` 表示长期保留。消息若显式携带 `retention_seconds`，优先使用该值，`0` 同样表示长期保留；mac备忘录使用这一机制保存用户单独配置的过期时间，重启后保持入队时的值。手机保留时长与待发队列 `expires_at` 分开，本地日志、通知账本及交易账本沿用原有保留规则；配置与部署限制见[消息推送手册](runbooks/pushover-消息推送.md#按类别自动删除手机端消息)。

模拟盘和实盘复用策略代码，通过配置选择账户和网关；运行数据按环境、账户、策略实例隔离。迁移已有状态时需单独核对账户、持仓与未完成订单。

共用资金池不合并策略账本。期现按自己的订单与成交重建仓位、费用和盈亏，跨平台按原单与恢复单计算自身资金变动。`execution/basis_accounting.py` 只把同一 OKX 模拟账户、已登记跨平台订单及核对时间范围内的 BTC 交易账单识别为外部策略变动，从期现账户总变动中扣除。账单编号去重，策略、环境、账户、交易编号、原单/恢复单来源及变动额随核对事件留档；重复订单归属、矛盾账单和未知差额不能自动放行。当前适配期现与跨平台 BTC 两种策略，新策略需要补充明确归属规则，不能直接按账户余额推断其收益。

未来测试按被测模块组织；需要联网或下单的检查与离线测试分开，显式手动启动。

每日通知通过 `cli.py` 进入 `notifications/daily_digest.py`。IPO 由 `data/ipo_calendar.py` 通过 `data/opend.py` 读取港美近期名单，内地暂用东方财富日历以保留北交所覆盖，`notifications/ipo_digest.py` 按日程生成摘要，不判断投资价值；其他名单和重点仍取自用户配置。`data/digest_quotes.py` 负责 OpenD/HTTP 行情及时间、币种校验，支持 FRED 指数与美债正式 API（需密钥），不依赖交易网关；通知模块负责固定格式、定时和每日去重。推送原文直接保存在独立的 `notifications/daily-digest` 通知账本，看板只读原文并提供 IPO 源站链接；完整 IPO 查询按需重取当前来源（OpenD 不保证完整历史），不另建行情数据库。操作见[每日通知手册](runbooks/每日通知.md)。

独立 IPO 评估通过 `cli.py` 的 `ipo-watch` 入口运行。`data/cibo.py` 保留 Cibo 原始响应，`data/ipo_valuation.py` 查询汇率、富途行业及成分股快照和分页估值；个股行业缺失时用 Cibo 招股行业名称精确匹配富途行业目录，无法唯一匹配不猜测；`strategies/ipo_peers.py` 先按市值比例距离筛选同规模同行，再分别取有效 PE、PS 中位数。`strategies/ipo_config.py` 从 `ipo.toml` 的 `[ipo.valuation]` 读取规则：默认市值 0.5～2 倍、最多 10 家、每项至少 3 个有效样本。行业缺失或有效样本不足时消息显示 `None`，详细记录保留缺失原因，不扩大范围或回退固定值；显式固定模式仍可使用。全局模式优先于逐股倍数，财务、分配与汇率仍逐股处理。同行 TTM 与新股完整年度的口径差异、所选样本、行情时间及计算输入均留档，避免配置变化后无法复算。`strategies/ipo_hk.py` 用确定性公式计算平均获配率、估值及中一手净利润。财报明确区分归母与总利润、完整年度与中期、币种与单位，缺失输入只阻止受影响的结果。预测使用孖展模块的 `forecast_final_multiple`，不混用 Cibo 模型中位数。美股、A 股共享候选记录和评估入口，尚无规则时显示待导入。

`notifications/ipo_watch.py` 管理独立日程、SQLite 评估记录和已有通知队列。先保存输入与评估，再按本地日期的稳定标识入队；中断后从通知队列判断是否已发布，不因重启或配置变化重复生成当天推送。传输超时沿用现有重试语义，不承诺设备端严格一次。原始响应保留 7 天，定时/手动发送的标准化计算输入、结果及假设长期保留；普通预览保留 7 天。完整历史响应不会混入实时计算。`scripts/ipo_watch.py` 仅安装和管理 LaunchAgent；本功能不访问交易账户或提交订单。操作见[港股 IPO 手册](runbooks/港股IPO.md)。

mac备忘录通过 `cli.py` 的 `mac-notes` 入口运行；`data/mac_notes.py` 使用本机 Notes 的 AppleScript 只读接口，按唯一 ID 或标题及可选账户、文件夹定位，仅提取纯文本。`notifications/mac_notes.py` 独立读取 `daily-digest.toml` 的 `[mac_notes]`，每日生成标题为“mac备忘录”的通知，状态在 `services/mac-notes/main/`，独立队列在 `services/notifications/mac-notes/`。两个日程只共用配置文件，不共享开关、日期编号或消息正文；每日行情加载器允许此配置节但不校验其业务字段，防止备忘录配置错误影响行情通知。长文沿用原子分条入队；读取失败不占用日期编号，跨午夜结果丢弃。Mac 休眠后恢复只补当天，自动队列消息在 1 小时或午夜先到时过期。操作见[mac备忘录手册](runbooks/mac备忘录.md)。

“港股IPO2”由 `notifications/ipo_watch2.py` 独立采集和发送，`data/ipo_history.py` 保存发行轮次、来源时间、首次可用时间和修订。原评估数据库仅以只读方式备份、导入，新记录放入 `services/ipo-watch2/main/history.sqlite3`。新开关在 `[ipo_history]`，复用原 `[ipo.watch]` 的推送时刻，不修改原策略。`Notification.attachment_path` 可选地引用已持久化的 PNG，队列保存不可变路径，失败后重开同一附件重试；旧通知省略该字段。详见[运行手册](runbooks/港股IPO2.md)。

## 运行数据目录：长期约定

现有目录的实际用途见 [AGENTS.md](../AGENTS.md#var-运行数据)。所有运行账本、服务和看板通过 `src/quant_trader/runtime_paths.py` 定位到以下四类目录。第一层回答“我来查什么”，第二层才区分策略、平台或服务：

| 我来查什么 | 目标路径（相对 `var/`） | 这里负责保存什么 |
| --- | --- | --- |
| 策略为什么交易或跳过？一组交易赚了多少？ | `strategies/<策略>/<环境>/<实例>/` | 策略决策、扫描历史、组合交易账本。跨平台的一买一卖共用一个交易编号和一份策略记录。 |
| 某个平台账户到底有多少钱、成交了哪一腿？ | `accounts/<平台>/<环境>/<账户别名>/` | 手动下单编号、平台订单与成交回报、余额和持仓核对。多个策略使用同一账户时共用这一份。 |
| 程序还活着吗？消息发出去了吗？ | `services/<服务>/<实例>/` | 盯盘心跳、运行锁、后台启动清单、通知投递队列。一个进程监控多个策略时仍只有一个心跳。 |
| 程序报了什么错？ | `logs/` | 继续沿用现有集中日志与轮转归档。盈亏和未完成订单不能只存在日志里。 |

示例（只展示有数据时才需要的路径）：

```text
var/
  strategies/
    cross-spot/demo/binance-okx-main/     # BTC 的交易所模拟盘双腿
    cross-spot/paper/binance-okx-main/    # PAXG 的本机模拟成交
    cash-and-carry/demo/okx-<UID>/         # OKX 的现货与到期合约
  accounts/
    binance/demo/main/
    okx/demo/<UID>/
  services/
    cross-watch/main/
    notifications/cross-watch/
  logs/
```

环境名称跟着成交方式走：`live` 是真实账户，`demo` 是交易所模拟账户，`paper` 是本机模拟成交，`replay` 是用历史数据重算。比如 PAXG 用真实公开报价，但成交由本机计算，因此属于 `paper`。实例是独立运行、独立记账的一套策略；`main` 就是当前这一套。账户别名要稳定，并与配置中的平台账户核对；换账户或另开独立账本时才新建实例。

**扩展规则。** 新增 ETH，但仍共用原策略、环境和账户时，只在记录中增加标的，不新建顶层目录。新增交易所，在 `accounts/` 下加平台；同一策略新开一组独立的平台账户组合，在该策略下加实例。新增资金费率策略，在 `strategies/` 下加策略。增加网页、日报或手表展示时，从现有账本读取，不另造一份盈亏账本。直到多个策略确实要共享长期历史行情时，再为行情数据增加独立归属。

**扫描历史的具体位置。** 每个策略实例的 `scans.sqlite3` 回答“看到过哪些机会、为什么没下单”；`services/cross-watch/main/status.json` 只回答“程序现在是否正常”。扫描历史已分别写入 `strategies/cross-spot/demo/binance-okx-main/scans.sqlite3`（BTC）和相应的 `paper/` 路径（PAXG）。

**迁移与恢复。** 旧目录已退役；一份账本只有一个运行路径。迁移前的 SQLite 快照、旧目录和路径映射存放在项目根目录的 `.runtime-backups/var-layout-*/`，不提交 Git。历史事故文档保留当时路径，复盘时使用现行账本位置。停机迁移不撤单或平仓；重新开交易服务前核对模拟账户挂单、持仓和本地未完成交易。

## 全局配置与服务接口

应用配置位于 `configs/local/`：`setting.toml` 保存用户及策略设定，`ipo.toml` 集中保存 IPO一、IPO二和每日通知 IPO 日历，`daily-digest.toml` 保存每日行情通知，`api.toml` 保存接入配置。模板为 `configs/examples/` 下四个同名文件。`settings.section` 统一读取，消费方保留各自校验；缺少必需配置时报错，不回退到旧文件。环境变量凭据覆盖规则沿用原网关行为。

外部 HTTP 客户端通过 `network.py` 统一使用 `api.toml` 的全局代理配置 `[network].proxy`。自动模式按进程共享已验证的代理，连接失败后下次请求重新识别，避免后台启动环境缺失或变化导致直连失败。代理只作用于对应 HTTP Session，本机 OpenD 和看板不受影响；不新增请求重试，特别是不重发结果未知的订单。币安 SDK 通过自有网关配置其共享 Session，不修改上游依赖。全局代理配置见[网络代理手册](runbooks/网络代理.md)。

`PerformanceService.strategies()` 列出策略身份，`history(id, start=None, end=None)` 返回币种、原始本金、最新累计盈亏、估值状态和区间历史。身份包含策略/环境/实例；区间只裁剪历史，不重置本金或把当前汇总当成区间收益。各适配器沿用原账本，HTTP 层不采行情、不下单。当前接入期现、BTC 跨平台和 PAXG 纸上盘；NVDA 验证策略已退役，IPO 是评估服务而非成交策略，不展示虚构盈亏。

所有看板共享 `/performance`、`/api/strategies`、`/api/performance?strategy=...&start=...&end=...`，时间单位为 Unix 毫秒。没有分配本金时仍返回累计盈亏历史，权益留空。

`monitoring/services.py` 统一 LaunchAgent 配置、状态、启动、停止和重启；现有脚本保留为薄入口。`restart` 读取原安装清单，保留交易合约与截止时间；`start` 才按参数建立运行计划。
`scripts/services.py stop-all` 按注册的服务逐个卸载本项目 LaunchAgent，并按已登记的服务命令停止 worker；launchd 操作失败时明确返回失败，避免 KeepAlive 服务被误报为已停止。

每条通知统一经 `NotificationService.publish()` 写入队列；`setting.toml` 按类别独立选择 Pushover 和小爱。小爱直接调用 Home Assistant，每台音箱单独记录投递；配置见[小爱手册](runbooks/小爱-消息推送.md)。

## 策略看板与权益采样

期现页面在 `monitoring/okx_page.py`，`basis_performance.py` 从期现账本重建策略盈亏；跨平台页面和只读估值采样分别在 `monitoring/cross_page.py`、`cross_performance.py`。图表由 `equity_chart.py` 复用。跨平台采样随看板服务每分钟运行，读取同环境行情与成交账本，不发送订单；固定本金和采样按 demo/paper 存入对应策略实例的 `performance.sqlite3`，页面请求只读取快照。

每日通知页面由 `monitoring/daily_page.py`、`daily_dashboard.py` 独立提供于 18777，读取原通知账本，和原有通知调度、推送进程分离。跨平台 18766 不再嵌入通知原文。启动维护见[看板手册](runbooks/期现看板.md)和[每日通知手册](runbooks/每日通知.md)。

跨平台恢复由 `execution/cross_recovery.py` 执行，原订单和恢复尝试共用原交易账本，恢复意图先于网络请求落盘；`cross_orders.py` 统一枚举原单与恢复单，供核对、补账、通知和看板使用，避免漏计或重复计入成交。明确终态可持久复用；未知结果保留原编号核对。已发订单均确认结束后，无敞口、容差内的已确认配对，或不超过阈值的本笔剩余现货可以解除暂停；剩余现货按笔判断、不累计历史零头，次数/亏损上限及无法自动处置的原因保存在原交易中。

## 公共实现与兼容边界

`storage.py` 提供原子 JSON 写入、独占文件锁与 SQLite 事务连接，调用方仍决定锁的范围、数据库表结构和提交时机。`notifications/jobs.py` 只负责配置重读、工作进程所有权、心跳、退出和投递等待；每日行情与 IPO 的日程、内容、去重编号及归档规则保持各自所有。

`monitoring/html.py` 统一表格、盈亏概览和页面布局；数据采集不放进渲染层。策略执行仍由各自状态机决定，网关负责平台请求及规范化回报。共享的是明确稳定的边界，不将期现合约和现货订单强行映射为同一个状态机。

不迁移现有账本、不更换订单编号、不删除旧演练成交。退役的是创建新演练及手动验单的入口，既有交易核对和恢复能力继续保留。现用网关依赖版本、策略参数、合约和已安装运行期限不因压缩改变。

通知服务通过 `build_service(database, config)` 显式指定自己的持久队列，配置仅提供共享通道凭据和保留策略；不依赖已退役的 NVDA 账户别名。跨平台执行与历史估值通过 `cross_orders.movements` 共用成交现金流运算，后者仍要求手续费币种有估值依据。

每日/mac备忘录的 `--config` 选定 `daily-digest.toml`，IPO一/IPO二选定 `ipo.toml`；每日通知的 IPO 日历也从同目录 `ipo.toml` 读取。关联 API 使用同目录 `api.toml`，通知总开关和默认类别保留期使用同目录 `setting.toml`。mac备忘录的过期秒数按用户要求独立放在 `daily-digest.toml` 的 `[mac_notes].retention_seconds`。OpenD 的 `host`/`port` 放在 API 文件的 `[opend]`，Cibo 统一使用全局代理配置 `[network].proxy`；历史评估不记录 API 凭据。
