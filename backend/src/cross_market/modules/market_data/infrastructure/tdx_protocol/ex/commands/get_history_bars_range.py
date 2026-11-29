"""获取扩展行情历史K线（按日期范围）。"""

import struct
import threading
from datetime import date

from ...commands.base import BaseCommand
from ...exceptions import TdxDecodeError
from ..models import ExInstrumentBar


class GetExHistoryInstrumentBarsRangeCmd(BaseCommand[list[ExInstrumentBar]]):
    """按日期范围获取历史K线数据。"""

    _seqid: int = 1
    _seq_lock = threading.Lock()

    def __init__(self, market: int, code: str, start_date: int, end_date: int) -> None:
        self.market = market
        self.code = code.encode("utf-8")
        self.start_date = start_date
        self.end_date = end_date

    def build_request(self) -> bytes:
        pkg = bytearray.fromhex("01")
        with self._seq_lock:
            seqid = self.__class__._seqid
            self.__class__._seqid = (seqid + 1) % 256
        pkg.extend(struct.pack("<B", seqid))
        pkg.extend(bytearray.fromhex("38 92 00 01 16 00 16 00 0D 24"))
        pkg.extend(struct.pack("<B9s", self.market, self.code))
        pkg.extend(bytearray.fromhex("07 00"))
        pkg.extend(struct.pack("<II", self.start_date, self.end_date))
        return bytes(pkg)

    @staticmethod
    def _parse_date(num: int) -> tuple[int, int, int]:
        year = num // 2048 + 2004
        month = (num % 2048) // 100
        day = (num % 2048) % 100
        return year, month, day

    @staticmethod
    def _parse_time(num: int) -> tuple[int, int]:
        return num // 60, num % 60

    def parse_response(self, body: bytes) -> list[ExInstrumentBar]:
        pos = 12  # skip 12-byte header
        if pos + 2 > len(body):
            raise TdxDecodeError("history range response header is truncated")
        (ret_count,) = struct.unpack("<H", body[pos : pos + 2])
        pos += 2
        if pos + ret_count * 32 > len(body):
            raise TdxDecodeError("history range response records are truncated")
        results: list[ExInstrumentBar] = []
        for _ in range(ret_count):
            record_start = pos
            (d1, d2, open_p, high, low, close_p, position, trade, settlement) = struct.unpack(
                "<HHffffIIf",
                body[pos : pos + 32],
            )
            pos += 32
            year, month, day = self._parse_date(d1)
            hour, minute = self._parse_time(d2)
            try:
                date(year, month, day)
                if not 0 <= hour < 24 or not 0 <= minute < 60:
                    raise ValueError("invalid clock")
            except ValueError as exc:
                raise TdxDecodeError("history range record has invalid date or time") from exc
            results.append(
                ExInstrumentBar(
                    open=open_p,
                    high=high,
                    low=low,
                    close=close_p,
                    position=position,
                    trade=trade,
                    amount=settlement,
                    year=year,
                    month=month,
                    day=day,
                    hour=hour,
                    minute=minute,
                    _raw=body[record_start:pos],
                )
            )
        return results
