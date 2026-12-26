"""微信群点歌使用试听通过的曲库，缺歌登记在共享数据库。"""
import json
import random
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path

from wxbot_framework import diagnostics as diag
from wxbot_framework.integrations.media_evidence import locator
from wxbot_framework.conversation.mention_tools import _within
from wxbot_framework.conversation.reply_voice import reply_in_voice, write_reply
from wxbot_framework.conversation.tool_router import ActionDecision
from wxbot_framework.integrations.llm import LLMError
from wxbot_framework.integrations.voice_encode import song_voice_clip


SONG_CAPABILITY = ("群聊点歌播放正式曲库里预先录好的歌曲片段。默认清唱；想听人声加伴奏，可以说“带伴奏唱《歌名》”"
                   "或发 /点歌 伴奏 歌名。问到片段长度或缺了哪一段时，说明播放的是已录选段；具体选段原因要有制作记录。")


def nickname_call(text, aliases):
    names = sorted({"A姐", "A 姐", "A哥", *aliases}, key=len, reverse=True)
    for name in names:
        if text.lstrip().casefold().startswith(name.casefold()):
            tail = text.lstrip()[len(name):]
            if re.match(r"^[\s，,！!：:、]|^(?:请|你能|你可以|帮我|给我|清唱|唱一?首|来一?首|我想听)", tail):
                return tail.lstrip(" \t\n，,！!：:、")
    return None


SIMPLE_TITLE = re.compile(
    r"(?:我(?:想|要)听|(?:请|帮我|给我)?(?:清唱|唱|来|放|点)(?:一?首|一下|个)?)?\s*"
    r"(?:(?P<artist>[^《》的，。？！,!?]{1,40})的)?《(?P<title>[^《》]{1,80})》"
    r"(?:的?(?P<style>清唱版?|伴奏版|带伴奏版))?[吧呗嘛啊呀啦！!。？?\s]*")
PLAY_STYLE_WORDS = r"清唱|纯人声|不要带?伴奏|不带伴奏|不要清唱|带上?伴奏|加上?伴奏|有伴奏"
PLAY_PREFIX = re.compile(r"(?:麻烦|请)?你?(?:能不能|可不可以|可以|能)?(?:现在)?(?:帮我|给我)?\s*"
                         rf"(?P<style>{PLAY_STYLE_WORDS})?\s*(?P<verb>清唱|唱|点播|播放|点|放|来|我想听|我要听|想听)\s*")
PLAY_ENDING = re.compile(r"(?:好吗|好不好|可以吗|行吗|[吧呗嘛啊呀啦吗])?[！!。？?～~\s]*$")
PLAY_STYLE = re.compile(rf"^(.+?)\s*[,，、]?\s*的?\s*((?:{PLAY_STYLE_WORDS}|伴奏)版?)$")
QUOTED_TARGET = re.compile(r"(?:([^《》的，。？！,!?]{1,40})的\s*)?《([^《》]{1,80})》")
FOLLOW_STYLE = re.compile(r"(?:把)?(?:这首歌?|刚才那首|上一首)?(?:再|也)?(?:换回|换成|换个|换|来个|来|要|听)?"
                          r"(?:个)?(?P<style>清唱|纯人声|不要伴奏|加上伴奏|加伴奏|带伴奏|有伴奏|伴奏)(?:版)?(?:的)?[吧呗啊！!。？?\s]*")
