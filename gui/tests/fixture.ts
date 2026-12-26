import type { Field, Plugin, State } from '../src/api'

export const fixtureTime = '2026-01-01T12:00:00+08:00'
export const roomId = '10001@chatroom'
export const otherId = '10002@chatroom'
export const taskId = 'fixture-task-only'

const fields: Field[] = [
  {group: '微信', key: 'wechat.account', type: 'text', label: '机器人微信 ID', apply: 'stop'},
  {group: '微信', key: 'wechat.owner', type: 'text', label: '维护者微信 ID', apply: 'stop'},
  {group: '模型', key: 'llm.model', type: 'text', label: '主模型', apply: 'reload'},
  {group: '模型', key: 'llm.base_url', type: 'text', label: '模型接口地址', apply: 'reload'},
  {group: '模型', key: 'llm.api_key', type: 'secret', label: '接口密钥', apply: 'reload'},
  {group: '模型', key: 'llm.reasoning_effort', type: 'select', label: '推理档位', options: ['low', 'high'], apply: 'reload'},
  {group: '人格', key: 'persona.name', type: 'text', label: '名字', apply: 'live'},
  {group: '人格', key: 'persona.prompt', type: 'textarea', label: '人格设定', apply: 'live'},
  {group: '人格', key: 'persona.voice', type: 'text', label: '默认音色', apply: 'live'},
  {group: '聊天', key: 'members.history_enabled', type: 'bool', label: '保存聊天记录', apply: 'stop'},
  {group: '记忆', key: 'memory.enabled', type: 'bool', label: '后台学习', apply: 'reload'},
  {group: '媒体', key: 'media.songs', type: 'path', label: '曲库目录', apply: 'reload'},
  {group: '测试扩展', key: 'test.extra', type: 'number', label: '未知扩展字段', min: 0, max: 8, apply: 'live'},
]
const plugin: Plugin = {
  name: 'fixture-extension',
  title: '离线夹具插件',
  description: '仅供无界面测试使用',
  version: '0.0.0',
  category: '消息',
  source: 'local',
  state: 'ready', active: false, enabled: true, handled: 8, dropped: 0, errors: 0,
  error: '', missing: [], requires: [], provides: [],
  fields: [
    {key: 'count', type: 'number', label: '数量', min: 1, max: 5, apply: 'live'},
    {key: 'aliases', type: 'list', label: '关键词', apply: 'reload'},
    {key: 'rules', type: 'json', label: '规则', apply: 'reload'},
  ],
  settings: {count: 2, aliases: ['甲'], rules: {}}, include_rooms: [], exclude_rooms: [],
}

export function makeState(overrides: Partial<State> = {}): State {
  return structuredClone({
    configured: true, version: '0.0.0-test', revision: 'r1', running: false, connected: false, theme: 'system',
    profile: 1, chat_scope: 'scope1', cleanup_pending: false, plugin_version: 0, log_version: 1,
    mode: 'wechat', account: 'wxid_fixture_only', started_at: null, error: '', avatar: '',
    data_dir: 'D:\\fixture-data', restart_required: false, fields,
    presets: {},
    config: {
      'wechat.account': 'wxid_fixture_only', 'wechat.owner': '',
      'llm.api_key': true, 'llm.base_url': 'https://fixture.invalid', 'llm.model': 'offline-fixture',
      'llm.reasoning_effort': 'low', 'persona.name': 'A 姐', 'persona.prompt': '', 'persona.voice': '星瞳',
      'members.history_enabled': false, 'memory.enabled': true, 'media.songs': '', 'test.extra': 3,
    },
    transcription: {state: 'stopped', rooms: 0, failure: ''},
    groups: [
      {id: roomId, name: '测试一群', enabled: true, images: true, members: 1},
      {id: otherId, name: '测试二群', enabled: false, images: false, members: 0},
    ],
    plugins: [plugin],
    tasks: [{
      id: taskId, time: fixtureTime, stage: '等待答复', status: 'running', duration_ms: 2500, first_answer_ms: null,
      room: roomId, summary: '离线任务记录', model: 'offline-fixture', cancellable: true,
    }],
    logs: [{time: fixtureTime, level: 'INFO', message: '离线测试记录'}],
    metrics: {messages: 12, replies: 10, tokens: 200, p50_ms: 3400, p95_ms: 7800,
      model_attempts: 2, usage: {input_tokens: {tokens: 150, reports: 2}, output_tokens: {tokens: 50, reports: 2}},
      untimed: 0, coarse: 0, partial: 0, status: 0, unknown: 0, repeat: 0, usage_missing: 0,
      paired: 10, unpaired: 2, progress: 3, source: '后台接收至首个实际答复提交确认', notice: '', incomplete: false,
      trend: Array.from({length: 24}, (_, hour) => ({
        time: new Date(Date.UTC(2026, 0, 1, hour)).toISOString(), messages: hour % 3, replies: hour % 2,
      }))},
    learning: {
      enabled: true, running: true, eligible_rooms: 1, last_success: '', error: '离线样本失败', pending: 2, failures: 1, version: '0',
      rooms: [{id: roomId, cursor: 72, last_success: '', pending: 2, failures: 1, failed_at: fixtureTime, error: '离线样本失败'}],
    },
    backups: [{id: 'fixture-backup', time: fixtureTime, size: 12000}],
    ...overrides,
  } satisfies State)
}
