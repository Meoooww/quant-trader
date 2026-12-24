# mac备忘录
**首次使用：**在 Mac 的[系统设置 → 隐私与安全性 → 自动化](https://support.apple.com/en-au/guide/mac-help/mchl07817563/mac)中，允许实际发起读取请求的应用访问「备忘录」。此功能不需要开启完全磁盘访问权限或辅助功能权限。

## 授权与启动

在已登录的 Mac 上打开终端，从 `quant-trader` 仓库根目录执行。先在 `configs/local/daily-digest.toml` 的 `[mac_notes]` 中填写 `note_name` 或 `note_id`（二选一）。如果「自动化」里还没有对应的应用，先运行下面的预览；弹窗询问是否允许控制「备忘录」时，点「允许」。

```bash
# 仅读取并预览正文，不发送通知。
PYTHONPATH=src ../.venv/bin/python -m quant_trader mac-notes preview
```

确认预览读到了目标笔记后，将 `[mac_notes]` 的 `enabled` 改为 `true`，再启动服务：

```bash
../.venv/bin/python scripts/mac_notes.py start
../.venv/bin/python scripts/mac_notes.py status
```

终端预览成功只验证了终端的读取权限。如果后台仍报自动化权限错误，查看服务状态和 `var/logs/mac-notes.stderr.log`，按系统提示为实际发起请求的应用授权。

## 验证

```bash
# 手动发送：每次读取最新正文并建立新消息，不受自动开关/日程限制。
PYTHONPATH=src ../.venv/bin/python -m quant_trader mac-notes send --wait 30
```

`--config PATH` 指定包含 `[mac_notes]` 的业务配置文件。后台服务名为 `local.quant-trader.mac-notes`。新增该配置节前需更新并重启旧版每日通知进程，否则旧版的严格配置校验会拒绝新字段。
