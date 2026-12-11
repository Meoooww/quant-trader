公开盘口允许匿名读取。查余额、校验订单、下单、查成交和撤单需要对应环境的账户和密钥。程序用币安官方 SDK 在本机签名，通过 HTTPS 调用现货 API。[官方 SDK](https://pypi.org/project/binance-sdk-spot/) · [接口权限](https://developers.binance.com/en/docs/products/spot/rest-api)

在这台 Mac 的项目目录运行。现有虚拟环境已安装 SDK，重建环境时执行安装命令。

```bash
cd /Users/a1-6/Documents/workplace/invest/quant-trader 
../.venv/bin/python -m pip install 'binance-sdk-spot==14.0.0'
```

## 获取配置

| 环境 | 密钥从哪里创建 | 本机配置段 | 资金 |
| --- | --- | --- | --- |
| 模拟盘 | 登录币安，进入 [Demo Trading](https://demo.binance.com/)，在模拟页面的账户菜单中打开 API Management，创建 HMAC 密钥 | `[demo]` | 模拟现货账户的虚拟资金 |
| 实盘 | 登录实际交易账户，在[实盘 API 管理](https://www.binance.com/en/my/settings/api-management)创建系统生成的 HMAC 密钥 | `[live]` | 该账户现货钱包的真实资产 |

要下单或撤单，给对应密钥启用现货交易权限，提现权限可以保持关闭。本项目的 `demo` 对应币安 Demo Trading，使用 `demo-api.binance.com`。实盘使用 `api.binance.com`。[币安模拟交易说明](https://github.com/binance/binance-spot-api-docs/blob/master/demo-mode/general-info_CN.md)

这台 Mac 已创建仅当前用户可读写的 `configs/local/binance-spot.toml`。用编辑器打开，把 API Key 和 Secret 分别填入相应小节的 `api_key` 和 `api_secret`。只用模拟盘时可留空实盘小节。这个文件已被 Git 忽略。新机器可从 `configs/examples/binance-spot.toml` 复制模板并设置权限为 `600`。