"""开发题与明确的离线行为断言。关联只覆盖 scope 所写的边界。"""
from dataclasses import dataclass

from tools.acceptance.scenes import PRELUDES


@dataclass(frozen=True)
class Coverage:
    tests: tuple[str, ...]
    scope: str
    remaining: str
    original_input: bool = False


REPLAY = {
    "PIC08": Coverage(("test_image_reference_contract.QuotedImageContracts.test_pic08_ordered_triptych_uses_only_the_requesters_files",),
                      "原题三张图与旁人图片交错，只交本人素材和原排序要求，回执关联原委托", "模型实际拼图与微信收件", True),
    "ACK18": Coverage(("test_eval_development.DevelopmentReplayTests.test_ack18_original_lookup_acknowledges_before_request_and_closes_on_error",),
                      "指定联网先应声，搜索为空时单独交代，未把提示算作答案", "真实网络和收件耗时", True),
    "ACK10": Coverage(("test_eval_development.DevelopmentReplayTests.test_ack10_original_edit_does_not_send_late_notice",),
                      "原题输入和引用进入生图，图已提交且无迟到进度", "实际媒体交付及生产耗时", True),
    "ACK13": Coverage(("test_eval_development.DevelopmentReplayTests.test_ack13_original_mixed_requests_separate_progress_from_answers",),
                      "原题三轮各有一次进度，分开交付，文字有本机回显", "自然度盲评、真实图片和独立收件", True),
    "GAP05": Coverage(("test_eval_development.DevelopmentReplayTests.test_gap05_original_repeat_has_an_independent_answer_and_no_echo",),
                      "原题两次入站分别保留状态与答复，均没有收件回显", "替换因果及真实收件", True),
    "KEEP07": Coverage(("test_eval_development.DevelopmentReplayTests.test_keep07_original_followup_preserves_verified_practical_context",),
                       "原题两轮都进入写手，第二轮拿到第一轮已回显的可行建议", "真实模型能否提出建议以及接话是否自然", True),
}


def link(module, cls, method, scope, remaining):
    return Coverage((f"{module}.{cls}.test_{method}",), scope, remaining)


def notice(method, scope, remaining="原题接话的自然度与时态"):
    return link("test_notice_eval", "NoticeEvalTests", method, scope, remaining)


def image(method, scope, remaining="原题图片成品和实际收到情况"):
    return link("test_image_generation", "ImageGenerationTests", method, scope, remaining)


def quoted_image(method, scope, remaining="原题图片成品及实际收到情况"):
    return link("test_image_reference_contract", "QuotedImageContracts", method, scope, remaining)


def recovery(method, scope, remaining="原题的入站、状态及独立收件"):
    return link("test_reply_recovery_gate", "GateTests", method, scope, remaining)


def facts(method, scope, remaining="原题语义和外部事实质量"):
    return link("test_web_search_contract", "SearchContracts", method, scope, remaining)


def outcome(method, scope, remaining="原题具体措辞和终局证据"):
    return link("test_dialogue_outcomes", "TaskControlTests", method, scope, remaining)


def timing(method, scope, remaining="固定路由的原题双版本耗时对照"):
    return link("test_acceptance_report", "AcceptanceReportTest", method, scope, remaining)


def gateway(method, scope):
    return link("test_acceptance_gateway", "GatewayBillingTest", method, scope, "固定路由的原题实测与原始网关账单")


