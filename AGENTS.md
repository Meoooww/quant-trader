## 策略设计原则

- 开发策略过程中，需要从金融角度思考执行风险，从编程角度考虑非原子操作（部分成功，结果未知），如 docs/incidents/2026-12-04-加密货币期现套利.md

# 开发约定

适用于本仓库全部目录。新增功能或调整结构时遵守本文；架构背景和现有兼容限制见 [docs/architecture.md](docs/architecture.md)，启动操作见 [README.md](README.md)。

## 目录归属

| 路径 | 用途 |
| --- | --- |
| `src/quant_trader/cli.py` | 命令参数和入口 |
| `src/quant_trader/bootstrap.py` | 引擎、网关、策略和服务装配 |
| `src/quant_trader/strategies/` | 交易策略 |
| `src/quant_trader/gateways/` | 按券商组织的自有网关及兼容修复 |
| `src/quant_trader/monitoring/` | 日志、心跳、健康检查 |
| `src/quant_trader/notifications/` | 通知事件、每日通知配置和调度、去重、待发记录与重试；`channels/` 放发送通道 |
| `src/quant_trader/execution/` | 跨策略执行协调、订单核对 |
| `src/quant_trader/risk/` | 下单前限制与交易暂停规则 |
| `src/quant_trader/portfolio/` | 组合目标和资金分配 |
| `src/quant_trader/data/` | 行情、新闻采集及标准化代码 |
| `src/quant_trader/backtesting/` | 回测装配与评估 |
| `scripts/` | 手动检查、安装、维护脚本，不承载核心业务 |
| `tests/` | 按被测模块组织的测试 |
| `configs/examples/` | 可提交的配置模板 |
| `configs/local/` | 本机配置与凭据，不提交 Git |
| `docs/runbooks/` | 启动、排障、验收手册 |
| `docs/incidents/` | 故障记录，保留发生时的路径和命令 |
| `research/` | 实验与 Notebook |
| `var/` | 新增运行数据、通知数据库和报告，不提交 Git |
| `var/logs/` | 应用日志、轮转归档和后台进程的标准输出与错误输出 |

表中包含未来模块，只在有实际代码或文件时创建目录。不要为了目录完整添加空模块，也不要把核心业务塞进通用的 `utils.py` 或辅助脚本。

### `var/` 运行数据

以下路径相对 `quant-trader/var/`。运行数据只使用四个顶层目录；路径统一由 [runtime_paths.py](src/quant_trader/runtime_paths.py) 定位。

| 目录 | 去这里查什么 | 常用位置 |
| --- | --- | --- |
| `strategies/` | 策略为什么下单、两腿是否配平、盈亏多少 | 跨平台：`cross-spot/<demo或paper>/binance-okx-main/` 下有 `scans.sqlite3` 和按编号保存的 `trades/*.json`；纸上成交、库存和通知发布游标在 paper 实例的 `paper.sqlite3`。期现：`cash-and-carry/demo/okx-<UID>/basis.sqlite3`；离线回放在 `cash-and-carry/replay/main/basis.sqlite3`。 |
| `accounts/` | 单一平台的订单编号、账户操作凭据记录（不含 API 密钥） | `binance/<环境>/main/orders/` 保存手动下单编号；`okx/demo/<UID>/cash-preparation/` 保存模拟资金准备记录和回执。 |
| `services/` | 盯盘心跳、后台配置和通知投递状态 | `cross-watch/main/` 和 `basis-watch/main/` 保存状态、运行锁及启动配置；期现看板页面在后者。跨平台看板启动配置在 `cross-dashboard/main/`。推送队列在 `notifications/<服务实例>/notifications.sqlite3`，富途按模拟账户别名的十六进制编码隔离。 |
| `logs/` | 程序报错、启动和退出 | `runtime.log`、归档和各服务的标准输出、错误日志。 |

