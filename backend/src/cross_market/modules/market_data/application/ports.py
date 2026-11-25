from datetime import datetime
from typing import Protocol


class ProviderFailure(Exception):
    """供应商请求失败；只保存稳定错误码，不携带上游原文。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class QuoteSource(Protocol):
    """行情源契约：代码映射、原始记录解析与批量抓取由同一实现负责。

    不同供应商的证券代码与字段布局不同，调用方不应假定某一家的前缀或分隔符。
    """

    name: str

    def symbol_key(self, symbol: str) -> str | None:
        """返回该源的供应商代码；未验证覆盖的证券返回 None，不猜测。"""
        ...

    def parse(self, symbol: str, raw: str) -> dict:
        """把供应商原始记录解析为统一字段；无效记录抛 ValueError。"""
        ...

    async def fetch(self, symbols: list[str]) -> tuple[dict[str, str], datetime]:
        """批量抓取，返回 {供应商代码: 原始记录} 与接收时刻。"""
        ...


class QuoteCache(Protocol):
    async def read(self, symbol: str) -> str | None: ...

    async def read_many(self, symbols: list[str]) -> list[str | None]: ...

    async def write(
        self,
        symbol: str,
        payload: str,
        owner: str | None = None,
        ttl: int = 3600,
        publication_guard: tuple[str, str] | None = None,
    ) -> bool: ...

    async def acquire(self, symbol: str) -> str | None: ...

    async def take_budget(self) -> bool: ...
