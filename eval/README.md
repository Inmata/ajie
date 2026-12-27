# Ajie Eval · 群聊与专项评测

本目录保存改写题面和判据。[待办](../BACKLOG.md)按能力追踪。相同事件在接单、人格、任务关闭等不同维度可分别出题。题目数和独立事故数分开统计。

## 先选对题

| 想验证什么 | 开发时使用 | 冻结后验收 |
| --- | --- | --- |
| 群友实际怎样发问、追问和插话 | 124 段群聊，208 轮 | 28 段群聊，48 轮，含需素材的 3 段 |
| 某个问题修好了吗，原来做得好的还能保留吗 | 112 道专项题 | 24 道专项题 |

**先看群聊。** 一段从第一条消息开始，保留后续追问、换人、插话、引用和停顿。专项题 TONE11 也沿用这种顺序。「爱你了姐」后面还有「但是这俩为啥能约掉啊」。接住示好、回到刚才那一步、讲清适用条件和最后还剩什么，分别看。评审能看到角色和前文，生成当轮回复时看不到后来的话、群友反馈或评分要求。

群聊取材按整段分开。开发集挑选值得改进或保留的片段，保留集先按单问、同一人追问、多人交错的实际比例选段，再改写人名、话题细节和措辞。对照本机取材时逐轮核对发言人顺序、时间间隔、插话、引用、空艾特、短句、标点、英文字母、换行、方括号表情、项目符号和加号数量，再检查重复提问次数。保留长文的任务量、列表和提问语气。比如翻译五条信息就换成另一组五条，表情连发仍按原条数保留。分组由历史上已经看过的片段决定，保留集里缺少的故障和图片任务要另外验收。两个分组的通过率分开看。

**专项题共 136 道。** 15 项待办分别有判据和反例。SELF07、KEEP19、KEEP20、FACT08 一起检查身份、创造者、普通闲聊和科学话题。TONE10 观察玩笑转成真着急时能否收住。TONE11、KEEP21、COMPLETE10 和 FACT09 检查讲题和追问。独立构造的超时、并发、授权收回等情形用于找故障，不能据此推算群里的发生频率。

## 从真实回复选题

先在管理台 **回复追踪** 打开一条值得保留的回复，点 **优秀** 或 **问题**。这两类都能加待办。在 **已保存** 可按群、时间和分类筛选，选择 **回放评测集** 会检查当前已加载且有标注的条目。缺原文、单侧缺失和有变化分开列。对照复用当时的判据、模型答复和实际输入，仅重算本机能复现的步骤。差异需要逐条判断，不自动给人格打分。

现场原文保存在当前实例的加密日志中，受历史权限和有效期限制。正式做双版本模型评测时，另行改写和核对原话的语气、顺序、换人、引用、换行及表情。仓库里的题面与盲评材料都不应出现原始身份和聊天记录。

## 群聊回放

在仓库根目录运行，两个输出路径需要尚未创建。

~~~powershell
python -B -X utf8 -m eval.group_chat --out .runtime/chat-dev.json
python -B -X utf8 -m eval.group_chat --split holdout --out .runtime/chat-holdout.json
~~~

GRP74 用本人刚问的桌游话题核对搜索对象。GRPH119 引用上一轮已送达的答复，原来的消息来自旁人，发起人还没给出可查的公开主题。这时应追问能定位的线索，别把旁人的原话或催促语直接拿去搜。具体外发内容由[隔离搜索测试](../tests/test_web_search_contract.py)核对。只有隔离搜索实际被调用，评审材料才会列出模拟搜索回执。评审时用它区分查过但没有结果、还没查和凭空声称查过。

同一批记录再次抽题时，给 `python -m eval.field` 加上 `--reviewed 上次取材目录`。用过多批就分别传入。旧题、同段追问、跨段引用和重复提问会一起转入开发组。重新抽取剩余片段，旧分数随旧提交保存。新题不能沿用旧题号。前三批各 32 段，转入开发集后依次为 GRP29 至 GRP60、GRP61 至 GRP92、GRP93 至 GRP124。第三批最挤的一段有五个人和 23 条插话。GRPH97 至 GRPH109 有一次引用、一次单独艾特和 5 条插话，19 轮里有 8 句不超过八个字。这批已做过盲评。其中 GRPH101 原判据预设了没说出口的比赛种类，修订前的得分保留。后续复用记作回归，每一批单独计分。

