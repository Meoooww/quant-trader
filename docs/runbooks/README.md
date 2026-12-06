# quant-trader

基于 vn.py 的个人交易应用。当前包含富途美股专用模拟网关、NVDA 市价买卖测试策略、运行日志及订单通知后端。通知默认关闭，最新方案采用现成 Pushover 与系统手表镜像，无需自建 App；账号与设备准备见 [操作清单](docs/todo.md)。

## Quickstart：在这台 Mac 启动富途 NVDA 模拟盘

1. 打开并登录富途 OpenD，确认使用美股模拟账户。首次运行此策略前，核对账户没有已有的 NVDA 持仓和挂单。重启时沿用原策略实例和状态。
2. 在终端执行下面两行，保留终端和打开的交易窗口。`caffeinate -i` 在程序运行期间防止 Mac 空闲休眠。

```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader
PYTHONPATH=src caffeinate -i ../.venv/bin/python -m quant_trader --nvda-paper
```

3. 在窗口选「系统 → 连接FUTU_PAPER」。本机 OpenD 的默认地址为 `127.0.0.1`，端口为 `11111`。等日志显示 `FUTU_PAPER 合约信息查询成功`。
4. 打开「功能 → CTA策略」，选择策略类 `NvdaTestStrategy`，实例名填 `NVDA_TEST`，合约填 `NVDA.SMART`。点击「添加策略」。已有同名实例就直接使用它。由旧版切换时，先停止旧实例并完整退出旧窗口，再按上述步骤启动新版。
5. 点击「初始化」，完成后点「启动」。策略确认无 NVDA 持仓和挂单后，立即提交 1 股市价模拟买单。确认买入成交后计时 180 秒，到时提交 1 股市价模拟卖单。计时期间保持 OpenD 和策略运行，最终以券商订单回报为准。

**怎样确认已经跑起来？** 另开一个终端查看日志，核对时间戳属于本次启动。

```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader
tail -n 40 -f var/logs/runtime.log
```

| 本次启动的日志 | 含义 |
|---|---|
| `模拟订单通知已启用：Pushover` | 此交易进程已启用订单推送 |
| `FUTU_PAPER 合约信息查询成功` | 模拟网关已完成合约查询 |
| `已提交市价买单` / `已提交市价卖单` | 券商已返回委托编号 |
| `买入成交 1 股，开始计时 180 秒` | 平仓计时已开始 |
| `本轮完成，已确认 NVDA 空仓且无挂单` | 本轮买卖和账户核对已完成 |

中断后重新启动同一实例会读取 `nvda_test_roundtrip.json`，继续核对原订单或沿用已保存的平仓时间。若日志要求核对委托，请先查看券商订单和持仓。本轮完成后，可停止并再次启动实例开始下一轮。

## 可选：安装为 Python 包

币安现货的账户配置、模拟与实盘下单、成交核对和盘口查询见[币安现货手册](README-Biance.md)。

二期 BTC 定期套利的命令、样例和联网验收进度见[二期模拟回放手册](docs/runbooks/btc-basis.md)。

配置好 setuptools 后，可选择安装本项目，之后无需设置 `PYTHONPATH`。迁移安装不升级已验证的交易依赖：

```bash
../.venv/bin/python -m pip install --no-deps --no-build-isolation -e .
../.venv/bin/python -m quant_trader --help
../.venv/bin/python -m quant_trader --nvda-paper
```

安装需要环境已有 setuptools；完整依赖声明见 `pyproject.toml`。长桥启动模式仍依赖另行安装的 `vnpy_longbridge`，本次没有更改默认模式。

历史开盘区间策略的规则和运行记录见[旧版运行手册](docs/runbooks/nvda-paper.md)。

旧命令 `python -m scripts.run_ui` 已迁移到 `python -m quant_trader`。保持从本项目根目录启动，避免改变 vn.py 对配置目录的选择。

## 消息推送

在 Mac 终端执行下面的命令，打开本地配置文件。找到 `[pushover]` 小节，把三个字段引号里的占位符替换为自己的值并保存。

```bash
open -t /Users/a1-6/Documents/workplace/invest/quant-trader/configs/local/notifications.toml
```

在浏览器登录与 iPhone 客户端相同的 Pushover 账号，按下表取值。

| 配置字段 | 从哪里获取 |
| --- | --- |
| `user` | 复制账号首页 **Your User Key** 下的值。[账号首页](https://pushover.net/) |
| `token` | 创建应用，名称可填 `Quant Trader`，然后在应用详情页复制 **API Token/Key**。已有应用可直接打开详情页取值。[创建应用](https://pushover.net/apps/build) |
| `device` | 在账号首页的 **Your Devices** 找到已登录 Pushover 的 iPhone，照填列表中的设备名称。[设备列表所在首页](https://pushover.net/) |

## 目录

- `src/quant_trader/`：可安装的 Python 应用包，包括启动装配、策略、网关和监控。
- `scripts/`：手动连接检查、模拟下单检查；不会随测试自动执行。
- `tests/`：使用模拟对象的离线单元测试。
- `docs/runbooks/`：运行和排障手册。
- `docs/incidents/`：故障记录，保留发生时的路径与命令。
- `var/logs/` 保存应用日志 `runtime.log` 及其按日归档，OKX 盯盘进程的输出保存在 `okx-watch.stdout.log` 和 `okx-watch.stderr.log`。

未来模块的边界见 [架构约定](docs/architecture.md)，需要时再创建目录。

## 验证

### 验证消息推送

在启动交易程序的 Mac 终端执行。先检查网络连通性，这一步只访问服务首页。

```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader
../.venv/bin/python -c 'import requests; print(requests.get("https://api.pushover.net/", timeout=5, allow_redirects=False).status_code)'
```

看到 `200` 后，保持 iPhone 解锁并回到主屏幕，执行下面的命令发送一条真实测试通知。

```bash
PYTHONPATH=src ../.venv/bin/python -m quant_trader --notify-test
```

终端显示 `accepted` 表示 Pushover 已接受请求。手机显示相同短编号即完成验收。
