# 本机管理接口

管理台由本机服务提供。完整的请求字段、枚举、状态和返回值见 [gui/src/api.ts](../gui/src/api.ts)，执行入口见 [ajie/management.py](../ajie/management.py)。增加功能时同步改这两处和交互测试。

## 会话与状态

桌面端打开带临时令牌的地址。前端读取 `#token`，存入当前标签页的 `sessionStorage` 并清空地址片段。API 请求同源，使用 `X-Ajie-Token`。不要把管理地址或令牌发给别人。字体和脚本随安装包提供。

`GET /api/state` 提供当前实例的运行情况、设置、群、插件、预设、学习进度、指标和任务。`config` 中的设置按完整键名排列。比如 `wechat.account` 是微信账号，`llm.api_key` 是是否已配置密钥的布尔值。`fields` 声明控件类型、范围、应用方式和按群覆盖能力。`avatar` 是本机头像或空串。

`POST /api/action` 接收含 `action` 的 JSON 对象。成功返回操作结果，失败返回 4xx 或 5xx 和 `error` 字段。配置和预设写入带上读取时的 `revision`。群人格、记忆分别使用本条记录的版本。冲突时保留草稿，让用户先核对更新。密钥输入留空沿用原值，显式传 `null` 才清除。

## 增量刷新

首次打开、手动刷新和保存成功后读取完整的 `GET /api/state`。日常每 5 秒取 `GET /api/live?view=status`，与完整请求共用会话凭据。用 `X-Ajie-Profile`、`X-Ajie-Plugins`、`X-Ajie-Logs` 分别传上次取得的 `profile`、`plugin_version`、`log_version` 十进制值。三个值只用于刷新，保存冲突检测仍用 `revision`。

所有视图均返回当前运行、连接、错误、主题、重启提示及配置版本。未提供或已过期的 `profile` 会拿到完整状态，包括配置、头像、插件和日志。其余情况将返回的字段合并进上一次状态，未返回的字段保持不变。插件忙碌、错误等状态变化时返回完整插件列表。仅计数变化时，插件页按 `plugin_counts[插件名]` 合并 `handled`、`dropped`、`errors`、`messages_pending`、`borrowed`、`model_requests`、`last_callback_at` 和 `last_callback_ms`。未加载时省略运行中读数。最后一次消息回调的本机时刻和耗时在出现回调前为空，未完成消息含排队和执行中回调。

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
- `settings_history` 在打开修改记录时读取本机最近 100 次配置变更，返回 `records`。每次含本机带时区的 `time` 与 `items`，项目由 `key` 和可选的 `plugin` 标识。仅开关、内置数值和固定选项可含 `before`、`after`，未单独配置时值为 `null`。文本、账号与群范围只记字段名。记录按实际写入排序，自动回退时可看到写入和恢复两次变动。变更日志独立于普通日志级别，沿用本机保留期，不进诊断导出。
- 独立指令插件在 `fields` 中增加 `sender_scope` 和 `sender_ids`。将它们放到 `plugin` 保存请求的 `settings` 内。仅选「指定成员」时名单生效，维护者也要显式在名单内。名单包含本机账号资料，诊断包和修改记录均不包含账号值。
- `plugin` 启停、重载、保存参数或移除本地插件。允许群与排除群独立于 `room_overrides`，分群参数清空后继承全局值。`enabled` 表示配置，`active` 表示当前运行情况。`install` 需要本机路径及 `trusted: true`，只用于用户已审查并明确选择的代码。

## 初次设置和群公告

- `guide` 接受 `step`，可取 `welcome`、`profile`、`model`、`chat`、`wechat`、`ready`、`home`。进度按实例单独保存，完整状态的 `guide` 返回进入点。进入管理台用 `home`。设置保存和启动服务分别调用 `save`、`start`。
- `inspect_accounts` 仅在用户主动检测时取本机微信账号，返回 `accounts` 和 `message`。离线实例返回空列表。检测不绑定账号、不启停服务。
- `discover_models` 通过已保存的主接口和密钥请求模型列表，返回 `models` 字符串数组。结果只包含模型 ID。获取列表和试聊是独立操作。
- `notices` 按当前账号与启用群返回 `items` 和归档数量 `archived`。未绑定账号时只返回当前配置。用 `queued` 区分是否仍在启动配置中，再看 `status`。只有待发和明确未提交的记录会自动尝试。后台提交确认与群友实收分开记录。
- `notice_credits` 返回插件名到署名文字的映射 `credits`。保存草稿用 `save` 写 `notice_draft`、`notice_draft_room`、`notice_draft_plugins`，不会加入待发。停止服务后用 `maintenance.announcements` 数组设置启动公告，条目包含唯一的 `id`、`room`、`text` 和可选的有序 `plugins`。启动问候用 `maintenance.startup_greeting`，关闭传空对象。