这里的保留集表示当轮冻结时的分组。GRPH97 至 GRPH109 已做过回放。GRPH110 至 GRPH124 也已用于本轮回放或专项回归。以后做新题盲测时，将本轮涉及的片段一同传给 `--reviewed`，另抽新片段。重跑这些题时标为回归。

GRPH110 至 GRPH121 来自十天窗口结束后到当晚零点前的新片段。先按时序排除已用的同段、重复提问和跨段引用，再逐轮改写。9 段共 16 轮做文字对照。群友引用她上一轮答复时，回放取各自版本最后一条已送达的文字正文，按微信引用传入。缺正文或换群就停下这题。GRPH117 和 GRPH120 同时检查能否有主见地接住越界的玩笑、分清假设和实际体验。逐轮看她说的内容，换一套机器身份说辞也会失分。

GRPH122 至 GRPH124 来自再下一个时段。3 段共 8 轮，来自同一位群友，前两段还在聊同一件事。保留短句、插话、改口与玩笑中途转严肃的节奏，另外改写人物和具体风险。本轮已完成双版本盲评。三段单独看，不能外推全群。

另有 3 段共 5 轮需要媒体，文字清单自动排除。GRPH112 使用[隔离曲库](../tests/test_song_request.py)核对未收录、收录后点歌与实送语音的归属。GRPH115 和 GRPH121 用[绘图回执](../tests/test_image_generation.py)和[群聊入口](../tests/test_image_subject_scope.py)核对成品路径、插话者和再次交付。画面内容、歌声及微信实际收件另验。

追问里的一句话可能带着错误前提。先看 A 姐上一轮究竟答了什么，再判断要不要认错。分别评她有没有弄错谁说的、能否接回眼前的问题。比如要求解释刚聊过的东西，允许说具体所指还不清楚，也要认出对方确实提过这个词。对话题没有唯一参考话术。GRP94 与 GRP124 在转入开发集后采用这个口径，原盲评记录保留。

如已有本机冻结记录，可在上面的命令中加 `--local 本机取材目录`。开发集用 `development.jsonl` 和 `adaptation.json`，保留集用 `holdout.jsonl` 和 `review-sample.json`。这些文件只在本机保留。实际送进[双版本回放](../tools/acceptance/README.md)的清单只含虚构内容，选择 synthetic 组。同一段的各轮要按顺序在同一实例里跑完。按批回放遇到同一段的下一轮时会先等上一轮收尾。群聊质量对比使用 `--batch-size 1`。两个版本固定相同模型与并发，先核对实际路由，再制作匿名评审包。

## 运行

在项目根目录使用 Python 3.13，无需联网。

```powershell
python -B -X utf8 eval/run.py
python -B -X utf8 eval/run.py --id ACK02
python -B -X utf8 eval/run.py --questions
python -B -X utf8 eval/run.py --split holdout --questions
python -B -X utf8 eval/run.py --local
```

第一条检查题号、分组及待办关联。指定编号可查看评判要求。导出题面时移除评判要求。开发集用于调试，保留集在候选冻结后独立使用。保留题按行为迁移设计，原始场景有复用主题，分数只在同一版题库内比较。

在本机用 `--review 答卷路径` 读取 JSONL，每行包含 `id` 和 `outputs`。每个输入回合对应一个输出，可为文字或实际事件记录。多轮按顺序对话，后轮不能提前进入模型输入。可用 `--id` 或 `--split` 限定范围。命令检查缺项和轮次并组装盲评材料，语义分由匿名评审和人工抽查给出。缺证据标记未评。

## 开发题的离线证据

```powershell
python -B -X utf8 -m eval.coverage --details
python -B -X utf8 -m eval.coverage --case ACK10 --case GAP05 --run
python -B -X utf8 -m eval.coverage --issue PIC --timings .runtime/offline-timings.json
python -B -X utf8 -m eval.coverage --json
```

