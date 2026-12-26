# 本机管理接口

管理台由本机服务提供。完整的请求字段、枚举、状态和返回值见 [gui/src/api.ts](../gui/src/api.ts)，执行入口见 [ajie/management.py](../ajie/management.py)。增加功能时同步改这两处和交互测试。

## 会话与状态

桌面端打开带临时令牌的地址。前端读取 `#token`，存入当前标签页的 `sessionStorage` 并清空地址片段。API 请求同源，使用 `X-Ajie-Token`。不要把管理地址或令牌发给别人。字体和脚本随安装包提供。

`GET /api/state` 提供当前实例的运行情况、设置、群、插件、预设、学习进度、指标和任务。`config` 中的设置按完整键名排列。比如 `wechat.account` 是微信账号，`llm.api_key` 是是否已配置密钥的布尔值。`fields` 声明控件类型、范围、应用方式和按群覆盖能力。`avatar` 是本机头像或空串。

`POST /api/action` 接收含 `action` 的 JSON 对象。成功返回操作结果，失败返回 4xx 或 5xx 和 `error` 字段。配置和预设写入带上读取时的 `revision`。群人格、记忆分别使用本条记录的版本。冲突时保留草稿，让用户先核对更新。密钥输入留空沿用原值，显式传 `null` 才清除。

## 增量刷新

首次打开、手动刷新和保存成功后读取完整的 `GET /api/state`。日常每 5 秒取 `GET /api/live?view=status`，与完整请求共用会话凭据。用 `X-Ajie-Profile`、`X-Ajie-Plugins`、`X-Ajie-Logs` 分别传上次取得的 `profile`、`plugin_version`、`log_version` 十进制值。三个值只用于刷新，保存冲突检测仍用 `revision`。

所有视图均返回当前运行、连接、错误、主题、重启提示及配置版本。未提供或已过期的 `profile` 会拿到完整状态，包括配置、头像、插件和日志。其余情况将返回的字段合并进上一次状态，未返回的字段保持不变。插件忙碌、错误等状态变化时返回完整插件列表。仅计数变化时，插件页按 `plugin_counts[插件名]` 合并 `handled`、`dropped` 和 `errors`。

| view | 额外数据 |
| --- | --- |
| status | 编辑、匿名评审、隐藏窗口等场景使用 |
| home、tasks | 指标与任务 |
| logs | 日志版本变化时返回最新日志 |
| rooms、memory | 群成员数及学习进度 |
| plugins | 运行中插件的计数 |
| backups | 当前备份清单 |
| media | 语音识别运行状态、可用群数和失败原因 |

切换视图后丢弃仍在途的旧视图响应。发现版本变化时保留用户手中未保存的输入，提交前需解决冲突。

## 启动和配置

- `start`、`stop`、`restart` 控制机器人。`reconnect` 请求运行线程重新连接微信，连接状态随后刷新。桌面关闭窗口后留驻托盘。`theme` 单独保存主题。
- `save` 只提交改动的字段。提供 `groups` 时传完整列表，保留每个群的启用状态和图片权限。即时、重载、重启和停机修改分别由 `live`、`reload`、`restart`、`stop` 标明。
- `plugin` 启停、重载、保存参数或移除本地插件。允许群与排除群独立于 `room_overrides`，分群参数清空后继承全局值。`enabled` 表示配置，`active` 表示当前运行情况。`install` 需要本机路径及 `trusted: true`，只用于用户已审查并明确选择的代码。

## 试聊和群人格

- `test_model` 测试已保存的模型连接。`chat` 接收 `text`、`history` 和可选的 `persona`。带草稿时使用该草稿，否则读取已保存的全局人格。只带最近 30 条试聊上下文，不写入群聊。页面切换人格后开启新的试聊。
- `persona_import` 在页面上用 `preview: true` 校验并装入草稿。`persona_export` 只返回已生效的全局昵称、设定和默认音色。`change_preset` 保存或删除本机预设，载入预设后还要保存才会启用。
- `room_persona` 读取群补充和历史版本。`preview_room_persona` 由学习模型生成草稿。`change_room_persona` 保存、启用历史版本或回退。`room_voice` 和 `change_room_voice` 管理群音色，传 `null` 恢复全局值。

## 记录、任务与迁移

- `people` 查询群成员。`person` 处理绑定、解绑、改名、别名和关系。别名前用 `+` 或 `-` 指定添加或移除。`memories` 可查看生效或停用的记忆，`memory_detail` 分页返回证据和修订。修改、停用、恢复分别用 `edit_memory`、`forget_memory`、`restore_memory`。`learn` 让已启动的学习插件处理积压。
- `task` 返回事件、分段用时、模型、工具和用量。群筛选按 `room` 的 ID 区分同名群。检查 `incomplete`、`pending_write` 和 `truncated` 确认证据完整程度。仅 `cancellable` 的任务可以尝试 `cancel`。`export_diagnostics` 返回本机导出位置。
- `media` 检查本机资源。`avatar` 接收内联图片，传空串清除。素材所在目录由 `save` 修改。
- `backup` 创建实例备份。`restore` 需要备份编号。`migrate` 需要旧目录 `path` 和布尔值 `preview`。预览会核对账号和数据库快照，并可能返回原曲库所在的 `song_folder`。用户勾选后才把它传给应用请求。恢复和应用导入都要先停止机器人。应用时重新核对来源，结果显示本次的 `details` 和迁移前备份编号 `rollback`。