## 试聊和群人格

- `test_model` 测试已保存的模型连接。`chat` 接收 `text`、`history` 和可选的 `persona`。带草稿时使用该草稿，否则读取已保存的全局人格。只带最近 30 条试聊上下文，不写入群聊。页面切换人格后开启新的试聊。
- `persona_import` 在页面上用 `preview: true` 校验并装入草稿。`persona_export` 只返回已生效的全局昵称、设定和默认音色。`change_preset` 保存或删除本机预设，载入预设后还要保存才会启用。
- `room_persona` 读取群补充和历史版本。`preview_room_persona` 由学习模型生成草稿。`change_room_persona` 保存、启用历史版本或回退。`room_voice` 和 `change_room_voice` 管理群音色，传 `null` 恢复全局值。

- `voice_choices` 返回本机已安装音色 `choices`。`people` 的 `fixed_voice` 表示管理员是否为该绑定成员指定语音。`change_member_voice` 接收 `room`、成员 `id`、`wxid` 和 `enabled`。变更时核对绑定，仅调整当前群的固定名单，保留个人偏好。

## 记录、任务与备份

- `people` 查询群成员。`person` 处理绑定、解绑、改名、别名和关系。别名前用 `+` 或 `-` 指定添加或移除。`memories` 可查看生效或停用的记忆，`memory_detail` 分页返回证据和修订。修改、停用、恢复分别用 `edit_memory`、`forget_memory`、`restore_memory`。`learn` 让已启动的学习插件处理积压。
- `task` 返回事件、分段用时、模型、工具和用量。群筛选按 `room` 的 ID 区分同名群。检查 `incomplete`、`pending_write` 和 `truncated` 确认证据完整程度。仅 `cancellable` 的任务可以尝试 `cancel`。`export_diagnostics` 返回本机导出位置。
- `media` 检查本机资源。`avatar` 接收内联图片，传空串清除。素材所在目录由 `save` 修改。
- `backup` 创建实例备份。`restore` 需要备份编号。恢复前必须停止服务。恢复会先保留一份当前资料的备份。

## 回复追踪

任务列表、首页最近回复和独立的「回复追踪」共用同一条任务 ID。所有读写都带群和任务标识，服务逐次校验当前账号、群、历史权限、历史代次和有效期。任何详情都不进入自动刷新的状态、诊断日志或浏览器持久存储。离开页面、切换任务或权限变化时清空原文。

