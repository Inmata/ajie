# 回复验收回放

从包含本工具的工作树运行命令。准备两版代码的工作树、冻结用例文件和本机模型网关配置。原消息和快照留在本机 `.runtime`，统计报告只写案例编号和测量值。

`paired.tsv` 中 `first_backend_progress_ms`、`first_backend_status_ms`、`first_backend_answer_ms` 和 `last_submission_ms` 分别计到后台首次进度、首次状态、首段正文与末段正文提交确认。缺失留空。进度、失败通知和整批回放结束时间不计作首答。收件端另看 `first_answer_ms` 与 `final_answer_ms`，离线收件端仅用于隔离比较。

`report.json` 中 `first_backend_coverage`、`last_submission_coverage` 分别在首段、末段提交处截断。重叠区间合并后，`covered_ms` 加 `unlocated_ms` 等于同一条的完整经过时间。分项 `stage_ms` 可能嵌套或并行，不能直接相加。旧后台日志同次运行中有唯一的受理和执行开始记录时，另外列出后台接收至受理、受理至插件开始执行。两段包含处理和等待，缺少明细的部分不归因到某个操作。

## 冻结用例

把 `$robot` 设为机器人工作树的绝对路径。`--date` 选择受理日志日期。追加 `--history-id` 和原消息编号可指定固定故障，每条追加一次。已有的冻结文件可直接重复使用。

```powershell
python -B -X utf8 -m tools.acceptance.corpus `
  --db (Join-Path $robot .runtime/member_data.sqlite3) --log (Join-Path $robot logs/bot.log) `
  --date (Get-Date -Format yyyy-MM-dd) --count 50 --seed 0 `
  --out .runtime/reply-acceptance-cases.json
```

## 比较两版

把 `$baseline`、`$candidate` 设为两版工作树的绝对路径。真实模型仅用虚构题面，`$manifest` 指向单独的合成用例清单，`$gatewayConfig` 指向本机隔离网关配置。`$out` 指向 `.runtime` 下一个新目录。历史记录请用下方的离线回放。

```powershell
python -B -X utf8 -m tools.acceptance.run `
  --baseline $baseline --candidate $candidate --manifest $manifest --out $out `
  --cohort synthetic --batch-size 3 --gateway-config $gatewayConfig --helium-low
