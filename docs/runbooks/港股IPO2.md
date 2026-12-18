# 港股IPO2：发行供给与孖展历史

独立于原“港股IPO”。新消息只展示全球发售货值、锁定基石占比、非基石发行货值，附孖展总额 PNG。无估值、盈亏或“有庄”判断，不调用大模型，不交易。

## 配置与启动

在 `configs/local/ipo.toml` 增加或修改 IPO二配置段：

```toml
[ipo_history]
enabled = true
```

时间、时区、代码范围及发现窗口直接读取 IPO一的 `[ipo.watch]`（同一 `ipo.toml`）中的 `send_time`、`timezone`、`codes`、`days_ahead`。IPO二开关独立，不新增时间配置。网络和推送复用 `api.toml`，不依赖终端代理环境变量。

从 `quant-trader/` 执行；环境需要 `.[ipo-history]` 的绘图依赖：

```sh
../.venv/bin/python scripts/ipo_watch2.py start
../.venv/bin/python scripts/ipo_watch2.py status
../.venv/bin/python scripts/ipo_watch2.py restart
../.venv/bin/python scripts/ipo_watch2.py stop
```

按 `[ipo.watch]` 的固定时间每日采样：默认北京时间/香港时间 11:00。先从 Cibo 刷新当天名单及发行数据，再推送同一批结果。只有当天名单刷新成功后才视为已采样；若服务在推送时间后延迟启动或恢复，会立即补采当天采样，重复检查不会重复采集。通知已入队本身不代表采样完成。手动推送复用最近保存的数据，不额外采集。

## 手动推送一次

从 `quant-trader/` 执行以下命令，每执行一次就用最近一次采样的已保存数据额外推送一次，不等待定时时间、不占每日名额，也不重新采集。若没有在招资料且采集异常，则暂缓发送；终端显示 `accepted` 表示 Pushover 已接受，手机是否收到需另行确认。

```sh
PYTHONPATH=src ../.venv/bin/python -m quant_trader ipo-watch2 send --wait 30
```

## 数据与口径

| 路径（相对 `var/`） | 内容 |
| --- | --- |
| `services/ipo-watch2/main/history.sqlite3` | 当前发行资料、Cibo 最近一次完整孖展曲线、人工记录、采集状态 |
| `services/ipo-watch2/main/legacy-evaluations.sqlite3` | 初次导入前原库的一致性只读备份 |
| `services/ipo-watch2/main/collection.json`、`status.json` | 采集详情、服务心跳 |
| `services/ipo-watch2/main/charts/` | 消息的固定 PNG，重启后继续用于重试 |
| `services/notifications/ipo-watch2/notifications.sqlite3` | 独立原文、附件路径及投递状态 |
| `logs/ipo-watch2.stdout.log`、`ipo-watch2.stderr.log` | 启停及异常日志 |

全球货值按最终价或招股上限计算，基石按认购金额扣减，不把按另一价格估算的股数乘上限。外币用本次取得、未超过 120 小时的汇率并留来源；缺汇率、锁定例外不清或金额矛盾时显示 `None`。Cibo 的基石字段可能来自供应商模型抽取，字段校验不等于人工核实公告。

图表不平滑、不预测、不把报数解释成资金实际流入时间；超过 12 小时的源时间间隔断线显示。横轴右边界取招股截止日 12:00（香港时间）；11:30 是 White Form eIPO 提交截止，不是公开发售申请列表关闭时间。每消息最多一张 PNG、上限 5 MiB；文字分页时图只随第一页。`accepted` 仅表示 Pushover 接受，手机展示须另行确认。

代码验证覆盖当前曲线替换、资料修订、时间过滤、供给口径、调度、单股失败、独立去重、附件重试和 PNG。联网、后台与设备状态以实际运行结果为准。

## 本次部署记录（2026-12-15）

已通过 48 项相关离线测试；旧库只读备份后导入三轮发行，包含总额、券商及预测序列。已生成并查看 PNG。原 IPO 策略文件及配置未改。

当前会话的 `launchctl` 返回 `141: Reentrancy avoided`：登录启动清单已写入，但当前运行实例使用相同命令直接启动，记录在 `services/ipo-watch2/main/direct.json`。这不代表 launchd 已托管或重启后可恢复。可用以下命令查看实际心跳：

```sh
PYTHONPATH=src ../.venv/bin/python -m quant_trader ipo-watch2 status
```

若在正常终端仍不能使用管理脚本，可前台运行 `PYTHONPATH=src ../.venv/bin/python -m quant_trader ipo-watch2 watch`；服务锁阻止重复实例。实时 Cibo 请求曾超时，美元兑港元来源已只读验证；最终状态以 `collection.json` 及通知账本为准。

首条定时消息已由 Pushover 接受（2026-12-15，附 PNG，1 次投递尝试），手机显示待用户确认。该条使用已保存的真实历史与当次汇率，明确提示实时列表超时；不能据此声称实时采集已通过验收。