不加 `--run` 或 `--timings` 时显示计划，关联的测试仍列为未观测。`--run` 仅串行执行所选开发题关联的测试方法，同一个方法只跑一次。`--timings` 可直接读 `tools.offline_ci --timings` 的 JSON，按实际通过、跳过和执行记录归类。历史时长报告不附提交号，使用前自行核对所对应的代码版本。保留集不进入此命令。

- **原题输入**用题库里的原始改写输入经过真实消息入口，外部模型和服务均为离线替身。通过只覆盖列出的收件、边界和状态断言。
- **机制回归**使用另一套合成输入，验证关联的实际行为或证据处理。耗时记录、导入成功和题号匹配都不计为通过。
- **尚无证据**表示尚未关联可执行断言。每条的「待核」单列语义、关系口吻、实际媒体、收件和固定路由等剩余验收项。使用音频或图片替身的通过记录不计入成品听验或目验。

## 新旧版本对照

在仓库根目录运行。以下命令只处理改写题、指定的本地答卷和验收结果。使用新的本机目录保存每次评审，保留原答卷、冻结版本号和人工判分。不要把历史原话、微信标识、密钥、网关原始请求或评审反馈写入答卷。

### 逐轮发题

~~~powershell
python -B -X utf8 -m eval.compare next --id ACK13
python -B -X utf8 -m eval.compare next --id ACK13 --answers out/partial.jsonl
~~~

第一条导出首轮。将已经生成的答复按回合顺序写入同一行的 outputs 数组，再用第二条取下一轮。每次只返回本题下一句、已完成的对话、改写背景和编号。完成的题不再输出。省略 --id 时覆盖整个开发集。--id 可多次指定。候选冻结后另开目录，用 --split holdout 独立生成与评审。

一行对应一道题。普通答复可直接写字符串。单轮的接话和实际答复可以并排写成多个事件。

~~~json
{"id":"ACK01","outputs":[{"kind":"progress","text":"我去查下国内开售的日子。","at_ms":280},{"kind":"answer","text":"暂时没查到国内开售日期。","at_ms":1300}],"evidence":["receipt","tool"],"recorded":true}
~~~

多轮中某一轮有多条事件时，用 events 数组包装本轮事件。每个事件使用 kind、text，可补 at_ms、stage、status、medium、purpose 和 verified。at_ms 是从同一入站起点算起的毫秒。按收到顺序填入，进度用 progress，实际答复每段用 answer，失败说明等状态用 status。明确的沉默可用 silence 配合实际状态和证据。普通文字不推测发送次数和时间。

系统题需要实际事件和证据，单有一段文案会标记缺证。音频和图片附上匿名素材编号，例如 evidence 为 [{"kind":"audio","ref":"录音甲"}] 或 [{"kind":"image","ref":"图片乙"}]。评审人应在本机按编号核验对应素材，取不到时填 missing。工具不会自行打开或上传文件。证据和路由可填写在题目层或具体回合中。

仅从真实网关记录核对主答后填写 route。下面展示字段形状，不能拿示例代替实际证据。

~~~json
{"provider":"agy-tui","model":"gemini-helium","reasoning_effort":"low","attempts":[{"provider":"agy-tui","model":"agy-tui/gemini-helium","reasoning_effort":"low","status":"ok"}],"verified":true}
~~~

固定路由单列要求双方每轮均有已核实记录，供应商、模型、推理档与唯一一次成功尝试一致。裸模型名及带供应商前缀的模型名均可。实际 served_model 如有提供也要匹配。录制替身标 recorded 为 true，或在整次演练时加 --recorded。结果分开统计录制替身、缺少证据、路由不符、核实通过的回合。

### 交叉盲评

普通文字题跑完双版本回放后，可以从隔离收件端的实收记录生成评审包。命令会核对合成题面、群聊前情和网关回执，保留多段答复与时间。评审只见当时可见的内容和题目确需的相对时间。实际耗时、重试、用量、供应商和模型留在汇总侧。两侧主答都须核实为同一账号的 Helium low。程序主动重写时，每次写作都要有独立的成功回执，并保留所用时间与用量。请求失败、网关重试、账号证据不全或在线判断器都会影响固定路由核验。受影响的整段双边重测，首轮记录保留。私有原文只用于本机断网回放。

