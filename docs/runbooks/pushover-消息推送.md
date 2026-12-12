## 消息推送

### Pushover 网络权限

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

### 配置写入

通道凭据放在 `configs/local/api.toml`；总开关和类别保留期分别是 `configs/local/setting.toml` 中的 `[notifications].enabled` 与 `[notifications.retention_seconds]`。

`[pushover]` 可设置 `proxy = "http://127.0.0.1:7890"`，让终端和后台推送使用同一显式代理；不继承当前进程的代理环境变量。空字符串表示直连，省略则沿用环境变量。修改后重启相关推送进程。`pending error=network_error` 表示尚未成功，先检查代理与网络；不能把 `queued` 当作服务已接受。
三期每日信息通知见[每日通知手册](每日通知.md)：自动抓取三地 IPO、配置其他名单、预览行情、定时推送及查看独立看板板块；重点由用户指定，不做投资判断。

在 Mac 终端执行下面的命令，打开本地配置文件。找到 `[pushover]` 小节，把三个字段引号里的占位符替换为自己的值并保存。

```bash
open -t /Users/a1-6/Documents/workplace/invest/quant-trader/configs/local/api.toml
```

在浏览器登录与 iPhone 客户端相同的 Pushover 账号，按下表取值。

| 配置字段 | 从哪里获取 |
| --- | --- |
| `user` | 复制账号首页 **Your User Key** 下的值。[账号首页](https://pushover.net/) |
| `token` | 创建应用，名称可填 `Quant Trader`，然后在应用详情页复制 **API Token/Key**。已有应用可直接打开详情页取值。[创建应用](https://pushover.net/apps/build) |
| `device` | 在账号首页的 **Your Devices** 找到已登录 Pushover 的 iPhone，照填列表中的设备名称。[设备列表所在首页](https://pushover.net/) |




## 验证

### 验证消息推送

在启动交易程序的 Mac 终端执行。先检查网络连通性，这一步只访问服务首页。

```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader
../.venv/bin/python -c 'import requests; print(requests.get("https://api.pushover.net/", timeout=5, allow_redirects=False).status_code)'
```

看到 `200` 后，保持 iPhone 解锁并回到主屏幕，配置好每日通知名单后，执行下面的命令抓取并手动发送一份真实每日通知。该命令不下单，也不占用定时通知当日的去重编号。

```bash
PYTHONPATH=src ../.venv/bin/python -m quant_trader daily-digest send --wait 15
```

终端显示 `accepted` 表示 Pushover 已接受请求。手机显示相应通知内容后再确认设备验收。

### 清空pushover消息

Pushover 没有提供清空手机已收消息的发送端 API，无法用终端命令清空；请在手机 Pushover App 内删除。
