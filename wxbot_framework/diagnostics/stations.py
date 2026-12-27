"""Closed vocabulary shared by producers and reader; never accept dynamic text.

A new station or enum is a schema change. Keep this file in sync with the
station's integration test. Missing names are a visible schema gap, not a
reason to admit all ASCII strings.
"""
PUBLIC_STATIONS = frozenset("""
app.lifecycle management.command management.queue management.send ingress.received ingress.decision plugin.queue plugin.callback
delivery.attempt delivery.link delivery.observation delivery.request model.attempt
""".split())
SCOPED_STATIONS = frozenset("""
feature.sticker feature.identity feature.idiom feature.knowledge feature.knowledge.item
app.announcement image.upload image.change image.dispatch front.coverage front.provenance
delivery.link_set delivery.confirmation delivery.server_ack ingress.bridge_media background.hourly background.proactive background.proactive.candidate
learning.batch learning.commit learning.commit.item learning.context learning.proposal.item
summary.chunk summary.command summary.material summary.part
front.addition front.adopt front.continuation front.exit front.history_vote front.intent
front.merged front.override front.plan front.public_vote front.recovery front.replan front.route
front.snapshot front.stop history.allot history.begin history.bound history.chosen history.page
history.query history.read history.row history.scope history.selection history.stats history.survey
public.anchor public.authorized public.batch public.bind public.chosen public.close public.correction
public.evidence public.invoke public.project public.review public.selection public.followup public.skip reply.accept reply.cancel
reply.closed reply.fallback reply.interrupt reply.progress reply.recovered reply.recovery reply.research
reply.saved reply.tail writer.attempt writer.begin writer.checked writer.citation writer.claim
writer.completeness writer.draft writer.failed writer.message writer.memory_input writer.memory_item writer.numeric writer.part
writer.rejection writer.review writer.selected writer.source writer.submission writer.delivery_plan writer.remaining writer.context
image.consumed image.download image.download_start image.generate image.index image.pick
image.plan_requested image.plan_selected image.plan_source image.pool image.quote image.receive
image.role image.role_binding image.role_candidate image.saved image.scope image.selection image.visual
voice.asr voice.encode voice.encoded voice.fallback voice.fixed voice.part voice.plan voice.preference
voice.reclaim voice.reserve voice.review voice.sample voice.submit voice.synthesis voice.synthesized
voice.worker vision.attempt
front.address front.audience front.decision front.quote front.reference front.vote
plan.available plan.begin plan.cached plan.call plan.checked plan.close plan.item
plan.prefix plan.result slow.job
image.accept image.attempt_error image.binding image.consume image.delivery image.error
image.handoff image.material image.notice image.notice_guard image.observation image.option
image.plan image.plan_fallback image.question image.question_number image.queued image.read
image.reference image.reject image.result image.resume image.snapshot image.start image.status
image.submit image.vote image.worker_end song.ambiguous song.candidate song.catalog song.command
song.context song.convert song.follow song.matches song.order song.request song.resolve song.submit
song.track song.unavailable song.wish status.candidate status.discard status.draft status.end
status.handoff status.judge status.review
""".split())
STATIONS = PUBLIC_STATIONS | SCOPED_STATIONS
DETAIL = frozenset("""
front.vote front.history_vote front.public_vote image.role_candidate image.pick image.visual
image.option song.candidate song.order history.row writer.source writer.memory_item plan.item
""".split())
PLUGINS = frozenset("""
chat_records chat_summary echo id_responder idiom_chain knowledge member_identity
mention_chat personality proactive_chat stickers fixture
repeat voice_reply voice_recognition vision web_search image_generation cold_reply
memory_learning scheduled_chat memory_recall song_request
""".split())
EDGES = frozenset("""
caused_by consumes produced reply_to supersedes cancels retries derived_from observed_by
""".split())
TAGS = frozenset("""
answer progress status repeat
messages sources chosen rows public votes questions citations limited
automatic bound judge all any chat commands day earliest filter_since filter_until find_people
latest narrowed no_new_copy read_context resumed since spread total until verbatim volume with_subject
identity binding not_four_characters head_mismatch already_used model_check model_not_idiom lexicon
model_accepted memory_read previous_attempt send callback reply_called reply_unanswered reply_banter
silent_transaction silent_conversation silent_bot_just_spoke silent_irrelevant
bridge_quote_unparsed bridge_sender_unparsed worker_unavailable not_queued unsupported_shape
missing_payload transcribe_failed discarded transcript_ready batch candidate_context commit consider
context_reset current_snapshot extractor_result generation partition planner_vote prepared rejected
reply scheduled_slot selected_rows skip wait recheck scheduled material_target consumed interjection
authorization allowed execute final_summary part_notes final_merge merge_notes session_window daily_limit
cooldown message_volume checked speaker_volume quiet_window model_choice shared_budget deferred
no_fresh_source receipt_count receipt_mismatch speaker_mismatch claim_unverified rules_checked
selected outer_pending committed today recent last group user
account allocation approved attempt budget cached call_budget citation_packet cited claimed cold
deadline declined direct exhaustive_claim expired_at_accept explicit_review follow initial
invalid_result judge_error mixed new_input not_projected ordinary other_or_modified output_limit
ranked recover refine requested_cancel requested_silence resolved restricted retry rewrite same_draft
snapshot speaker status_only stop unconfirmed votes wall web_blocked result released shutdown
parse model_error
answered_early call_limit invalid_reply merged no_answer no_material no_result
operator_cancelled queue_expired queue_stopped snapshot_expired superseded withdrawn
admin allow audible_samples busy candidate decode disabled explicit fallback frame image_quality
incoming incomplete inspect interval invalid_metadata length_mismatch limit_samples multiline
not_installed outgoing pause pcm plan previous prompt raw_samples recognized record reset samples
zh en ja auto seed segment sensevoice_int8 sent silk sound system_failed text_tail tool unsupported_format visual
warmup worker worker_failed original standard thumbnail free absent wrong_room old await_input member_busy
started returned failed ready queued available created cancelled error pending unknown
other ended missing closed dropped invalid skipped stopped active enqueued exhausted
inactive sender_excluded unconsumed full queue_full ok returned false true accepted expired
cold_plugins conflict connect connected disconnect framework_ready history_deleted
history_failed history_inserted history_not_inserted learn_notified linked
maintenance_group maintenance_private no_plugin_dispatch not_allowed not_observable
plugins revoke runtime validation ledger session send_lock pacing guard prepare backend
unspecified bridge_callback server_ack_derived bridge_observation observation_unverified
submit_unknown not_submitted server_ack_only backend_submit_only confirmation_pending
image text voice video file sticker emoji attachment
intent write local_history history_scope vision public_search other
recent profile fact research on_demand history_stats search_messages read_profile
summarize_person read_corrections search_public read_memory find_member identify_person
read_summary read_messages read_person read_history read_knowledge read_members read_people
next authority source quote_audience ref handoff amend scope history public correction
available_source continue_history picture_relation image_detail image_resume
silent song song_any song_list create edit ask_song ask_asset ask_region ask_spec legacy
clarify paused image_input text_input field_input safe_text ambient bot yes no none use
independent same topic person material given lookup prior_quote present asset image_picture
image_words image_provide image_delegate image_revise_sources image_status image_cancel
image_new image_replace delegate provide confirm other_option row extra booked envelope
following name nickname no_calls quote shape structural typed windows
delivery_status search_status wait_status topic_missing planned running
member unknown unavailable bot author self sender human
answer await_photo base blocked cancel catalog check clarify_choice command connection
current duplicate empty encoded extracted format identified interrupted invalid_length speaker_label fabrication_claim
invalid_style invent_appearance known last missing_required new no_candidate no_draft
no_solo not_current not_grounded obtained picture portrait portrait_fiction progress
question_changed quote_changed random read reference replace replace_blocked review
revise revise_sources revision send_guard stage_changed stale status style subject submit
submitted timeout too_long uncertain unsupported_receive unsupported_send unverified
words planning needs_input submitting waiting sending complete failed delivery_unknown
quoted unquoted unbound unclear new_only answering added existing title alias version
artist artist_title artist_alias relation
""".split())
