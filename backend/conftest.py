"""pytest 入口的可选开关：把 testing 配置的库换成外部的一次性测试库。

设置 ``YUNNAN_TEST_DATABASE_URI`` 时（例如隔离 MySQL 实例里专用的 ``yunnan_batch2_test``），
同一批后端单测在真实 MySQL 上重跑：行锁、``FOR UPDATE``、大小写不敏感排序规则下的内容比较、
二进制内容 CAS 都是数据库的真实行为，而不是 SQLite 的近似。未设置时一切照旧（内存 SQLite）。

用例本身不识别目标库，选库的责任在运行脚本：生产库与验收库 ``yunnan_r02`` 都不得作为目标。
"""
import os

_EXTERNAL_URI = os.environ.get("YUNNAN_TEST_DATABASE_URI", "").strip()
if _EXTERNAL_URI:
    from applications.configs import config as _config

    _config["testing"].SQLALCHEMY_DATABASE_URI = _EXTERNAL_URI
    if _EXTERNAL_URI.startswith("sqlite") and ":memory:" not in _EXTERNAL_URI:
        # 文件库会被多个线程共用：sqlite3 默认不允许连接跨线程使用，并发时可能拿到别的线程建过的连接
        _config["testing"].SQLALCHEMY_ENGINE_OPTIONS = {
            "connect_args": {"check_same_thread": False, "timeout": 30},
        }
