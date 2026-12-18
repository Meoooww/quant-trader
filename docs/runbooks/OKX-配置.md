
https://www.okx.com/zh-hans/trade-spot
同一个欧易账号可以进入模拟盘和实盘。每个环境分别创建一套凭据，每套包含 API Key、Secret Key 和创建时自己设置的 Passphrase。

| 环境 | 网页版创建入口 |
| --- | --- | 
| 模拟盘 | 登录后打开「交易 → 模拟交易」，确认页面显示「模拟交易」，再进入「个人中心 → 模拟交易 API → 创建模拟盘 API Key」。 | 
| 实盘 | 在常规账户页面点击右上角头像，进入「API 与连接 → 创建 API Key」，选择账户、填写备注名和 Passphrase，按用途选择权限并完成身份验证。 |

账户切换为合约模式： 模拟交易 → 交易设置（齿轮）→ 账户模式 → 合约模式

启用 IP 白名单：在这台 Mac 上运行下列命令，把返回的公网 IP 填入白名单。

   ```bash
   PYTHONPATH=src ../.venv/bin/python -c 'from quant_trader.network import http_session,load_proxy; print(http_session(load_proxy("okx.demo.network")).get("https://www.okx.com/cdn-cgi/trace",timeout=10).text)' | awk -F= '$1=="ip" {print $2}'
   ```

两处创建入口见[欧易 API 常见问题](https://www.okx.com/zh-hans/help/api-faq)。

### 写入配置

1. 在创建页面填写备注名，例如 `quant-trader-demo`。为这把 API Key 设置一个专用口令（Passphrase），保存到密码管理器。之后访问 API 时会用到这个口令。
2. 按本项目后续要下模拟单的用途，选择「读取」和「交易」。完成页面要求的身份验证，复制生成的 API Key 和 Secret Key。[OKX 凭据与权限说明](https://www.okx.com/docs-v5/en/#overview-api-key-creation)

   
3. 在 Mac 终端打开本机配置文件。

   ```bash
   cd /Users/a1-6/Documents/workplace/invest/quant-trader
   open -t configs/local/api.toml
   ```

4. 按下表把值填入文件已有的三个字段，保留英文引号并保存。真实凭据只保存在本机，该文件已被 Git 忽略。

   | 配置字段 | 填写内容 |
   | --- | --- |
   | `key` | 欧易在创建结果中显示的 **API Key** |
   | `secret` | 同一把密钥对应的 **Secret Key** |
   | `passphrase` | 第 1 步由你自己设置的 **Passphrase**。如果遗忘，需要重新创建密钥。 |

   文件格式示例：

   ```toml
   [okx.demo]
   key = "你的模拟盘 API Key"
   secret = "你的模拟盘 Secret Key"
   passphrase = "创建这把密钥时设置的口令"

   [okx.demo.original]
   key = "原 API Key"
   secret = "原 Secret Key"
   passphrase = "原密钥的口令"
   ```

   模拟盘命令从文件读取凭据时使用`[okx.demo]` 的三个字段。更新模拟密钥时编辑 `[okx.demo.original]` 上方的值即可。

   本机文件的 `[okx.demo.network]` 表可设置 `account_config_retries = 3`，允许值为 0 至 3，缺省为 3。修改后在网关进程下次启动时生效。可参考[配置模板](../../configs/examples/api.toml)。

   这个参数仅用于 `GET /api/v5/account/config`。遇到连接中断或超时时，网关在首次请求开始后的 8 秒内按递增间隔重新签名并发起重试。设为 3 时最多共请求 4 次。证书校验失败和交易所返回的错误直接上报。每次重试记入 `var/logs/runtime.log`，盯盘任务在查询最终失败时按原规则告警。下单回报未知时按原委托核对。