扫描明细保留 7 天，每日汇总长期保存。不要重建旧顶层目录、设置双写或从目录是否存在猜测账本位置。迁移快照置于项目的 `.runtime-backups/`（不进 Git），不作为运行数据源。完整设计见[长期目录约定](docs/architecture.md#运行数据目录长期约定)。

每日通知的原文和投递状态存于 `services/notifications/daily-digest/notifications.sqlite3`，独立后台启动清单存于 `services/daily-digest/main/`；看板只读原文。港美 IPO 通过 OpenD 查询近期名单，内地 IPO 暂由东方财富日历采集（保留北交所覆盖）；股票可用 OpenD 快照，FRED 指数/美债 API 需独立密钥，其他名单、市场范围和重点标记由用户在 `configs/local/daily-digest.toml` 维护；仅按日程展示，不实现投资分类、评级或申购判断。

独立 IPO 盯盘由 `data/cibo.py` 采集港股发行与孖展数据，`data/ipo_valuation.py` 补充用户选定同行行情及汇率，`strategies/ipo_hk.py` 按喵喵规则评估，`notifications/ipo_watch.py` 负责日程、记录与推送。主配置沿用 `configs/local/ipo-hk.toml`，通过 `valuation_config` 引用 `configs/local/settings/hk-ipo.toml` 的统一 PE/PS；所有港股共用倍数，财报和发行数据仍逐股读取，不创建 Cibo 密钥配置。评估与原始资料在 `services/ipo-watch/main/evaluations.sqlite3`，原始响应保留 7 天，定时/手动发送评估摘要长期保留；通知队列在 `services/notifications/ipo-watch/`。均由 `runtime_paths.py` 定位。美股和 A 股复用日历采集入口，未提供本市场规则时记录待导入，不套用港股规则。启动见 [港股 IPO 手册](docs/runbooks/港股IPO.md)。

## 模块边界

- 业务代码放入 `quant_trader` 包，使用包导入；从仓库根目录按 README 启动。
- 复用 vn.py 的事件引擎、基础订单管理和回测能力，仅实现本项目需要的扩展。
- 策略负责交易意图，网关负责券商通信；引入风控时统一接入执行路径。
- 通知订阅执行事件，后台发送；策略和券商事件回调内不直接执行推送网络请求。
- 模拟盘与实盘复用策略，通过配置区分环境和账户；运行数据按环境、账户、策略实例隔离。
- 自有改造留在本仓库，不因增加业务功能直接修改相邻的上游框架仓库。

## Pushover 网络权限

本项目已获用户授权，通过 HTTPS 访问 `api.pushover.net` 发送订单通知和测试提醒。在用户级配置 `~/.codex/config.toml` 中做一次以下设置，之后直接运行 `codex` 即可。此默认配置也适用于该用户在其他项目中新开的 CLI 会话。

1. 在文件顶部、第一个 TOML 表之前设置 `default_permissions = "pushover"`。
2. 在已有的 `[features]` 表内设置 `network_proxy = true`。
3. 在文件末尾添加以下权限配置，允许代理解析并访问 Pushover 的精确域名。

```toml
[permissions.pushover]
extends = ":workspace"

[permissions.pushover.network]
enabled = true

[permissions.pushover.network.domains]
"api.pushover.net" = "allow"
```

保存后在 Mac 终端运行 `codex app-server --print-startup-config` 检查配置能否加载。然后运行 `codex` 开启新会话，让 Codex 在沙箱内执行以下连通性检查。

```bash
curl -sS --max-time 5 -o /dev/null -w '%{http_code}\n' https://api.pushover.net/
```

返回 `200` 表示该会话已通过 HTTPS 默认端口 443 访问服务首页。若仍提示域名解析失败，请检查上层受管策略是否允许该域名。

## 修改与验证

- 结构调整同步更新导入、测试和启动文档，不顺带修改策略参数、交易日期或下单行为。
- 保留现有 vn.py 策略状态、锁文件和 CTA 配置路径；迁移状态需单独核对账户、持仓及未完成订单。
- 运行产物存入 `var/`，日志集中存入 `var/logs/`。配置模板不得包含真实凭据，新增本机文件须核对忽略规则。
- 依赖与命令入口维护在 `pyproject.toml`；已有环境不因目录整理升级交易依赖。
- 离线测试不连接券商或发送订单；联网、模拟下单和实盘操作与单元测试分开，显式启动。
- 改动后运行相关离线测试；环境限制须如实记录，不将发送接口成功等同于设备收到通知。
- 目录职责调整时更新本文；架构说明保留设计原因与兼容限制，避免维护两份互相矛盾的约定。

