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
| `src/quant_trader/notifications/` | 通知事件、去重、待发记录与重试；`channels/` 放发送通道 |
| `src/quant_trader/execution/` | 跨策略执行协调、订单核对 |
| `src/quant_trader/risk/` | 下单前限制与交易暂停规则 |
| `src/quant_trader/portfolio/` | 组合目标和资金分配 |
| `src/quant_trader/data/` | 行情、新闻采集及标准化代码 |
| `src/quant_trader/backtesting/` | 回测装配与评估 |
| `clients/watch/` | watchOS 客户端工程 |
| `scripts/` | 手动检查、安装、维护脚本，不承载核心业务 |
| `tests/` | 按被测模块组织的测试 |
| `configs/examples/` | 可提交的配置模板 |
| `configs/local/` | 本机配置与凭据，不提交 Git |
| `docs/runbooks/` | 启动、排障、验收手册 |
| `docs/incidents/` | 故障记录，保留发生时的路径和命令 |
| `research/` | 实验与 Notebook |
| `var/` | 新增运行数据、通知数据库和报告，不提交 Git |
| `logs/` | 现有日志的兼容位置，不提交 Git |

表中包含未来模块，只在有实际代码或文件时创建目录。不要为了目录完整添加空模块，也不要把核心业务塞进通用的 `utils.py` 或辅助脚本。

## 模块边界

- 业务代码放入 `quant_trader` 包，使用包导入；从仓库根目录按 README 启动。
- 复用 vn.py 的事件引擎、基础订单管理和回测能力，仅实现本项目需要的扩展。
- 策略负责交易意图，网关负责券商通信；引入风控时统一接入执行路径。
- 通知订阅执行事件，后台发送；策略和券商事件回调内不直接执行推送网络请求。
- 模拟盘与实盘复用策略，通过配置区分环境和账户；运行数据按环境、账户、策略实例隔离。
- 自有改造留在本仓库，不因增加业务功能直接修改相邻的上游框架仓库。

## 修改与验证

- 结构调整同步更新导入、测试和启动文档，不顺带修改策略参数、交易日期或下单行为。
- 保留现有 vn.py 策略状态、锁文件和 CTA 配置路径；迁移状态需单独核对账户、持仓及未完成订单。
- 已有日志保留 `logs/`；新增运行产物使用 `var/`。配置模板不得包含真实凭据，新增本机文件须核对忽略规则。
- 依赖与命令入口维护在 `pyproject.toml`；已有环境不因目录整理升级交易依赖。
- 离线测试不连接券商或发送订单；联网、模拟下单和实盘操作与单元测试分开，显式启动。
- 改动后运行相关离线测试；环境限制须如实记录，不将发送接口成功等同于设备收到通知。
- 目录职责调整时更新本文；架构说明保留设计原因与兼容限制，避免维护两份互相矛盾的约定。
