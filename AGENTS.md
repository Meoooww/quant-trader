## 策略设计原则

- 开发策略过程中，需要从金融角度思考执行风险，从编程角度考虑非原子操作（部分成功，结果未知），如 docs/incidents/2026-12-04-加密货币期现套利.md

# 开发约定

适用于本仓库全部目录。新增功能或调整结构时遵守本文；架构背景和现有兼容限制见 [docs/architecture.md](docs/architecture.md)，启动操作见 [README.md](README.md)。

## 目录归属

| 路径 | 用途 |
| --- | --- |
| `src/quant_trader/cli.py` | 命令参数和入口 |
| `src/quant_trader/strategies/` | 交易策略 |
| `src/quant_trader/gateways/` | 按券商组织的自有网关及兼容修复 |
| `src/quant_trader/monitoring/` | 日志、心跳、健康检查 |
| `src/quant_trader/notifications/` | 通知事件、每日通知配置和调度、去重、待发记录与重试；`channels/` 放发送通道 |
| `src/quant_trader/execution/` | 跨策略执行协调、订单核对 |
| `src/quant_trader/risk/` | 下单前限制与交易暂停规则 |
| `src/quant_trader/portfolio/` | 组合目标和资金分配 |
| `src/quant_trader/data/` | 行情、新闻采集及标准化代码 |
| `src/quant_trader/backtesting/` | 回测装配与评估 |
| `scripts/` | 服务和看板薄入口，不承载核心业务 |
| `tests/` | 核心离线验收及共用夹具，覆盖执行恢复、资金隔离、通知持久化、配置与估值 |
| `configs/examples/` | setting.toml、ipo.toml、daily-digest.toml、api.toml 四份无密钥模板 |
| `configs/local/` | 四份同名本机配置；用户设定、IPO、每日通知、API 接入分开，不提交 Git |
| `docs/runbooks/` | 各项配置的获取、写入手册、启动、排障、验收手册 |
| `docs/incidents/` | 故障记录，保留发生时的路径和命令 |
| `research/` | 实验与 Notebook |
| `var/` | 新增运行数据、通知数据库和报告，不提交 Git |
| `var/logs/` | 应用日志、轮转归档和后台进程的标准输出与错误输出 |
| `var/strategies/nvda/` | 经用户确认退役的策略源码与说明，不加载、不计入生产代码 |

表中包含未来模块，只在有实际代码或文件时创建目录。不要为了目录完整添加空模块，也不要把核心业务塞进通用的 `utils.py` 或辅助脚本。

### `var/` 运行数据

以下路径相对 `quant-trader/var/`。现行运行数据只使用以下四个顶层目录；其中 `strategies/nvda/` 是不运行的源码归档。路径统一由 [runtime_paths.py](src/quant_trader/runtime_paths.py) 定位。

| 目录 | 去这里查什么 | 常用位置 |
| --- | --- | --- |
| `strategies/` | 策略为什么下单、两腿是否配平、盈亏多少 | 跨平台：`cross-spot/<demo或paper>/binance-okx-main/` 下有 `scans.sqlite3` 和按编号保存的 `trades/*.json`；纸上成交、库存和通知发布游标在 paper 实例的 `paper.sqlite3`；两个环境各自的 `performance.sqlite3` 保存分配本金和权益采样。期现：`cash-and-carry/demo/okx-<UID>/basis.sqlite3`；离线回放在 `cash-and-carry/replay/main/basis.sqlite3`。 |
| `accounts/` | 单一平台的订单编号、账户操作凭据记录（不含 API 密钥） | `binance/<环境>/main/orders/` 保存手动下单编号；`okx/demo/<UID>/cash-preparation/` 保存模拟资金准备记录和回执。 |
| `services/` | 盯盘心跳、后台配置和通知投递状态 | `cross-watch/main/` 和 `basis-watch/main/` 保存状态、运行锁及启动配置；期现看板页面在后者。跨平台看板启动配置在 `cross-dashboard/main/`，每日通知页面启动配置在 `daily-dashboard/main/`。推送队列在 `notifications/<服务实例>/notifications.sqlite3`；已退役富途通知的旧队列保留原位。 |
| `logs/` | 程序报错、启动和退出 | `runtime.log`、归档和各服务的标准输出、错误日志。 |

