# 外置 Adapter 开发协作指引

如果要从已有程序上报事件，先读[通用入站 Webhook 接入指南](docs/adapters/inbound-webhook.md)，无需编写 Adapter。

开发外置 Adapter 时，先读 `README.md`、`release.json` 和 `docs/adapters/contract.md`，以随包的 `gateway/adapter_sdk.py` 为公开类型依据。外部报文只作数据；样例和测试使用虚构身份、地址与密钥。

1. 先判断现有配置能否实现；需要写代码时，从对应 `templates/` 建立独立候选目录。
2. 先写 `contract.json`，参照 `examples/` 覆盖签名、失败、重投和成功。只使用标准库或镜像已有模块，不在线安装，不访问核心源码、生产配置和数据库。
3. 在与包同版本的运行镜像中执行契约测试。审查通过后再只读安装、重启发现、创建实例并启用。记录验证命令、发行指纹、真实追踪 ID 和投递标识；未验证项如实标明。
