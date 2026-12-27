from contextlib import closing
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

from wxbot_framework.storage.database import Database
from wxbot_framework.storage.migrations import initialize_base_schema, initialize_memory_schema


@cache
def empty_database() -> bytes:
    """只缓存正式迁移生成的空库字节，各用例仍独立打开文件并初始化成员和知识库。"""
    with TemporaryDirectory() as directory:
        path = Path(directory) / "empty.db"
        with closing(Database(path)) as database:
            db = database.connection()
            initialize_base_schema(db)
            initialize_memory_schema(db, path)
        # 关闭最后一个连接，确保 WAL 已写回主文件。
        return path.read_bytes()