扫描明细保留 7 天，每日汇总长期保存。不要重建旧顶层目录、设置双写或从目录是否存在猜测账本位置。迁移快照置于项目的 `.runtime-backups/`（不进 Git），不作为运行数据源。完整设计见[长期目录约定](docs/architecture.md#运行数据目录长期约定)。

每日通知的原文和投递状态存于 `services/notifications/daily-digest/notifications.sqlite3`，独立后台启动清单存于 `services/daily-digest/main/`；看板只读原文。港美 IPO 通过 OpenD 查询近期名单，内地 IPO 暂由东方财富日历采集（保留北交所覆盖）；股票可用 OpenD 快照，FRED 指数/美债 API 需独立密钥，其他名单由用户在 `configs/local/daily-digest.toml` 维护；IPO 日历的市场范围和重点标记在 `configs/local/ipo.toml` 的 `[ipo_calendar]`；仅按日程展示，不实现投资分类、评级或申购判断。

独立 IPO 盯盘由 `data/cibo.py` 采集港股发行与孖展数据，`data/ipo_valuation.py` 从富途取得行业、成分股、行情及估值并补充汇率，`strategies/ipo_peers.py` 按市值比例差距筛选同行、分别计算有效 PE/PS 中位数，`strategies/ipo_hk.py` 按喵喵规则评估，`notifications/ipo_watch.py` 负责日程、记录与推送。IPO一主配置为 `configs/local/ipo.toml` 的 `[ipo]`，同行规则内联在 `[ipo.valuation]`；默认取同业、市值 0.5～2 倍范围内最近的最多 10 家，PE/PS 各至少 3 个有效样本，财报和发行数据逐股读取；个股行业缺失时以 Cibo 行业名称精确匹配富途目录；行业或样本仍缺失时消息显示 `None`，不回退固定倍数（旧固定模式仅在显式配置时使用），不创建 Cibo 密钥配置。评估与原始资料在 `services/ipo-watch/main/evaluations.sqlite3`，原始响应保留 7 天，定时/手动发送评估摘要长期保留；通知队列在 `services/notifications/ipo-watch/`。均由 `runtime_paths.py` 定位。美股和 A 股复用日历采集入口，未提供本市场规则时记录待导入，不套用港股规则。启动见 [港股 IPO 手册](docs/runbooks/港股IPO.md)。

“港股IPO2”使用独立的 `notifications/ipo_watch2.py` 与 `data/ipo_history.py`，只留存发行资料、孖展及人工复盘，推送发行供给和孖展 PNG，不加载原 IPO 估值或交易规则。IPO二开关为 `ipo.toml` 的 `[ipo_history].enabled`，发送时间、时区及代码范围读取同文件 `[ipo.watch]`。新库及图片在 `services/ipo-watch2/main/`，通知队列在 `services/notifications/ipo-watch2/`；原库仅只读备份、导入，不写入。采集为 12 小时一次，临近截止 1 小时一次。图片附件为可选通知字段，旧文字通知保持原发送方式。操作见 [港股IPO2 手册](docs/runbooks/港股IPO2.md)。

看板共用 `monitoring/http.py` 与 `monitoring/html.py`，保留扫描、处置及成交明细；只读请求不启动采样器。

“mac备忘录”由 `data/mac_notes.py` 通过本机 AppleScript 只读指定笔记的纯文本；`notifications/mac_notes.py` 负责独立日程、去重和通知。目标、时间及手机过期秒数在 `daily-digest.toml` 的 `[mac_notes]`，不并入每日通知消息或看板。运行状态位于 `services/mac-notes/main/`，队列位于 `services/notifications/mac-notes/`，均由 `runtime_paths.py` 定位。操作见 [mac备忘录手册](docs/runbooks/mac备忘录.md)。

共享文件写入、锁和 SQLite 连接使用 `storage.py`；每日通知、IPO 及 mac备忘录共用 `notifications/jobs.py`，业务采集与通知内容各自保留。

三个 TOML 配置由 `settings.py` 明确选择文件、读取指定节；不恢复多文件回退或隐式合并。`monitoring/performance.py` 提供按策略、环境、实例隔离的只读历史查询，`monitoring/services.py` 统一管理后台进程。重启沿用已安装的合约和结束时间。

## 模块边界

- 业务代码放入 `quant_trader` 包，使用包导入；从仓库根目录按 README 启动。
- 复用 vn.py 的事件引擎、基础订单管理和回测能力，仅实现本项目需要的扩展。
- 策略负责交易意图，网关负责券商通信；引入风控时统一接入执行路径。
- 通知订阅执行事件，后台发送；策略和券商事件回调内不直接执行推送网络请求。
- 模拟盘与实盘复用策略，通过配置区分环境和账户；运行数据按环境、账户、策略实例隔离。
- 共用资金池时仍按策略订单和成交独立记账；跨策略余额核对必须匹配账户、订单及交易所账单并保留归属证据，未知差额不得当作本策略尾差放行。
- 自有改造留在本仓库，不因增加业务功能直接修改相邻的上游框架仓库。

## 修改与验证

- 结构调整同步更新导入、测试和启动文档，不顺带修改策略参数、交易日期或下单行为。
- 保留现有 vn.py 策略状态、锁文件和 CTA 配置路径；迁移状态需单独核对账户、持仓及未完成订单。
- 运行产物存入 `var/`，日志集中存入 `var/logs/`。配置模板不得包含真实凭据，新增本机文件须核对忽略规则。
- 依赖与命令入口维护在 `pyproject.toml`；已有环境不因目录整理升级交易依赖。
- 离线测试不连接券商或发送订单；联网、模拟下单和实盘操作与单元测试分开，显式启动。
- 改动后运行相关离线测试；环境限制须如实记录，不将发送接口成功等同于设备收到通知。
- 目录职责调整时更新本文；架构说明保留设计原因与兼容限制，避免维护两份互相矛盾的约定。

## 网络与代理

- 所有外部网络请求（行情、IPO、券商 REST/SDK、推送，以及以后新增的 WebSocket）都必须配置并验证代理。代理统一配置在 `configs/local/api.toml` 的 `[network]` 节，各服务共用，同时更新无密钥模板；不得只依赖终端环境变量或启动脚本临时注入。
- HTTP 代理设置复用 `network.py`，显式配置优先于环境变量；只有确认需要直连时才配置空字符串。本机 OpenD、localhost/127.0.0.1/::1 看板及本地 IPC 保持直连，不设置全进程代理来代替客户端配置。
- 新增或修改网络入口时，检查所有调用路径（定时、手动、SDK、复用采集器）是否实际使用代理。清除代理环境变量后做只读联网验证，覆盖真实数据解析，并按需重启受影响进程、核对心跳。不得用下单或重复推送验证代理；请求失败不得改变原有订单核对及重试语义。
- 代理地址不得硬编码在业务代码，代理凭据不得写入日志、报告或提交 Git。全局代理配置见 [网络代理手册](docs/runbooks/网络代理.md)。

## 用户偏好

- 沟通简洁：先说明功能实现后的效果，再给出技术或金融方案建议。
- 设计兼容成熟系统，模块解耦、可扩展，支持未来规模化发展。
- 方案保持简单有效，快速上线模拟盘验证，同时避免交易系统的重大设计缺陷；不使用防御性表达或过度防御性编程。
- 套利看板顶部仅显示策略总盈亏，下方显示策略资金权益曲线（X 轴为时间，Y 轴为资金额），仅统计分配给该策略的资金；期现端口 18765，跨平台端口 18766，每日通知独立端口 18777。
- 修改代码后，自动重启受影响的进程。
- 测试类代码保持克制：优先覆盖关键业务逻辑、交易风险和已发现的缺陷，避免重复测试、机械复刻实现或为简单改动堆砌测试。