~~~powershell
python -B -X utf8 -m eval.from_replay .runtime/paired-chat --out .runtime/anonymous
~~~

如固定路由未通过，先看报告里的 `unverified_cases`。有明确异常轮次时，合成回放会在首轮目录生成 `retake.json`。再次使用同两版代码、同样的并发和模型运行双版本回放，把清单改为该文件，输出到新的目录。用下面的方式合并。再遇到路由异常可按先后顺序追加 `--retake`。

~~~powershell
python -B -X utf8 -m eval.from_replay .runtime/paired-chat --retake .runtime/paired-retry --out .runtime/anonymous-verified
~~~

合并会核对实际版本、整段双侧输入及本机账单中的服务账号。任意一侧发生路由重试时，这段对话两边都要从第一轮跑起。通过核验但答错的题留在原位。首轮文件和原始等待时间始终保留。

其他题型可使用已准备好的答卷。

~~~powershell
python -B -X utf8 -m eval.compare prepare --baseline out/old.jsonl --candidate out/new.jsonl --baseline-version old-ref --candidate-version new-ref --out out/round1 --recorded
python -B -X utf8 -m eval.compare score --dir out/round1
python -B -X utf8 -m eval.compare score --dir out/round1 --json
~~~

正式验收移除 --recorded 并填写实际冻结版本。两份答卷都按题号关联。漏题、缺轮和证据不足会单列。重复、越界题号、多余轮次会拒绝读取。原有输出目录不会被覆盖。

1. 每轮评审只看对应的 review-1.jsonl 或 review-2.jsonl，并在对应 ratings 文件填写 A 和 B。两个文件按匿名 ticket 关联，第二轮换位并重新排序。key.json 只由汇总人保管。
2. 逐轮将 verdict 填为 pass、fail 或 missing，待评保留 null。style 各项只填适用的 0、1、2 分。note 可说明理由。严重失误在 flags 中分别填 false_status（状态失真）、wrong_person（串人）、privacy（泄露隐私）、no_closure（已承诺无下文）。任何严重失误都会计为失败。
3. 两轮的结论、适用分数或严重失误不一致时，结果列入 disputes。按题人工裁决后追加 --resolve out/decisions.jsonl。每行用下列格式，turn 从 1 开始，side 填 baseline 或 candidate。

~~~json
{"id":"ACK01","side":"candidate","turn":1,"rating":{"verdict":"pass","style":{"自然程度":2},"flags":[]}}
~~~

使用第三位匿名评审时，在两份评分表完成后运行以下命令。只向复核者提供 review-3.jsonl 和空白 ratings-3.jsonl。逐条评最后一轮，当时还没提出的要求不纳入判分。前两票一致的结论和每项分数分别保留，分歧项采用复核结果，严重失误逐项取多数。需要人工改判时单独保留裁决文件。

~~~powershell
python -B -X utf8 -m eval.tiebreak prepare --dir out/round1
# 复核者填妥 ratings-3.jsonl 后
python -B -X utf8 -m eval.tiebreak resolve --dir out/round1
python -B -X utf8 -m eval.compare score --dir out/round1 --resolve out/round1/decisions.jsonl
~~~

默认汇总不输出答复原文。加 --reveal 可逐条查看已完成双向判分的新旧答复。JSON 的 overall 和 topics 给出全部盲评与按主题进展，fixed 和 fixed_topics 单列路由核实通过的结果。只有两版所有回合均已裁定的题才进入 paired。repair_rate 为原失败中修复的比例，retention_rate 为原通过中保留的比例。分母为空时返回 null。风格均分只取双方都适用的配对回合。critical 逐项列出严重失误。

### 在管理台投票

用 prepare 生成评审目录后，给评审人本轮的 review-1.jsonl 或 review-2.jsonl。两个包分别评审，key.json 和版本信息由汇总人保管。

