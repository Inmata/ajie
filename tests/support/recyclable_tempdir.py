"""仅为测试创建独立的标准临时目录，由上下文管理器清理。"""
from tempfile import TemporaryDirectory as RecyclableTemporaryDirectory