SENT_SONG = re.compile(r"唱了(?P<artist>.*?)的《(?P<title>[^《》]+)》(?:（(?P<version>[^（）]+)）)?")
RANDOM_SONG = re.compile(r"(?:请|给我|帮我)?(?P<choice>随便|随机)?(?:来|清唱|唱|点|放|听)(?:一?首)?(?:歌|清唱版?)?[吧呗嘛啊呀啦！!。？?\s]*")
TARGET_PROMPT = """从当前点歌、明确引用与同一人的相关往来提取歌曲和唱法。只返回 JSON，键为 歌名、歌手、版本、清唱、任选。
用正式曲库的歌名、别名、歌手和版本比对请求。歌名可返回请求人说的别名。同名时只保留请求人指定的条件。点了库外歌曲或歌手版本时保留原话，不能改选库中相似的曲目。
歌名、指定的原唱和版本都要从原话逐字摘取，不从常识补歌手。星瞳和 A 姐作为演唱请求的接收人不用填。
版本只填点歌人指定的原曲版本如现场版。清唱单独填 JSON 布尔值，默认 true。本轮要清唱、只听人声、不要 BGM 或没提伴奏都是 true。只有本轮明确要带伴奏、加背景音乐或不要清唱才填 false。要伴奏版仍然要唱人声。
只要求随便唱一首时任选为 true，即使指定了要不要伴奏，歌名仍留空。点了具体歌曲、歌手或指代某首时任选为 false。
引用与历史只用于辨认歌曲。指代优先看明确引用，其次看最近实际唱过的歌；新点一首不继承唱法。指代不清或多首无法选定时歌名留空。缺少的字符串留空。"""
SONG_TARGET_SECONDS = 20
_SONG_PAGE_BYTES = 640


def _song_pages(entries, separator):
    """Keep data intact; leave room for the model's short introduction."""
    page = []
    for entry in entries:
        if page and len(separator.join((*page, entry)).encode("utf-8")) > _SONG_PAGE_BYTES:
            yield separator.join(page)
            page = []
        page.append(entry)
    if page:
        yield separator.join(page)


def follow_song(text, transcript):
    style = FOLLOW_STYLE.fullmatch(text.strip())
    song = SENT_SONG.fullmatch(transcript.removeprefix("[语音] ").removesuffix("（清唱）").removesuffix("（带伴奏）"))
    if style or song:
        diag.emit("song.follow", matched=bool(style and song), present=bool(song), required=bool(style))
    if style and song:
        return ActionDecision("song", title=song["title"], artist=song["artist"],
                              version=song["version"] or "", a_cappella=style["style"] in ("清唱", "纯人声", "不要伴奏"))


def command_song(args):
    parts = args.split(maxsplit=1)
    style = parts[0] if parts and parts[0] in ("清唱", "伴奏", "带伴奏") else ""
    title = args[len(style):].strip()
    match = SIMPLE_TITLE.fullmatch(title)
    diag.emit("song.command", present=bool(title), matched=bool(match), required=bool(style),
              solo=style not in ("伴奏", "带伴奏") and "伴奏" not in ((match["style"] or "") if match else ""))
    if match:
        return ActionDecision("song", title=match["title"], artist=match["artist"] or "",
                              a_cappella=style not in ("伴奏", "带伴奏") and "伴奏" not in (match["style"] or ""))
    return ActionDecision("song" if title else "song_any", title=title, a_cappella=style not in ("伴奏", "带伴奏"))


def direct_song_mode(text):
    if re.fullmatch(r"(?:看(?:看|一下)?|查(?:查|一下)?)?(?:歌单|曲库)[吧呗嘛啊呀啦！!。？?\s]*", text):
        return "song_list"
    request = RANDOM_SONG.fullmatch(text)
    if request and request["choice"]:
        return "song_any"


def contextual_song(text, plan, scene, current_song, previous):
    if plan.mode == "song_list":
        return ActionDecision("song_list")
    if plan.mode == "song_any":
        return ActionDecision("song_any", song_evidence=(text, ""))
    if current_song:
        return current_song
    quote = scene.rows.get(scene.scoped_quote, {}).get("text", "")
    last = previous.text if previous and previous.voice_action == "点歌" and not previous.other_recipient else ""
    follow = follow_song(text, quote or last)
    diag.emit("song.context", matched=bool(follow), mode="quote" if quote else "last" if last else "none")
    if follow:
        return follow
    materials = dict(plan.materials)
    linked = scene.rows.get(plan.ref)
    if linked and linked["sender_id"] == scene.sender_id and not linked.get("bot_generated") and not quote:
        materials[plan.ref] = linked["text"]
    evidence = (text, quote, *materials.values())
    if last and not quote:
        evidence += (last,)
    return ActionDecision("song", song_evidence=evidence)