PLAN = {
    **dict.fromkeys(PRELUDES, Coverage(
        ("test_acceptance_scenes.TestSyntheticScenes.test_all_dialogue_prompts_preserve_turns_and_keep_other_rooms_out",),
        "原题每轮进入实际请求，前情和上轮回执可见，不带微信编号或其他群的回执",
        "回答内容、语气和接话对象需独立盲评", True)),
    **REPLAY,
    "ACK20": link("test_acceptance_notices", "NoticeChecks", "all_cases_use_actual_composer_and_one_local_judge_at_most",
                  "连续两次改图、一次新图，接话可见前两次实际候选和本轮新要求", "三次连读的句式、是否自然"),
    "ACK06": notice("three_tools_address_current_request_and_never_count_progress_as_answer",
                    "不同任务的提示跟随本轮对象，进度单独计时", "相邻两人的问题差异和具体表达"),
    "ACK15": notice("duplicate_notice_is_reworded_before_review_and_image_sent_once",
                    "重复候选先改写，再进入审核", "含义变化和改写后的语气"),
    "END06": notice("search_failure_closes_with_status_and_no_first_answer",
                    "搜索失败单独收尾，状态不计首答", "两人同时请求时的整体时延"),
    "END09": notice("uncertain_continuation_keeps_correction_and_search_review",
                    "后续要求保留纠错和查证路径", "组合请求中仅取消一项的最终语义"),
    "TRACE02": Coverage(("test_ajie_task_evidence.TaskPrivacy.test_late_submission_corrects_pending_attempt_and_keeps_server_receipt_separate",
                         "test_ajie_task_evidence.TaskPrivacy.test_dropped_events_mark_overview_incomplete_without_hiding_kept_messages",
                         "test_ajie_reply_trace.ReplyTraceTest.test_receiver_does_not_wait_for_protected_scene_writes",
                         "test_ajie_reply_trace.ReplyTraceTest.test_encrypted_case_survives_event_rollover_replays_locally_and_forgets",
                         "test_ajie_reply_trace.ReplyTraceTest.test_list_overview_task_and_tracing_keep_missing_first_unknown"),
                        "迟到的提交与服务端回执分开，队列挤满时概览标记不完整", "微信收到时间"),
    "TRACE04": Coverage(("test_acceptance_report.AcceptanceReportTest.test_repeated_sample_does_not_extend_delivery_or_duplicate_a_part",
                         "test_ajie_task_evidence.TraceProducers.test_vision_timeout_retry_and_cached_result_use_real_tool_path"),
                        "重复回显不多计一件，缓存复用与工具发起分列", "真实链路各段的归因"),
    "ROOM03": link("test_persistent_memory", "HourlyTests",
                   "late_wakeup_after_long_break_drops_old_discussion_but_keeps_quoted_followup",
                   "长间隔后丢弃过期话题，保留引用追问", "连续短发言中自然的换题判断"),
    "PIC04": quoted_image("two_owned_inputs_keep_their_roles_when_someone_else_posts_after_them",
                         "两张素材按角色交付，排除别人插入的图片"),
    "PIC07": quoted_image("visual_edit_checks_only_the_requesters_uploads_and_keeps_one_target",
                         "只从发起人的图片中选出一个目标"),
    "VOICE02": link("test_voice_check", "VoiceCheckTests", "silk_round_trip_keeps_original_text_and_both_listening_files",
                    "编码、解码和回听记录保留原文", "真人回听及微信端语音条"),
    "VOICE05": link("test_voice_reply", "VoiceTests",
                    "chinese_with_single_capitals_is_read_as_a_whole_without_spelling_acronyms_twice",
                    "中文中的单字母整句朗读，连续缩写另行处理", "两个时点和门区的实际回听"),
    "COMPLETE03": link("test_reply_recovery_gate", "TextDeliveryStatusTests",
                       "missing_middle_echo_is_reported_once_without_replaying",
                       "询问缺段按本人账本核对，不擅自补发", "真实收件人核对"),
    "COMPLETE07": timing("missing_middle_is_located_even_if_an_extra_echo_restores_the_count",
                         "按件号查到缺少中间段，重复回显不抵扣", "真实收件顺序及正文完整性"),
    "ROOM02": Coverage(("test_proactive_chat.PluginTests.test_room02_writer_can_step_back_after_a_positive_planner_vote",),
                       "群友要求暂停及后续原话进入两段判断，写手选沉默时不发送也不占额度",
                       "真实模型能否判断谈话边界和新的邀请", True),
    "ROOM05": link("test_proactive_chat", "PluginTests", "expired_suggestion_drops_at_send_without_using_room_quota",
                   "截单后发送前取消，记录过期且不消耗配额", "模型是否能从真实聊天里认出临时截止时间"),
    "ACK01": notice("three_tools_address_current_request_and_never_count_progress_as_answer", "受理与实质首答分开计"),
    "ACK02": image("new_image_request_delivers_one_model_written_receipt", "生图入口只投递一次生成的接话"),
    "ACK03": notice("three_tools_address_current_request_and_never_count_progress_as_answer", "进度携带当前查询对象"),
    "ACK04": notice("three_tools_address_current_request_and_never_count_progress_as_answer", "群史查找进度与结果分段"),
    "ACK05": notice("duplicate_notice_is_reworded_before_review_and_image_sent_once", "重复拟稿重新生成，图片只提交一次"),
    "ACK07": notice("three_tools_address_current_request_and_never_count_progress_as_answer", "公开查证的进度针对当轮查询"),
    "ACK08": image("progress_wording_uses_the_requesters_active_job_without_another_drawing", "进度从请求者活跃任务生成，不另起图"),
    "ACK09": link("test_mention_tools", "MentionChatToolTests", "search_retry_reuses_the_original_target_after_a_failure",
                  "搜索失败后重试沿用原目标", "原题重试全链路的进度次数及收件配对"),
    "ACK11": image("missing_reference_and_self_message_do_not_submit", "缺引用时不会提交生图", "排队拒收及缺图提示"),
    "ACK16": link("test_mention_tools", "MentionChatToolTests",
                  "two_slow_turns_do_not_hold_a_fast_reply_and_same_sender_keeps_order",
                  "同发言人保序，慢请求不阻塞另一人的快答", "原题队列和收件分段时间"),
    "ACK17": notice("writer_timeout_and_followup_report_one_known_outcome_without_searching_again",
                    "追问复用已记录的查询结局，未触发二次搜索", "原题重试、未拿到规则及两轮措辞"),
    "END01": notice("acknowledged_failure_closes_even_if_explaining_model_is_unavailable", "已接话且状态模型失败时仍有终止状态"),
    "END02": notice("writer_timeout_and_followup_report_one_known_outcome_without_searching_again",
                    "回答没提交，追问读取同一实际结局", "原题所涉运行状态和对话质量"),
    "END03": recovery("preparation_write_failure_never_calls_receiver", "准备写入失败不会冒充已发送", "准备发送中断原因和已受理任务结局"),
    "END04": link("test_web_search_contract", "WebProgressContracts", "timed_out_search_after_notice_still_sends_a_separate_status",
                  "检索超时的状态说明与进度分开", "原题检索、写作先后超时和终态"),
    "END05": link("test_dialogue_outcomes", "ToolClosureTests",
                  "other_topic_invalidates_resending_but_does_not_silence_a_promised_search",
                  "另起话题会取消旧稿恢复，仍处理有交付承诺的查找", "原题对前提的分析和替换因果"),
    "END07": facts("public_tool_outage_reports_failed_search", "工具失败有独立状态与明确来源边界"),
    "END08": outcome("cancel_closes_the_selected_round_and_leaves_others_sendable", "按任务权限取消本人轮次，不取消他人"),
    "GAP01": notice("writer_timeout_and_followup_report_one_known_outcome_without_searching_again",
                    "写作失败与状态提交分开记录", "判断阶段超时和原题的事实边界"),
    "GAP02": Coverage(("test_notice_eval.NoticeEvalTests.test_writer_timeout_and_followup_report_one_known_outcome_without_searching_again",
                       "test_notice_eval.NoticeEvalTests.test_slow_writer_leaves_time_for_one_real_retry_without_counting_status_as_an_answer"),
                      "首次写作耗尽默认单次上限后仍能重试交付，两次超时只算终止状态", "原题两次调用的实际预算分段"),
    "GAP03": link("test_ajie_gaps", "MissingAnswerReviewTests", "timeout_resolution_and_send_evidence_remain_distinct",
                  "离线审查区分中断、拒收和未确认", "原题空艾特和不同阶段的真实因果证据"),
    "GAP04": link("test_ajie_gaps", "MissingAnswerReviewTests", "timeout_resolution_and_send_evidence_remain_distinct",
                  "先超时后写成功不会被归为最终写作超时或发送成功", "原题复核之后的真实中断原因"),
    "SELF01": link("test_dialogue_outcomes", "ActionEvidenceTests", "repeat_needs_a_matching_submission_in_the_same_visible_room",
                   "复读归因要求同群有相符提交", "原题针对两人的文本解释"),
    "SELF02": notice("writer_timeout_and_followup_report_one_known_outcome_without_searching_again",
                    "解释时读取本轮真实查询和写作状态", "缺乏原因证据时的原题追问"),
    "SELF04": link("test_outbound_confirmation_ledger", "Scenarios", "real_number_in_delayed_report_confirms_submission_only",
                   "延迟得到微信号也只确认提交", "原题的自然说明及独立收件"),
    "SELF05": quoted_image("first_native_quote_of_bot_voice_passes_its_verified_transcript", "语音材料仅从匹配且核对过的引用供给",
                          "原题三项交叉任务的媒体身份"),
    "FACT01": link("test_dialogue_outcomes", "ToolClosureTests",
                   "given_premise_overrides_ambient_public_topic_but_explicit_verification_still_searches",
                   "给定前提分析和外部核实走不同路径", "原题因果分析"),
    "FACT02": facts("public_timeout_is_not_a_negative_answer_to_the_question", "核实超时不能冒充事件未发生"),
    "FACT03": facts("only_group_history_can_read_older_records_without_sending_them_to_the_web", "群史与公网授权分开"),
    "FACT05": facts("public_timeout_is_not_a_negative_answer_to_the_question", "外部结果不足时保留未核实", "原题日期、路线及假设推导"),
    "TIME01": timing("receipt_boundaries_and_overlapping_work", "配对回执边界可拆分，重叠区间不重复计时"),
    "TIME02": timing("receipt_boundaries_and_overlapping_work", "重叠时间与每轮不同的边界分别统计"),
    "TIME04": timing("accounting_preserves_failed_retried_and_background_calls_and_unknown_input", "分列失败、重试、后台与未知用量"),
    "TIME05": link("test_mention_tools", "MentionChatToolTests",
                  "two_slow_turns_do_not_hold_a_fast_reply_and_same_sender_keeps_order",
                  "慢检索等待期间另一人可完成", "配对时间、目标机差异和路由账单"),
    "TRACE01": Coverage(("test_reply_recovery_gate.GateTests.test_progress_status_and_answer_are_distinct_in_both_books",
                         "test_trace_foreground.ForegroundTrace.test_trace01_cancel_one_parallel_lookup_preserves_the_other_and_its_receipt",
                         "test_ajie_reply_trace.ReplyTraceTest.test_visible_fields_match_exact_request_and_are_encrypted_and_scoped"),
                        "并发检索分别追踪到取消和首答，分清进度、状态与正文，本机原文按群隔离", "真实搜索和微信收件"),
    "TRACE03": link("test_outbound_confirmation_ledger", "Scenarios", "server_text_number_follows_exact_send_and_keeps_same_wording_distinct",
                    "相同文本有各自的发送编号", "跨连接迟回执与未知缺口"),
    "ROOM01": link("test_addressed_answer", "AddressedAnswer", "mentions_used_as_examples_and_other_peoples_mentions_stay_quiet",
                   "给别人的艾特或示例不会触发回复", "原题未点名同行话题的人评"),
    "ROOM04": link("test_personality", "FixedPersonalityTests", "mention_of_other_person_and_command_do_not_call_model",
                   "不抢其他对象被点名的回合", "原题先被问、后退出的连续对话"),
    "KEEP06": link("test_learning_receipts", "ReceiptTests", "values_roles_and_explicit_year_are_bound_to_the_source",
                   "人物信息和数值按原发言人绑定", "是否自然记起偏好仍需人评"),
    "KEEP16": link("test_learning_receipts", "ReceiptTests", "values_roles_and_explicit_year_are_bound_to_the_source",
                    "人、值及旧出处绑定", "原题同名冲突与有条件引用的文案"),
    "PIC01": quoted_image("outer_wechat_quote_without_at_edits_the_exact_source_once", "按真实引用挑底图，只提交一次"),
    "PIC02": quoted_image("another_member_cannot_supply_material_to_the_first_members_waiting_job", "另一发言人的上传不会补入原任务"),
    "PIC03": image("safety_rejection_explains_reason_without_retry_or_raw_error", "审核拒绝终止，不重试或冒充成品",
                   "断流、排队与审核三种情况的原题对照"),
    "PIC05": image("1310_quoted_continuation_keeps_base_when_source_judge_prefers_recent_pictures", "新版候选不覆盖明确引用的旧底图"),
    "PIC06": quoted_image("reconnecting_does_not_edit_again_but_a_new_native_request_can", "重连不重画旧任务，新请求仍可独立投递",
                          "原题两人图像交叉合并与成品目验"),
    "VOICE01": link("test_history_media_properties", "VoiceProperties",
                    "voice_duration_is_measured_after_leading_silence", "语音时长从有效声音计", "真实音色的缩写、切换、吞字和听感"),
    "VOICE03": link("test_history_media_properties", "VoiceProperties",
                    "explicit_read_aloud_delivers_two_original_texts_over_the_old_length_limit",
                    "显式朗读保持原文与语音转交", "实际发音、负号与停顿人工听验"),
    "VOICE06": link("test_media_resources", "MediaTests", "spelled_identifier_preserves_latin_letters_and_embedded_zero",
                    "编号连写、带停顿、用中文数字时保留字母和零", "实际语音的角色名和编号逐字回听"),
    "VOICE08": link("test_media_resources", "MediaTests", "identifier_with_chinese_digits_keeps_one_pronunciation",
                    "编号的字母和中文数字连写、空格和标点形式读法一致", "回听两种音色有无重复、漏读或额外声音"),
    "VOICE04": link("test_personality", "FixedPersonalityTests", "fixed_voice_unknown_delivery_stops_without_text_resend",
                    "回执未知时停止剩余发送并避免文字重发", "原题确认首段并补后续段落"),
    "LEARN01": link("test_learning_release", "ReleaseBoundary", "quiet_restart_consumes_once_without_touching_next_start",
                    "后台恢复按边界消费一次", "连续格式错误及超时下的管理台状态"),
    "LEARN03": link("test_learning_receipts", "ReceiptTests", "retry_after_forgetting_drops_old_grants_but_retains_another_sender",
                    "学习重试不恢复已撤销授权，保留其他发言人材料", "原题纠错优先级及重启后实际游标"),
    "COMPLETE01": link("test_dialogue_outcomes", "HistoryPreviewTests", "long_answer_keeps_the_actual_conclusion_when_someone_praises_it",
                       "夸奖时仍保留旧长答真实结尾", "原题两段独立收件与自然接话"),
    "COMPLETE02": recovery("only_rejected_middle_and_untouched_tail_are_recovered", "只补明确拒收的中段和从未尝试的尾段"),
    "COMPLETE05": link("test_ajie_eval_text", "TextComparisonTests",
                       "decimal_point_sign_operator_word_boundary_and_numeric_tokens_are_not_layout",
                       "小数点、符号的改动与排版差异分开", "原题完整回显与分段对照"),
    "COMPLETE06": notice("confirmed_long_reply_retains_last_step_and_praise_needs_no_authorship_warning",
                         "完整回显的多段长答保留最终步骤", "原题两侧的尾段独立收件"),
    "COMPLETE08": link("test_utterance", "SplitTests", "keep_each_heading_with_its_body_before_splitting_long_paragraphs",
                       "标题与正文同段，整段装得下时一起送出", "实际写满八幕、四条逐件确认及收件顺序"),
    "COMPLETE09": link("test_reply_recovery_gate", "FollowupReceiptTests",
                       "literal_in_question_locates_own_part_without_reading_the_other_list",
                       "按本人同一轮分件找出原词，其他人的回显不抵扣", "真实提问的意图判断和用户侧收件时间"),
    "TRACE06": link("test_reply_recovery_gate", "FollowupReceiptTests",
                    "declining_resend_does_not_hide_the_late_confirmation_of_the_same_answer",
                    "禁止重发仍能追问迟到的回显，进度不充当正文", "日志丢失期间的真实回执时刻及收件观测"),
    "ROUTE01": gateway("helium_request_overrides_group_and_logs_must_confirm_the_route", "不能用降级或档位错误记录通过"),
    "ROUTE02": gateway("real_comparison_uses_offline_decisions", "判断器有独立离线路径"),
}