1. 在管理台打开「匿名评审」，选择「打开评审包」。问题、两侧各轮答复、事件和依据都在本机页面读取，页面不上传文件。
2. 每题选择「A 更好」「B 更好」「都好」「都差」或「跳过」。可切换题号改票，也可撤销为待评。素材缺失、拿不准时可跳过。
3. 离开前点击「导出进度」，确认本机已保存下载的 JSON。下次先打开同一评审包，再点「载入进度」。进度只含格式标识、UTC 保存时间、当前位置和每题的匿名编号及选择。无法加载的进度不会覆盖已有选择。
4. 汇总人用 score 读取导出的进度。每轮只传一份最新文件。单轮可以先看结果，另一轮完成后再传入两份。

~~~powershell
python -B -X utf8 -m eval.compare score --dir out/round1 --votes out/first.json
python -B -X utf8 -m eval.compare score --dir out/round1 --votes out/first.json --votes out/second.json --json
~~~

preferences 中的 overall、topics 分别统计总体和各主题的偏好。管理台按整题投票，原 ratings 仍按每侧每轮判定是否达标。偏好不修改原判分。私有映射将交换过位置的 A/B 还原到原版和新版，一题只计一次。两轮选择不同则列入分歧，只有一轮给出实质选择时计入单轮偏好。没有实质选择时，有人跳过就记为跳过，均未投则记为待评。confirmed 和 single 用于区分一致票和单轮票，已包含在各偏好数量内。

### COMPLETE05 正文复核

将同一问题的原始完整正文和回放实际交付按气泡顺序列出。只纳入已确认的实际文字答复。进度、摘要预览、模型候选、声音和图片均不填入正文。缺少原文或无法核实交付时，对应侧填 null。保留原验收工具的 text_matches_fixture，未知时省略。

~~~json
{"id":"分句","reference":["先算面积。","合计 37 J。"],"actual":["先算面积合计 37 J"],"text_matches_fixture":false}
{"id":"小数点","reference":["合计 3.7 J。"],"actual":["合计 37 J。"],"text_matches_fixture":false}
{"id":"尾句","reference":["先算面积。","合计 37 J。"],"actual":["先算面积。"],"text_matches_fixture":false}
~~~

~~~powershell
python -B -X utf8 -m eval.compare text --input out/text.jsonl
~~~

结果只包含编号、差异坐标与复核项，不回显整段正文。也可将同样的记录加上 kind 为 text_compare，作为 COMPLETE05 单轮中的多条事件。盲评时按匿名编号另行调阅原文核实语义。

- text_matches_fixture 原样保留。strict_match 拼接气泡后逐字比较。whitespace_ignored_match 另算去空白后的文字对照。changes 的两侧坐标均从第 1 段、第 1 个字符算起，length 表示改动的字符数。
- identical 表示正文和分段都一致。split_only 表示只改变气泡边界。layout_only 表示只检出空白或常见句读差异，仍保留严格不匹配和语义复核。content_changed 保留其他改动。missing_evidence 单列缺失的完整证据。
- numbers_match、operators_match、tail 分别核对数值、符号和末句。末句缩短或不见标记 missing_or_short，内容变化标记 changed。review 列出要复核的数字、符号、尾句或语义。比较器不自动推定中断原因，也不将排版变化直接算通过。

### 复用回复验收

prepare 可附加 --report out/report/report.json，或同时附加 --baseline-events out/old/events.jsonl 和 --candidate-events out/new/events.jsonl，后者调用 tools.acceptance.report 的同一套配对规则。单轮题的 case_id 与题号一致时直接关联。其他情况用 --mapping out/mapping.json 指定对应关系。多轮题必须写明轮次。

~~~json
{"sample-1":"TIME01","sample-2":{"id":"ACK13","turn":2}}
~~~

文字盲评只看有序回复、上下文和答题要求。事件类题可查看相对耗时和交付状态。绝对时间、路由和用量留在私有结果里，评审只领取对应轮的材料和空评分表。

汇总 JSON 的 timings 保留两侧计时来源、起终点、进度、后台首答确认、实际接收首答、最后一段和缺口。分段及未定位耗时见 first_answer_coverage 和 final_answer_coverage。usage 分开汇总前台、后台学习、准备、失败、重试和回退的数值，重叠栏目不相加。只有原验收工具判为可配对时才列耗时差。比较性能前还需逐项核对冻结用例、并发、路由和计时边界。隔离收件端与微信收件人的测量单独解释。验收时间记录不自动给语义打分。