```

- `--helium-low` 固定直连 `agy-tui/gemini-helium`，使用 low 推理。判断器使用离线替身。根据网关记录核对实际响应、账号、路由和重试次数。请求档与实际服务档分开记录。明确指定服务档后，回传档位冲突就排除该次调用。两侧返回不同档位或仅一侧有记录时，不比较速度。两侧均未回传时标为未知。遇到可定位的异常时，纯合成题可按[整段双侧补测](../../eval/README.md#交叉盲评)复核。
- 以批次边界切分用例，前半先跑基线，后半先跑候选。少于两批时按基线、候选的顺序运行。`sample` 和 `history` 各自运行并出表。
- 使用 `--recorded-response` 可做无网关调用的回放诊断。使用 `--song-catalog` 指向现有点歌曲库，可验证历史点歌的实际歌曲音频路径。
- `--local-voice` 使用两版各自的星瞳资源，后跟绝对目录可共用同一份隔离模型。旧版会在资源目录写缓存，请指定独立副本。合成耗时计入请求，预热另计。
- 合成题可设 `fixed_voice: true`，按群内已为该成员开启固定语音的状态运行。只在合成题下保留普通口播的 `voice-<delivery_id>.silk`，按事件编号回听。历史题和歌曲不留音频。`voice_source` 记录交给合成器的原句。语音首答只看收件端实际收到的语音事件。回放工具的收件端位于本机。
- 网关明细按响应编号关联。实际路线核验失败时，命令返回退出码 2，并保留逐条记录供排查。未返回的缓存或费用字段显示为未知。

## 看结果

`report/paired.tsv` 逐条列出入站、首条和最后一条发送确认、进度提示以及缺项。`report/report.json` 还包含排队、模型、语音处理、发送等分段、代码版本、实际路由、Token 用量和费用来源。未得到答复的案例保留在表里。两版都有发送确认且无已知错答的样本另算配对统计。逐案的 `answer_correct` 单独记录已核对的正确性，空值表示尚未核对。耗时列含中位数、P90、P95 和最慢值。

每案的 `calls` 保留请求阶段、失败和尝试次数。`accounting` 单列准备、失败、重试、回退与后台记忆，这些栏目可能重叠。整批总数以 `foreground` 和 `background_memory` 为准。读取量缺失时，全部调用的未缓存总量留空，另保留已知小计和未知调用数。普通前台回放未运行后台记忆，背景用量须由自己的事件提供。重用 helper HTTP 会话标识只反映 helper 请求，同一原生会话是否续接要另查网关证据。

回放的起点是测试入口，终点是隔离收件端的发送确认。上线验收按仓库规定的微信与后台证据执行。读取已有后台确认日志时可用 `tools.acceptance.backend` 转成同格式事件。

```powershell
python -B -X utf8 -m unittest discover -s tests -p 'test_acceptance_*.py'
```

### 等待和重试

配对表里的 `gateway_extra_attempts` 记有证据的网关额外尝试次数，`gateway_unknown_calls` 记缺失次数的请求。应用自己的重试仍在 `accounting.retries`。`calls[].http_status` 记录 HTTP 响应码，`status` 记录模型客户端校验后的结果。即使返回 200，空正文、截断等失败仍按实际错误记录。一次应用请求可能对应多次网关尝试。账单响应编号唯一匹配且标有多次尝试时，回放结束后自动查询本机 `magpie route`。`calls[].gateway_attempts` 和 `gateway_retry_detail` 按顺序列出每次尝试的状态码与毫秒数，排除可能带出原文的错误详情、路径与账号。若历史已过期、记录不全或编号与模型不符，只保留账单次数。尝试之间的等待仍计入整次请求。首轮仍保留这些慢请求，使用同一输入对两边整段补测，单列固定路由比较。

## 同一人连续三问

三条虚构艾特进入同一个隔离机器人实例。每轮走普通艾特和写回复流程，隔离收件端收到实质答复后才发下一问。状态提示、模型候选和逐段交付各有事件记录。原始请求和回复留在 `replay/events.jsonl`，按 `case_id`、`write_attempt` 和 `delivery_id` 对照 `result.json`。出现缺段、失败或无法关联时，对应轮次不通过。

三轮统一使用 A 姐的角色设定。离线运行加 `--echo-first` 可检查微信回显先入库。结果中的 `same_scope_as_previous`、`exact_append` 和 `system_sha256` 分别核对会话范围、原请求与原答的拼接、系统正文。HTTP 会话证据仅记录 `X-Magpie-Session` 和 `X-Magpie-Conversation`。

```powershell
python -B -X utf8 -m tools.acceptance.series --out .runtime/mention-series-offline
python -B -X utf8 -m tools.acceptance.series --out .runtime/mention-series-helium --gateway-config $gatewayConfig --fixed-model agy-tui/gemini-helium --reasoning-effort low
```

离线首条答复由本机 HTTP 替身现场生成，第二、三轮写回复请求必须包含本次生成的名字。真实入口只使用工具内置的虚构群和问题。真实网关的账号、会话续接及用量以独立网关证据核对。

### 旧版前缀及冻结语料验收

在基线 `add19add9afa841d57fab7d4ca4ce6063f1b3d13` 直接运行原始前缀检查，重复输入、固定规则改写、问题变化、时钟变化、换群隔离 5 项通过。更换提问人、群风格变化和滚动历史 3 项失败，公共开头落实后，Windows CI 从 `tests` 实际发现测试，并核对 `tests/offline-required.txt` 中每项恰好执行一次且正常通过。

```powershell
python -B -m tools.offline_ci
```

以下三个入口只使用 `tests/fixtures` 的旧虚构题与本地替身，分别核对艾特质量、规划时间和人格场景的提示渲染。默认输出渲染计数，语义判据仍需人工评阅。质量可用 `--cases` 选逗号分隔的题号，规划可重复 `--case`，旧人格题可用 `--split development` 或 `--split holdout`。

```powershell
python -B -X utf8 -m tools.evaluate_mention_quality
python -B -X utf8 -m tools.evaluate_mention_planning
python -B -X utf8 -m tools.evaluate_personality
```

质量和人格入口可附 `--answers` 检查已有本地答卷。文件为 JSON 对象，题号对应按轮次排列的正文数组。检查项来自旧题库，例如长度、禁用词、原样朗读和明确格式。提示渲染与机械检查分别报告，不作为实际收件或模型质量成绩。双版本与交付证据走上文的统一回放入口。

冻结清单使用录制正文离线重放，原文、子清单和日志都留在本机 `.runtime`。两类用例在配对表中各自标记。

```powershell
$manifest = '.runtime/reply-acceptance-cases.json'
python -B -X utf8 -m tools.acceptance.run --baseline . --candidate . --manifest $manifest --out .runtime/mention-history-offline --cohort sample --cohort history --recorded-response
```
