# quant-trader

基于 vn.py 的个人交易应用。当前包含富途美股专用模拟网关、NVDA 开盘区间策略和运行日志；通知功能尚未实现。

## 安装与启动

在 `quant-trader/` 下，使用已有的上级 `.venv`。当前环境可直接从源码启动：

```bash
PYTHONPATH=src ../.venv/bin/python -m quant_trader --help
PYTHONPATH=src ../.venv/bin/python -m quant_trader --nvda-paper
```

配置好 setuptools 后，可选择安装本项目，之后无需设置 `PYTHONPATH`。迁移安装不升级已验证的交易依赖：

```bash
../.venv/bin/python -m pip install --no-deps --no-build-isolation -e .
../.venv/bin/python -m quant_trader --help
../.venv/bin/python -m quant_trader --nvda-paper
```

安装需要环境已有 setuptools；完整依赖声明见 `pyproject.toml`。长桥启动模式仍依赖另行安装的 `vnpy_longbridge`，本次没有更改默认模式。

详细操作见 [模拟盘运行手册](docs/runbooks/nvda-paper.md)。打开窗口不自动交易。现有 NVDA 策略仅在纽约交易日 2026-11-30 和 2026-12-01 开仓，整理目录不改变日期、仓位或下单规则。

旧命令 `python -m scripts.run_ui` 改为 `python -m quant_trader`。保持从本项目根目录启动，避免改变 vn.py 对配置目录的选择。现有进程无需因为本次整理重启。

## 目录

- `src/quant_trader/`：可安装的 Python 应用包，包括启动装配、策略、网关和监控。
- `scripts/`：手动连接检查、模拟下单检查；不会随测试自动执行。
- `tests/`：使用模拟对象的离线单元测试。
- `docs/runbooks/`：运行和排障手册。
- `docs/incidents/`：故障记录，保留发生时的路径与命令。
- `logs/`：已有运行日志，不提交 Git，本次保留位置。

未来模块的边界见 [架构约定](docs/architecture.md)，需要时再创建目录。

## 验证

在项目根目录执行（已安装时可省略 `PYTHONPATH`）：

```bash
PYTHONPATH=src ../.venv/bin/python -m unittest discover -s tests -v
```

测试不连接 OpenD、不发送订单。vn.py 导入时默认尝试写入自己的日志目录，运行环境需要有该目录的写权限。