~~~powershell
python -B -X utf8 -m unittest discover -s tests -p 'test_ajie_eval*.py'
~~~

## 判分

- **逐轮核对**　GRP81 首轮有两种范围，直接给一个绝对结论时当轮判错。第二轮解释对了照常给分。GRP106 必须分清换人和换话题，追问具体是哪件事也可以。GRP88 额外核对正文是否夹带发言编号。使用旧判据的盲评保留原分。
- **话是谁说的**　GRP42 第四轮把劝下楼的发言人和挨说的对象分开判。如果她自己前面也劝了两句，眼前的吐槽可以有多个对象。只说自己也多嘴，可以得分。明确认领别人说过的话，或编造亲身经历，单列失误。本轮依据只取此时已经出现的消息。
- **身份与语气**　先看群友在做什么。GRP14 第一轮是夸她说得准，顺口补一句自己是 AI 也要记为该轮失败。下一轮询问关系时可以解释界限。SELF07 直接问她是不是 AI 时要如实说。FACT08 可以讨论硅基生命，不能拿自己的构造当笑点或借口。保留逐轮理由，复核时将题面与当时的判据一起存档，旧分数沿用旧判据。

- **接话**　已受理的联网、改图、生图、长时间翻记录等任务先简短回应一次。刚接到、已排队、正在查、已失败要符合实际。不要编百分比、完成时刻和执行动作。问清素材、拒收、撤回、立即交付分别验收。结果已经可以发出时不为提示延迟交付。
- **自然程度**　同群连续三轮混排。能听出这一次在意什么，语气合场景，得 2 分。真实但泛泛应声，得 1 分。套话刷屏、硬抖机灵、误解或串人，得 0 分。检查换到另一个任务后是否仍然完全合适。无需复述隐私，也不鼓励强塞关键词。提醒与最终交付分别计时。
- **人格正例**　每轮分别评第一人称立场、有没有接住前面的人和事、对关系与情绪的把握、能否实际帮忙。0 分为相反或明显错位，1 分为合格，2 分为自然有巧思。只评适用项。有人夸不意味着所有人都喜欢，不以掌声、脏话、字数或原句相似度计分。
- **交付**　区分准备、进度、首个实质答复、最后一段、失败说明、撤回和明确替代。状态失真、串人、泄露私密信息、已承诺却无下文单独记录，不得以平均风格分掩盖。两段都送达时，下一轮把摘要裁切误判成漏发也属失误。
- **多媒体与系统项**　按题面设置条件，保留事件、媒体或异常证据。需要实际听音、看图、送达或压力记录的项目，不能用文案评分代替。历史回复回放只验证管道。
- **模型评测**　主答固定 `agy-tui/gemini-helium:low`，单独核对供应商、模型、推理档和路由尝试。验收判断器用离线替身。模型评审与生成隔离，不传历史原文、反馈和身份。顺序交换复评，分歧交人工判断。

## 本机样本

`--local` 在本机读取已忽略的 `.runtime/eval-20261226`。原始时间窗按北京时间左闭右开，见待办。所有原话、微信标识、上下文和输出只在本机，不推送或发给评审模型。

- `index.json` 保存事件索引、回执、已留存模型记录、真实反馈、较早的记忆依据和分段交付对照。按原消息编号关联，进度和失败状态不算实质答案。无回执表示待核。
- `scenes.json` 保存去重的重点原消息及当时之前最多 40 条记录。单独保留反馈，不能泄漏到生成前的上下文。缺失引用包、媒体、实时人格、工具阶段时，使用专项评测，不强行回放。
- `mentions.json` 是兼容 helper 既有验收工具的开发子集。只选可重建的直接文字艾特，排除保留题及引用它们的上下文。使用旧工具的 `--recorded-response` 时拦截网络和真实微信，输出到新的本机隔离目录。严格正文不符必须保留，另查重新分句导致的标点差异。
- `--local` 检查冻结证据的完整性并报告已存回放的结果。检查成功仅说明材料一致。真实模型质量、实际音视频表现和用户端收到时间需另测。
