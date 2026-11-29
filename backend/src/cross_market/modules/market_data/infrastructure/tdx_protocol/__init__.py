"""通达信扩展行情协议（vendored，仅在线协议部分）。

来源：easy-tdx 1.20.x（MIT，见 LICENSE.easy-tdx）。
本目录只保留在线行情协议（TCP 7709 / MAC-EX 7727）实现，未包含离线数据模块；
上游按 MIT 许可分发，本项目未修改协议逻辑，仅移除了包级便捷导出以避免启动即加载 pandas。

入口：``cross_market.modules.market_data.infrastructure.tdx_protocol.ex.mac_client``
"""

__all__: list[str] = []