def resolve_song_request(ctx, decision, songs, stopped):
    evidence = decision.song_evidence
    current = evidence[0].strip()
    if decision.mode == "song_any" and RANDOM_SONG.fullmatch(current):
        return decision
    task = {"当前点歌": current, "引用": evidence[1], "与请求人的近期往来": evidence[2:],
            "正式曲库": [{"歌名": s.title, "别名": s.aliases, "歌手": s.artist, "版本": s.version} for s in songs]}
    try:
        values = _within(lambda: ctx.llm.complete_json(TARGET_PROMPT, json.dumps(task, ensure_ascii=False),
                                                       max_tokens=180, repair=False), SONG_TARGET_SECONDS, stopped)
    except (LLMError, TimeoutError, ValueError) as exc:
        ctx.logger.warning("点歌曲名提取失败：%s", type(exc).__name__)
        values = None
    # 即使模型超时或从历史选错歌，明确写在本轮的点名和唱法仍以原话为准。
    named = named_song(current, songs)
    if named:
        diag.emit("song.resolve", mode="current", returned=values is not None, solo=named.a_cappella)
        return named
    if values is None:
        diag.emit("song.resolve", mode="unavailable")
        return replace(decision, mode="song", error="song_target_unavailable")
    fields = []
    for key in ("歌名", "歌手", "版本"):
        value = values.get(key, "")
        if not isinstance(value, str):
            diag.emit("song.resolve", mode="invalid", ordinal=len(fields))
            return replace(decision, mode="song")
        value = value.strip()
        if len(value) > 80 or (value and not any(value.casefold() in s.casefold() for s in evidence)):
            diag.emit("song.resolve", mode="not_grounded", ordinal=len(fields))
            return replace(decision, mode="song")
        fields.append(value)
    solo = values.get("清唱", True)
    if type(solo) is not bool:
        diag.emit("song.resolve", mode="invalid_style")
        return replace(decision, mode="song")
    title, artist, version = fields
    any_song = not any(fields) and values.get("任选", decision.mode == "song_any") is True
    diag.emit("song.resolve", mode="random" if any_song else "extracted", solo=solo, present=bool(title))
    return replace(decision, mode="song_any" if any_song else "song", title=title, artist=artist,
                   version=version, a_cappella=solo)


