"""统一时钟：所有落库时间戳都走这里，避免各模块各自实现出微妙的差异。

为什么单独一个文件而不是散落在各 `models.py`：

- 之前 alerts / analytics / notifications 三个模块各写了一份逐字相同的
  `utcnow`，四处 `new_id` 同理——重复本身不是大问题，**改一处漏三处**才是；
- 时间戳口径必须是「带时区的 UTC」，不能有模块退化成 naive datetime，
  否则跨模块比较会出现 8 小时静默偏差。
"""

from datetime import UTC, datetime


def utcnow() -> datetime:
    """当前 UTC 时间（带时区），用于 ORM 默认值与审计字段。"""
    return datetime.now(UTC)
