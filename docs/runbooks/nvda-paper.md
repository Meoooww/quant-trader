# NVDA 开盘区间突破（富途美股模拟盘）

仅在纽约交易日 **2026-11-30 和 2026-12-01** 开仓，两天合计最多买入 1 股、完成一轮。第一天无信号，第二天重新计算开盘区间。

| 环节 | 规则（美东时间） |
|---|---|
| 开盘区间 | 取 09:30 至 09:44 共 15 根完整一分钟线的最低价和最高价。缺分钟线或区间宽度为零就不交易。 |
| 买入 | 从 09:50 开始，完整 5 分钟线收盘价高于区间上沿，以新鲜卖一价限价买 1 股。如果卖一已到止盈目标则跳过。11:00 停止开仓。 |
| 止损 | 5 分钟收盘价回到上沿或以下，或者盘中买一价触及下沿，按买一价提交卖单。 |
| 止盈与到期 | 买一价达到「上沿＋区间宽度」时卖出。仍持仓则从 15:45 起尝试平仓。卖单未成交会撤单、确认后再尝试；停牌、断线或缺少新报价时可能无法当天卖出。 |
| 验收 | 按订单累计成交数量确认买卖各 1 股，核对账户持仓归零、没有未完成委托，最后状态为 `done`。模拟盘请看「委托」「持仓」和 CTA 日志。 |

换算新加坡时间，两晚均为 22:30 开盘、22:50 最早入场、次日 00:00 停止开仓、04:45 开始到期平仓。

## 启动

1. 在 Mac 登录富途 OpenD，准备美股模拟账户及 NVDA 实时盘口和一分钟 K 线权限。使用没有 NVDA 原持仓和挂单的模拟账户。
2. 在终端执行以下命令。SQLite 插件是本项目所用 CTA 引擎的启动依赖。

```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader
../.venv/bin/python -m pip install vnpy_sqlite
PYTHONPATH=src ../.venv/bin/python -m quant_trader --nvda-paper
```

3. 「系统 → 连接FUTU_PAPER」连接 OpenD，等待日志显示合约查询成功。
4. 「功能 → CTA策略」选择 `NvdaOpeningRangeStrategy`，实例名填 `NVDA_ORB`，合约填 `NVDA.SMART`。添加、初始化后，点击「启动」。打开窗口不会自动交易。已有实例直接初始化、启动即可。

策略代码在 [nvda_opening_range.py](../../src/quant_trader/strategies/nvda_opening_range.py)。专用网关锁定 US / SIMULATE。程序运行时处理行情和本地止损，请保持窗口及 OpenD 在线。买单超过 60 秒或达到入场截止时间会申请撤销，确认未成交后当天停止开仓。策略状态保存在 vn.py 配置目录的 `nvda_orb_20261130.json`。重启沿用已成交记录和订单号；如显示 `buy_intent` 或 `sell_intent`，代表上次发送结果不确定，先核对券商订单和持仓，程序会暂停发单。

## 全局运行日志与 2026-12-01 修复

全局日志位于 `/Users/a1-6/Documents/workplace/invest/quant-trader/logs/runtime.log`，
按天轮转，保留 14 份；包含 vn.py/CTA 日志、委托/成交/持仓事件、SDK 警告与错误、
每分钟事件循环心跳与策略健康状态、未捕获异常。仅从新启动的 UI 开始收集，不能补齐旧记录。
策略启动即保存状态；报价无效和等待条件也会记录。日志不提交 Git。

本次修复限于 quant-trader 的专用模拟网关：
- 美股报价支持带毫秒的时间并使用纽约时区。
- 不再要求美股盘口携带仅港股支持的服务器时间。使用本地盘口接收时刻，同时要求 5 秒内的有效美股报价；这不等于已验证交易所盘口延迟。
- 不存在报价时不发单，状态可从 BOOK_WAIT / HEALTH 日志判断。
- 修改后需要完整退出旧 vn.py，再重新启动、连接、初始化和启动策略，日期限制不变。

可用如下命令避免运行期间的空闲休眠（不改变系统电源设置）：
```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader
PYTHONPATH=src caffeinate -i ../.venv/bin/python -m quant_trader --nvda-paper
```
