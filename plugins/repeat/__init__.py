"""只复读符合条件的消息，不调用语言模型。"""
from .._shared.participation import Participation


class Plugin(Participation):
    repeat_only = True