- `trace_catalog` 接收可选的 `room`、显示时区日期 `day`、整数 `before`、布尔 `saved` 与 `reveal`。默认每页最多 40 条，`saved` 只查本机收藏、冻结、实收登记或待办。默认不带原文。授权后临时显示的 `question` 与 `answer` 各最多 96 字。首条正文缺文字或缺提交确认时留空，不由其他段替代。返回 `{tasks: Task[], next_before: number|null, notice: string, incomplete: boolean}`。从具体任务直接打开时无需先翻页。
- `trace_detail` 接收 `{room,id,reveal?:true,show_note?:true}`。默认只提供脱敏节点和现场可用性，点开本机原文才传 `reveal:true`。编辑待办只传 `show_note:true`，保持对话原文隐藏。返回 `{task: Task, flow: TraceFlow, scene: TraceScene, record: TraceRecord, incomplete: boolean, pending_write: boolean}`。
- `trace_mark` 接收 `{room,id,op}`。操作 `freeze` 固定当时的节点和可用现场，`good` 和 `issue` 一并冻结并加入本机优秀或问题评测集，`todo` 关联待办（可传 `note`，最多 200 字），`done` 完成待办，`forget` 清除此条冻结、评测、收件标记及待办。重复标注不新增副本。返回 `{message:string}`，随后重取详情。
- `trace_observe` 接收 `{room,id,observation:WechatObservation|null}`。仅登记发起人微信里同一条消息的实际记录，允许明确登记「未收到正文」。时间须在同一时区，写明精度。返回 `{message:string}`。缺少发起端记录时只计算后台区间。
- `trace_replay` 接收 `{room,id}`，用冻结材料隔离回放。返回 `{baseline:string,candidate:string,steps:{title:string,before:string|null,after:string|null,fixed:boolean}[],limits:string[]}`。不连接微信、外部模型或工具，不加载用户插件。原始内容只在本机显示。
- `trace_evaluate` 逐条接收已标注的 `{room,id}`，返回 `{compared:number,changed:number,missing:number,incomplete:boolean}`。只统计当前实现能重算且双方都有值的差异，固定输入与历史回执不计分。批量回放不返回原文。关闭弹窗或隐藏页面即停止后续读取。
- `trace_export` 接收 `{room,id}`。返回 `{path:string,message:string}`。只导出这条任务的脱敏时间、调用、结果、用量和缺口。诊断包不含原文、人物、群号、待办文字或可关联的外部标识。

```ts
type WechatObservation = {
  sent: string, first: string|null, complete: string|null, progress: string|null,
  precision: 'minute'|'second'|'millisecond', no_answer: boolean
}
type TraceRecord = {
  frozen_at: string|null, version: string|null, label: 'good'|'issue'|null,
  todo: 'open'|'done'|null, note: string, observation: WechatObservation|null
}
type TraceNode = {
  id: string, events: string[], parents: string[], lane: string,
  title: string, status: 'ok'|'failed'|'skipped'|'cancelled'|'pending'|'unknown',
  detail: string, at: string|null, start_ms: number|null, duration_ms: number|null,
  facts: {label:string,value:string}[]
}
type TraceFlow = {
  nodes: TraceNode[], gaps: {start_ms:number,duration_ms:number}[],
  markers: {kind:'start'|'progress'|'first'|'complete'|'last',title:string,at:string,ms:number,node:string}[],
  elapsed_ms: number|null, first_ms: number|null, complete_ms: number|null,
  outcome: string, warnings: string[]
}
type TraceScene = {
  state: 'off'|'missing'|'hidden'|'visible', partial: boolean,
  items: {event:string,kind:string,title:string,sections:{label:string,value:string}[]}[]
}
```

`TraceFlow` 使用后台单调时钟相对后台接收时间，标记的绝对时间采用带时区的 ISO 格式。发起人微信时间单列，由 `TraceRecord.observation` 给出，未知时保留空值。时长为 0 表示实际同刻，未知时为 null。节点通过 `events` 与现场的 `event` 对应，流程、瀑布和现场共用选中节点。仅在有依赖证据时给出 `parents`。重叠时间按并集计算，空白区域标未定位。未观察到的判断和交付一律不推测。


## 存储与权限

- `logs.trace` 依赖持久聊天记录和关闭每日清空。任务详情预算 `logs.trace_budget_mib` 默认 192 MiB，其中约三分之一分给数据库，其余留作事务、回滚及文件系统余量。按保留期和容量轮换，实际可查范围以现存记录为准。设置时不能小于现有库需要的空间，恢复较小的旧预算时按目标机库的实际需要提高。
- `logs.capture_scene` 默认关闭，授权后只在诊断写线程压缩和加密，再单独写入 `reply-scenes.sqlite3`。保留 64 个待写事件，每事件最多 48 Ki 字，查看单条原文上限 512 Ki 字。该库含本机收藏和标注，上限 32 MiB，另留事务空间。只保存允许的文本与已观察的结果，不记录请求头、密钥、隐藏推理或附件原件。
- 停止记录现场会清掉片段及冻结原文，保留手工标注、备注和收件登记。撤销历史或任务详情权限、停用群会清理对应范围。冻结沿用该条原记录的最早过期时间，不随重新标记续期。备份不含此库，恢复时清除旧实例的现场和标注。
