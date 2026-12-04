# quant-trader · OKX 模拟交易

## 模拟盘和实盘的 API Key 从哪里获取

同一个欧易账号可以进入模拟盘和实盘。每个环境分别创建一套凭据，每套包含 API Key、Secret Key 和创建时自己设置的 Passphrase。

| 环境 | 网页版创建入口 |
| --- | --- | 
| 模拟盘 | 登录后打开「交易 → 模拟交易」，确认页面显示「模拟交易」，再进入「个人中心 → 模拟交易 API → 创建模拟盘 API Key」。 | 
| 实盘 | 在常规账户页面点击右上角头像，进入「API 与连接 → 创建 API Key」，选择账户、填写备注名和 Passphrase，按用途选择权限并完成身份验证。 |

账户切换为合约模式： 模拟交易 → 交易设置（齿轮）→ 账户模式 → 合约模式

启用 IP 白名单：在这台 Mac 上运行下列命令，把返回的公网 IP 填入白名单。

   ```bash
   curl --proxy http://127.0.0.1:7890 -fsS --max-time 10 https://www.okx.com/cdn-cgi/trace | awk -F= '$1=="ip" {print $2}'
   ```


两处创建入口见[欧易 API 常见问题](https://www.okx.com/zh-hans/help/api-faq)。

## Quickstart：在这台 Mac 配置 OKX 模拟盘

1. 在创建页面填写备注名，例如 `quant-trader-demo`。为这把 API Key 设置一个专用口令（Passphrase），保存到密码管理器。之后访问 API 时会用到这个口令。
2. 按本项目后续要下模拟单的用途，选择「读取」和「交易」。完成页面要求的身份验证，复制生成的 API Key 和 Secret Key。[OKX 凭据与权限说明](https://www.okx.com/docs-v5/en/#overview-api-key-creation)

   
3. 在 Mac 终端打开本机配置文件。

   ```bash
   cd /Users/a1-6/Documents/workplace/invest/quant-trader
   open -t configs/local/okx-demo.toml
   ```

4. 按下表把值填入文件已有的三个字段，保留英文引号并保存。真实凭据只保存在本机，该目录已被 Git 忽略。

   | 配置字段 | 填写内容 |
   | --- | --- |
   | `key` | 欧易在创建结果中显示的 **API Key** |
   | `secret` | 同一把密钥对应的 **Secret Key** |
   | `passphrase` | 第 1 步由你自己设置的 **Passphrase**。如果遗忘，需要重新创建密钥。 |

   文件格式示例：

   ```toml
   key = "你的模拟盘 API Key"
   secret = "你的模拟盘 Secret Key"
   passphrase = "创建这把密钥时设置的口令"

   [original]
   key = "原 API Key"
   secret = "原 Secret Key"
   passphrase = "原密钥的口令"
   ```

   模拟盘命令从文件读取凭据时使用顶部的三个字段。更新模拟密钥时编辑 `[original]` 上方的值即可。

## 验证

在同一个终端运行只读的账户检查。它会读取模拟账户的交易权限所覆盖的品种、费率、挂单及持仓。

```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader
HTTPS_PROXY=http://127.0.0.1:7890 PYTHONPATH=src ../.venv/bin/python -m quant_trader --btc-demo check
```

| 终端结果 | 怎样判断 |
| --- | --- |
| 显示 `spot`、`contract`、`currency`、费率，最后显示「现有挂单 …，合约持仓 …」 | 私有账户查询成功，三项凭据已生效。数字是本次查询的实际记录数。 |
| 提示缺少 `OKX_DEMO_KEY` 等凭据 | 核对 TOML 已保存且三项齐全。如果终端以前设置过 `OKX_DEMO_KEY`、`OKX_DEMO_SECRET` 或 `OKX_DEMO_PASSPHRASE`，先用 `unset OKX_DEMO_KEY OKX_DEMO_SECRET OKX_DEMO_PASSPHRASE` 清除，再用文件配置重试。 |
| 提示账户需要单向持仓或 USDC 结算 | 在欧易**模拟账户**中核对持仓模式为「单向持仓」，账户模式为「合约模式」或「跨币种保证金模式」，USD 本位合约的结算币为 USDC。 |

若只想先检查网络，可以运行 `PYTHONPATH=src ../.venv/bin/python -m quant_trader --btc-demo quote`。这条命令读取公开盘口，验证凭据请使用上面的 `check`。账户检查通过后，模拟开仓、成交核对及手表验收步骤见[二期运行手册](docs/runbooks/btc-basis.md)。

## 持续盯盘与三天复盘

用浏览器打开[本机模拟盘监控页](var/btc-basis/watch/dashboard.html)，可以查看策略心跳、账户权益、可用余额、最近开仓判断和套利成交。页面每 20 秒刷新。关闭浏览器后，后台任务继续运行。

后台任务每轮检查后等待 60 秒。已持有组合时核对原委托和账户，空仓时按 1,000 美元等值资金上限、可用 USDC 和盘口深度比较预计净收益与短债。每小时保存 OKX 模拟交易账户的美元总权益和各币种估值，第一次策略成交前的快照作为本轮起点。三天后发送账户权益差额和策略成交笔数。原有 BTC、ETH 和 OKB 的价格波动也计入账户权益差额。

在本机登录且联网、代理可用时运行。启动和停止命令管理当前用户的 macOS LaunchAgent。停止盯盘后已有模拟持仓仍在账户中。

```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader
../.venv/bin/python scripts/okx_watch.py status
../.venv/bin/python scripts/okx_watch.py stop
../.venv/bin/python scripts/okx_watch.py start --days 7
```
http://127.0.0.1:18765/

依次按需选择查看、停止或启动。设定期限过后，任务停止开新仓，继续核对账本内已有仓位，持仓差异或到期交割需人工核对。Pushover 发送启动状态、成交及异常、每天一次的状态消息和三天权益对比。详细持仓和权益快照保存在对应模拟账户的 SQLite 账本中。
