# 本机管理接口

页面从入口 URL 的 #token=... 取得会话令牌，存入 sessionStorage，及时清掉片段。所有请求都带 X-Ajie-Token，同源且禁止跨域。GET /api/state 返回下列 State。POST /api/action 的请求体是 {action:"...",...}，成功直接返回结果对象 {message?:string,...}。失败以 4xx/5xx 返回 {error:string}。请求成功后前端刷新 state，每 5 秒增量轮询状态，注意保留正在编辑的表单。轮询错误时显示离线，避免循环弹窗。无需 WebSocket。不要加载外部字体或外部脚本。

```ts
type Field = {key:string,label:string,type:'bool'|'text'|'number'|'select'|'secret'|'textarea'|'list'|'path'|'json',group?:string,help?:string,apply:'live'|'reload'|'restart',min?:number,max?:number,step?:number,options?:string[],default?:unknown}
type Plugin = {name:string,title:string,description:string,version:string,source:'builtin'|'local',category:string,enabled:boolean,active:boolean,state:string,error:string,missing:string[],requires:string[],handled:number,dropped:number,errors:number,fields:Field[],settings:Record<string,unknown>,include_rooms:string[],exclude_rooms:string[]}
type Task = {id:string,time:string,stage:string,status:string,duration_ms:number|null,room:string,summary:string,model?:string}
type State = {
  profile:number,plugin_version:number,log_version:number,
  version:string,configured:boolean,revision:string, running:boolean,connected:boolean,mode:'wechat'|'offline',
  theme:'system'|'light'|'dark',
  account:string,started_at:string|null, error:string,avatar:string, data_dir:string,
  config:Record<string,unknown>,fields:Field[], groups:{id:string,name:string,enabled:boolean,members:number}[],
  plugins:Plugin[], tasks:Task[], logs:{time:string,level:string,message:string}[],
  metrics:{messages:number,replies:number,tokens:number,p50_ms:number|null,trend:{time:string,messages:number,replies:number}[]},
  learning:{enabled:boolean,pending:number|null,last_success:string,error:string}, backups:{id:string,time:string,size:number}[],
  restart_required:boolean
}
```

config 与 settings 均为平铺键，内容示例是 {"wechat.account":"wxid_demo","wechat.owner":"wxid_owner","llm.model":"agy-tui/gemini-helium","llm.api_key":true,"persona.name":"A 姐"}。密钥只返回是否配置。list 为字符串数组，json 为对象或数组，number 为数，bool 为布尔。avatar 为可直接用在 img 的内联图片或空串。field.group 用于分区，可选值 微信、模型、人格、聊天、记忆、定时、媒体、系统、日志。界面覆盖全部，不要丢弃不熟悉的键。版本为字符串，时间是带时区 ISO 字符串，空值用空串。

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

切换视图后丢弃仍在途的旧视图响应。发现版本变化时保留用户手中未保存的输入，提交前需解决冲突。

## 操作

- theme {theme}。保存管理台配色，不改变配置版本。
- start / stop / restart / reconnect。离线试聊使用 chat，不启动微信。默认停止，需用户点击才真实连接。
- save {revision,changes:Record<string,unknown>,groups?:{id,name,enabled}[]}。首次配置也用此接口。核心键 wechat.account、wechat.owner、llm.base_url、llm.model、llm.api_key、persona.name、persona.prompt、members.history_enabled。密钥空输入保持原值，显式 null 清除。group id 格式为数字@chatroom。导入修改前确认。test_model {} 返回 {message,model,latency_ms}，只使用已保存配置。
- plugin {name,op:'enable'|'disable'|'reload'|'save'|'remove',settings?,include_rooms?,exclude_rooms?,revision?}。install {path:string} 使用本机可信路径。settings 为变更项。
- chat {text:string,history:{role:'user'|'assistant',content:string}[]} 返回 {reply:string,model:string,latency_ms:number}，试聊不写群。
- memories {room:string,query?:string,limit?:number} 返回 {items:{id:number,name:string,content:string,kind:string,updated_at:string,status:string}[]}。edit_memory {room,id:number,content:string} / forget_memory {room,id}。learn {}。
- people {room:string,query?:string} 返回 {items:{id:number,name:string,aliases:string[],wxid:string,relation:string}[]}。person {room,op:'bind'|'unbind'|'rename'|'alias'|'creator'|'friend'|'clear_creator'|'clear_friend',id?:number,wxid?:string,name?:string,alias?:string}。别名以 + 或 - 开始。绑定传 wxid 和 name。改名和关系操作用 id。
- task {id:string} 返回 {task:Task,events:{time:string,stage:string,message:string,duration_ms?:number}[]}。cancel {id} 仅支持仍运行且可取消的任务，Task.cancellable 可选。
- media {} 返回 {items:{name:string,type:string,path:string,available:boolean,size:number}[]}。文件位置用媒体分组保存。avatar {data:string} 传 data URL，空串清除。
- backup {} / restore {id} / migrate {path:string,preview:boolean} 旧 helper 已有配置目录，本机只读来源，预览返回 {message,details:string[]}，需停机应用。应用后显示新返回的 message、details 和迁移前备份编号 rollback，核对复用的媒体路径及缺失项。export_diagnostics {} 返回 {message,path}。
- persona_export {} 返回 {persona:object}，前端保存为 JSON。persona_import {persona:object,revision:string}。前端需确认。
- 桌面端由我负责托盘与关窗。正式 UI 允许窄屏、深浅色、仅键盘操作。所有删除、恢复、迁移、安装和密钥清除应有中文上下文确认，正常保存不需要多次确认。
