"""标识符工具：生成与规范化。

`new_id` 与 `canonical_uuid` 必须成对使用——写入时生成小写连字符格式，
读入时再规范化一次，这样即使调用方传了大写或带空格的值，身份比较也不会漂移。
"""

from typing import Annotated
from uuid import UUID, uuid4

from pydantic import BeforeValidator, WithJsonSchema


def new_id() -> str:
    """生成新的实体主键（小写连字符 UUID）。"""
    return str(uuid4())


def canonical_uuid(value: str) -> str:
    return str(UUID(str(value).strip()))


EntityId = Annotated[
    str,
    BeforeValidator(canonical_uuid),
    WithJsonSchema({"type": "string", "format": "uuid"}),
]