def norm(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def label(title, artist, version):
    return (artist + "的" if artist else "") + f"《{title}》" + (f"（{version}）" if version else "")


def title_version(title, version):
    suffix = re.fullmatch(r"(.+?)[（(]([^()（）]+版|live|remix)[)）]", title, re.IGNORECASE)
    if suffix and (not version or norm(suffix[2]) == norm(version)):
        return suffix[1].strip(), suffix[2]
    return title, version


def _solo(style):
    return not style or style.startswith(("清唱", "纯人声", "不要伴奏", "不要带伴奏", "不带伴奏"))


def play_targets(body, solo):
    # 歌名本身可能带量词、语气词或标点，先匹配完整原文。
    for target in dict.fromkeys((body, re.sub(r"^(?:一?首|一段|一下|个)\s*", "", body))):
        for phrase in dict.fromkeys((target, PLAY_ENDING.sub("", target).rstrip())):
            yield phrase, solo
            style = PLAY_STYLE.fullmatch(phrase)
            if style:
                yield style[1].rstrip(), _solo(style[2])


@dataclass(frozen=True)
class Song:
    title: str
    artist: str
    version: str
    aliases: tuple
    audio: Path
    vocal_audio: Path | None = None

    # Read instance and row, not a claim to have re-hashed an on-disk catalog or audio.
    catalog_ref: str | None = field(default=None, kw_only=True, repr=False, compare=False)
    ordinal: int = field(default=0, kw_only=True, repr=False, compare=False)

    def matches(self, title, artist, version):
        if artist and norm(artist) != norm(self.artist):
            return self._match(False, "artist")
        if version and norm(version) != norm(self.version):
            return self._match(False, "version")
        primary = norm(self.title)
        names = {primary, *(norm(s) for s in self.aliases)}
        key = norm(title)
        if key in names:
            return self._match(True, "title" if key == primary else "alias")
        performer = norm(self.artist)
        for prefix in (performer + "的", performer):
            if key.startswith(prefix) and key[len(prefix):] in names:
                return self._match(True, "artist_title" if key[len(prefix):] == primary else "artist_alias")
        return self._match(False, "name")

    def _match(self, matched, reason):
        if self.catalog_ref is not None and self.ordinal < _TRACE_ROWS:
            diag.emit("song.candidate", subject=self.catalog_ref, ordinal=self.ordinal, reason=reason, matched=matched)
        return matched


_TRACE_ROWS = 128


def complete_play_request(text, songs):
    """Exact present-turn request, never a bare title or a title extracted from a longer sentence."""
    prefix = PLAY_PREFIX.match(text)
    if not prefix:
        return None
    if (prefix["verb"] in ("点", "放", "来") and not prefix["style"]
            and not re.match(r"(?:一?首|《)", text[prefix.end():])):
        return None
    return _play_target(text, songs, prefix)


def _play_target(text, songs, prefix):
    for target, solo in play_targets(text[prefix.end():].strip(), _solo(prefix["style"])):
        title, version = title_version(target, "")
        quoted = QUOTED_TARGET.fullmatch(title)
        artist = ""
        if quoted:
            artist, title = quoted[1] or "", quoted[2]
        if any(song.matches(title, artist, version) for song in songs):
            return ActionDecision("song", title=title, artist=artist, version=version, a_cappella=solo)


def named_song(text, songs):
    title, version = title_version(text, "")
    if any(song.matches(title, "", version) for song in songs):
        return ActionDecision("song", title=title, version=version)
    prefix = PLAY_PREFIX.match(text)
    if prefix and (target := _play_target(text, songs, prefix)):
        return target
    match = SIMPLE_TITLE.fullmatch(text)
    if match and not re.search(r"你唱|想听|帮我|来首|给我唱|伴奏|清唱|BGM|人声", match["artist"] or "", re.I):
        return ActionDecision("song", title=match["title"].strip(), artist=(match["artist"] or "").strip(),
                              a_cappella="伴奏" not in (match["style"] or ""))


class Songbook:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else Path.home() / "Downloads" / "星瞳点歌库"

    def separate_request(self, text):
        """A fresh order needs its own decision, not a vote to amend an earlier text."""
        if len(text) > 85 or not PLAY_PREFIX.match(text):
            return False
        try:
            return complete_play_request(text.strip(" 。!?！？"), self.catalog()) is not None
        except (OSError, ValueError, TypeError, KeyError):
            return False

    def catalog(self):
        songs = json.loads((self.directory / "曲库.json").read_text("utf-8-sig"))["songs"]
        if not isinstance(songs, list):
            raise ValueError("曲库缺少歌曲列表")
        result = []
        catalog_ref = diag.new_ref() if diag.active() and diag.current_scope() else None
        for row in songs:
            title, artist, audio = row["title"], row["artist"], row["audio"]
            version, aliases = row.get("version", ""), row.get("aliases", [])
            if (not all(isinstance(s, str) and s.strip() for s in (title, artist, audio))
                    or not isinstance(version, str) or not isinstance(aliases, list)
                    or not all(isinstance(s, str) for s in aliases)):
                raise ValueError("曲库条目不完整")
            title, version = title_version(title, version)
            vocal = row.get("vocalAudio")
            result.append(Song(title, artist, version, tuple(aliases), self.directory / audio,
                               self.directory / vocal if vocal else None, catalog_ref=catalog_ref, ordinal=len(result)))
        if catalog_ref:
            diag.emit("song.catalog", subject=catalog_ref, count=len(result), limit=_TRACE_ROWS,
                      truncated=len(result) > _TRACE_ROWS)
        return result

    def respond(self, message, ctx, action, guard, send_guard, stopped):
        def reply(intent, facts, *, verbatim=()):
            text = write_reply(ctx, message, intent=intent, facts=facts, verbatim=verbatim, delivery_guard=guard,
                               timeout=SONG_TARGET_SECONDS)
            return text if text and ctx.reply(message, text, delivery_guard=send_guard) else ""

        def list_songs(intent, entries):
            last = ""
            pages = tuple(_song_pages(entries, "、"))
            for index, page in enumerate(pages, 1):
                delivered = reply(intent, {"条目数": len(entries), "本页": index, "总页数": len(pages)},
                                  verbatim=(page,))
                if not delivered:
                    break
                last = delivered
            return last

        try:
            songs = self.catalog()
        except (OSError, ValueError, TypeError, KeyError) as exc:
            diag.emit("song.unavailable", reason="catalog")
            ctx.logger.warning("点歌读取正式曲库失败：%s", exc)
            return reply("说明本次未能读取曲库", {"曲库可读": False})
        if action.song_evidence:
            action = resolve_song_request(ctx, action, songs, stopped)
        catalog = songs[0].catalog_ref if songs else None
        diag.emit("song.request", subject=catalog, mode=action.mode if action.mode in
                  ("song", "song_list", "song_any") else "unknown", solo=action.a_cappella,
                  present=bool(action.title), count=len(songs))
        if action.mode == "song_list":
            if not songs:
                return reply("说明曲库现在没有可选歌曲", {"曲库条目数": 0})
            return list_songs("告诉对方下列是曲库现有歌曲", [label(s.title, "", s.version) for s in songs])
        if action.mode == "song_any":
            pool = [s for s in songs if s.vocal_audio] if action.a_cappella else songs
            if catalog:
                for song in songs[:_TRACE_ROWS]:
                    diag.emit("song.candidate", subject=catalog, ordinal=song.ordinal, reason="random",
                              matched=not action.a_cappella or bool(song.vocal_audio))
            if songs and not pool:
                diag.emit("song.unavailable", subject=catalog, reason="no_solo")
                return reply("说明本次不能随机播放清唱", {"清唱条目数": 0, "曲库条目数": len(songs)})
            candidates = random.sample(pool, len(pool))
        else:
            if not action.title:
                if action.error == "song_target_unavailable":
                    return reply("说明本次未能识别点歌要求，指向所附用法",
                                 {"已识别歌曲": False}, verbatim=("/点歌 歌名",))
                return reply("请对方指定一首歌", {"已识别歌曲": False})
            title, version = title_version(action.title, action.version)
            candidates = [s for s in songs if s.matches(title, action.artist, version)]
            if catalog:
                diag.emit("song.matches", subject=catalog, count=len(songs), matched_count=len(candidates),
                          truncated=len(songs) > _TRACE_ROWS)
            if not candidates:
                with guard():
                    result = self.register(ctx, title, action.artist, version)
                diag.emit("song.wish", subject=catalog, status=result)
                return reply("告知库外点歌的登记结果",
                             {"请求歌曲": label(title, action.artist, version),
                              "结果": {"added": "本次已新增", "existing": "此前已登记",
                                     "failed": "本次未写入"}[result],
                              "状态": "待管理员录入" if result != "failed" else "登记失败"})
            if len(candidates) > 1:
                diag.emit("song.ambiguous", subject=catalog, count=len(candidates))
                return list_songs("请对方从所附同名歌曲中选择一个版本",
                                  [label(s.title, s.artist, s.version) for s in candidates])
        if not candidates:
            return reply("说明曲库现在没有可选歌曲", {"曲库条目数": 0})
        if catalog:
            for rank, song in enumerate(candidates[:_TRACE_ROWS]):
                diag.emit("song.order", subject=catalog, rank=rank, ordinal=song.ordinal, count=len(candidates),
                          truncated=len(candidates) > _TRACE_ROWS)
        if "voice.send" not in ctx.capabilities:
            diag.emit("song.unavailable", subject=catalog, reason="unsupported_send")
            return reply("说明本次不能播放微信语音条", {"连接支持发语音": False})
        for rank, song in enumerate(candidates):
            audio = song.vocal_audio if action.a_cappella else song.audio
            clip_ref = diag.new_ref() if catalog else None
            if catalog:
                diag.emit("song.track", subject=clip_ref, parent=catalog, rank=rank, ordinal=song.ordinal,
                          available=bool(audio), solo=action.a_cappella, target_ref=locator(audio) if audio else None)
            if not audio:
                return reply("说明清唱版未录好，指向所附的伴奏点歌命令",
                             {"歌曲": label(song.title, song.artist, song.version),
                              "清唱版本可用": False, "曲库登记了伴奏片段": True},
                             verbatim=(f"/点歌 伴奏 {song.title}",))
            try:
                clip = song_voice_clip(audio)
            except (OSError, ValueError, ImportError, RuntimeError) as exc:
                diag.emit("song.convert", subject=clip_ref, parent=catalog, status="failed",
                          fallback=rank + 1 < len(candidates))
                ctx.logger.warning("点歌片段暂不可用：%s %s", song.title, exc)
                continue
            diag.emit("song.convert", subject=clip_ref, parent=catalog, status="encoded",
                      bytes=len(clip) if isinstance(clip, bytes) else None)
            transcript = "唱了" + label(song.title, song.artist, song.version)
            transcript += "（清唱）" if action.a_cappella else "（带伴奏）"
            submitted = ctx.reply_voice(message, clip, transcript=transcript, delivery_guard=send_guard)
            diag.emit("song.submit", subject=clip_ref, parent=catalog, submitted=bool(submitted))
            ctx.logger.info("点歌原生语音：曲名=%s 提交=%s", song.title, submitted)
            return transcript if submitted else ""
        return reply("说明录好的歌曲片段本次未能播放", {"可播放片段": 0})

    @staticmethod
    def register(ctx, title, artist, version):
        title_key, artist_key, version_key = (norm(s) for s in (title, artist, version))
        try:
            with ctx.members.database.transaction() as db:
                existing = {r[0] for r in db.execute(
                    "SELECT artist_key FROM song_wishes WHERE title_key=? AND version_key=?", (title_key, version_key))}
                added = artist_key not in existing
                if added and artist_key and "" in existing:
                    db.execute("UPDATE song_wishes SET artist_key=?, artist=? WHERE title_key=? AND version_key=? "
                               "AND artist_key=''", (artist_key, artist, title_key, version_key))
                    added = False
                elif added and not artist_key and len(existing) == 1:
                    added = False
                elif added:
                    db.execute("INSERT INTO song_wishes(title_key,artist_key,version_key,title,artist,version) "
                               "VALUES(?,?,?,?,?,?)", (title_key, artist_key, version_key, title, artist, version))
        except sqlite3.Error:
            ctx.logger.exception("点歌写入想听清单失败")
            return "failed"
        return "added" if added else "existing"

    def show_wishes(self, message, ctx):
        if not ctx.members.is_admin(message.sender_id):
            ctx.reply(message, "想听清单由管理员查看。想听哪首可以直接叫我唱。")
            return
        try:
            songs = self.catalog()
            with ctx.members.database.transaction() as db:
                rows = db.execute("SELECT rowid,title,artist,version FROM song_wishes ORDER BY rowid").fetchall()
                pending = []
                for key, title, artist, version in rows:
                    if any(s.matches(title, artist, version) for s in songs):
                        db.execute("DELETE FROM song_wishes WHERE rowid=?", (key,))
                    else:
                        pending.append(label(title, artist, version))
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            ctx.logger.exception("点歌查询待补录清单失败")
            reply_in_voice(ctx, message, intent="说明本次未能读取想听清单", facts={"清单可读": False})
            return
        if not pending:
            reply_in_voice(ctx, message, intent="说明想听清单没有待补录歌曲", facts={"待补录歌曲数": 0})
            return
        pages = tuple(_song_pages(pending, "\n"))
        for index, page in enumerate(pages, 1):
            if not reply_in_voice(ctx, message, intent="把所附的待补录曲目报给管理员",
                                  facts={"待补录歌曲数": len(pending), "本页": index, "总页数": len(pages)},
                                  verbatim=(page,)):
                return
