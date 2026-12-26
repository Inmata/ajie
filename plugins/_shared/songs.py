"""对话与点歌共用的请求识别和曲目展示。"""
import re


SONG_CAPABILITY = ("群聊点歌播放正式曲库里预先录好的歌曲片段。默认清唱；想听人声加伴奏，可以说“带伴奏唱《歌名》”"
                   "或发 /点歌 伴奏 歌名。问到片段长度或缺了哪一段时，说明播放的是已录选段；具体选段原因要有制作记录。")
RANDOM_SONG = re.compile(r"(?:请|给我|帮我)?(?P<choice>随便|随机)?(?:来|清唱|唱|点|放|听)(?:一?首)?(?:歌|清唱版?)?[吧呗嘛啊呀啦！!。？?\s]*")


def nickname_call(text, aliases):
    names = sorted({"A姐", "A 姐", "A哥", *aliases}, key=len, reverse=True)
    for name in names:
        if text.lstrip().casefold().startswith(name.casefold()):
            tail = text.lstrip()[len(name):]
            if re.match(r"^[\s，,！!：:、]|^(?:请|你能|你可以|帮我|给我|清唱|唱一?首|来一?首|我想听)", tail):
                return tail.lstrip(" \t\n，,！!：:、")
    return None


def direct_song_mode(text):
    if re.fullmatch(r"(?:看(?:看|一下)?|查(?:查|一下)?)?(?:歌单|曲库)[吧呗嘛啊呀啦！!。？?\s]*", text):
        return "song_list"
    request = RANDOM_SONG.fullmatch(text)
    if request and request["choice"]:
        return "song_any"


def label(title, artist, version):
    return (artist + "的" if artist else "") + f"《{title}》" + (f"（{version}）" if version else "")
