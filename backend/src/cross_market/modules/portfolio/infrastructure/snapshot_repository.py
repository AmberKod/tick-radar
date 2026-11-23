from hashlib import sha256

from sqlalchemy import text

from cross_market.modules.portfolio.application.accounts import lock_sqlite
from cross_market.shared.exceptions import AppError


async def lock_snapshot_writes(session):
    """锁持续到请求事务结束，取得锁之前不建立账本一致读快照。"""
    connection = await session.connection()
    if connection.dialect.name == "mysql":
        database = await session.scalar(text("SELECT DATABASE()"))
        key = "tickradar:" + sha256(str(database).encode()).hexdigest()[:32] + ":snapshots"
        if await session.scalar(text("SELECT GET_LOCK(:key, 5)"), {"key": key}) != 1:
            raise AppError(503, "SNAPSHOT_WRITE_BUSY", "快照创建繁忙，请稍后重试")

        async def release(connection):
            if await connection.scalar(text("SELECT RELEASE_LOCK(:key)"), {"key": key}) != 1:
                raise AppError(503, "SNAPSHOT_LOCK_RELEASE_FAILED", "快照写入连接需重建")
            await connection.rollback()

        session.info.setdefault("connection_finalizers", []).append(release)
    elif connection.dialect.name == "sqlite":
        await lock_sqlite(session)
