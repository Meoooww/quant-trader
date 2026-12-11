## 消息推送

三期每日信息通知见[每日通知手册](每日通知.md)：自动抓取三地 IPO、配置其他名单、预览行情、定时推送及查看独立看板板块；重点由用户指定，不做投资判断。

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