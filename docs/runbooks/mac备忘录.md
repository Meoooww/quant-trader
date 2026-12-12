# mac备忘录

每天只读指定的 Apple 备忘录，通过现有 Pushover 通道发送。标题固定为“mac备忘录”，使用独立日程、消息类别及队列，不并入“每日通知”消息或看板。正文使用 Notes 提供的纯文本，保留换行；长文自动分条，不调用 AI、不操作资金、不修改原笔记，不解析图片或附件。

## 配置

在 `configs/local/daily-digest.toml` 的独立配置节填写：

```toml
[mac_notes]
enabled = false
note_name = "pushover"
note_id = ""
account = ""
folder = ""
send_time = "11:00"
timezone = "Asia/Shanghai"
retention_seconds = 86400
```

`note_name` 和 `note_id` 只填一个。名称需要唯一；同名时补充 `account`、`folder`，或使用唯一 ID。文件夹按名称匹配，嵌套目录中仍有多个匹配会报错。使用名称定位时，重命名笔记也需要更新配置；使用 ID 则不受改标题影响。受密码保护的笔记不读取。

`retention_seconds` 是 Pushover 接受消息后在设备上的保留秒数，`86400` 为 24 小时，`0` 为长期保留。此值随消息入队持久保存，重启和重试不会丢失，也不受 `setting.toml` 的同名类别默认值覆盖。修改配置仅影响新生成消息。iOS 通知中心的清理可能等到新通知到来才处理，见 [Pushover TTL 说明](https://pushover.net/api#ttl)。

Pushover 凭据继续使用同目录 `api.toml` 的 `[pushover]`；通知总开关是同目录 `setting.toml` 的 `[notifications].enabled`。`mac_notes.enabled`、时间及目标独立于文件根部的每日行情配置。后台每 15 秒重读配置，修改目标、时间或过期秒数无需重启。

## 预览与启动

在已登录的 Mac 终端、仓库根目录运行：

```bash
# 仅本机预览，不推送。首次可能要求允许终端或 Python 控制备忘录。
PYTHONPATH=src ../.venv/bin/python -m quant_trader mac-notes preview

# 确认目标后将 mac_notes.enabled 改为 true，再安装并启动独立后台服务。
../.venv/bin/python scripts/mac_notes.py start
../.venv/bin/python scripts/mac_notes.py status
../.venv/bin/python scripts/mac_notes.py stop
```

如果终端预览可用但后台报无权限，需要为实际后台执行程序授予“系统设置 → 隐私与安全性 → 自动化 → 备忘录”权限；终端与后台的授权不一定相同。读取失败时检查状态及日志，不改用 Notes 私有数据库。

```bash
# 手动发送：每次读取最新正文并建立新消息，不受自动开关/日程限制。
PYTHONPATH=src ../.venv/bin/python -m quant_trader mac-notes send --wait 30
```

`--config PATH` 指定包含 `[mac_notes]` 的业务配置文件。后台服务名为 `local.quant-trader.mac-notes`。新增该配置节前需更新并重启旧版每日通知进程，否则旧版的严格配置校验会拒绝新字段。

## 恢复与核验

每天按本地日期去重，已入队后更改笔记或重启不会再次自动生成当天消息；手动发送独立计数。休眠恢复后，只在已过配置时间且当天尚未入队时补发当天内容，不补历史日期。读取跨越午夜时丢弃本次结果，下一次按新一天的日程处理。

正文与所有分条在同一事务中入队。读取失败、重名、锁定或没有文字时不发送，不占用当天名额。发送失败沿用队列最多 5 次重试；已成功分条不重发。自动消息在入队后 1 小时或本地午夜（先到为准）过期，不再发送；手动消息的队列有效期为 1 小时。队列有效期与设备上的 `retention_seconds` 分开。

本地去重无法保证 Pushover 服务端恰好一次：服务接受但回包丢失时，重试可能再次提醒。`accepted` 仅代表 Pushover 已接受，需要另行核对设备是否收到。

| 路径（相对 `var/`） | 内容 |
| --- | --- |
| `services/mac-notes/main/` | 后台启动清单、运行锁和状态 |
| `services/notifications/mac-notes/notifications.sqlite3` | 正文、分条、回执及失败原因 |
| `logs/mac-notes.stdout.log` / `mac-notes.stderr.log` | 后台输出和错误 |
| `logs/runtime.log` | 通知生成和投递日志 |

本机正文依赖用户维护和 iCloud 同步，不等同于实时账户余额。正文会进入本地通知记录、日志和 Pushover。队列沿用现有保留规则：超过 14 天的已接受/过期记录可清理，失败记录保留排查；手机过期时间不控制本地记录删除。
