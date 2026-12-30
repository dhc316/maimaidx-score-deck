# 后端来源与适配范围

dbmodels.py、cached_records.py、local_actions.py 由用户提供的 SDGB_usefultool 后端工作副本适配，保留原有业务结构、注释和字段。

上游项目：https://github.com/tatanakots/SDGB_usefultool_back

本次桌面适配：使用包内相对导入、桌面应用上下文和独立数据库，复用本地操作及存档查询；不复制旧库、会话密钥、设备配置或真实玩家样例。没有合并原网页服务器及未经验证的 live 通信实现。

本目录不额外声明对上游代码的许可授权；公开再分发时须核对上游许可与原作者要求。
