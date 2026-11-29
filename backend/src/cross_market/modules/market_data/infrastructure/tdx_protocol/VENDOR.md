# VENDOR：通达信扩展行情协议

| 项 | 内容 |
|---|---|
| 来源 | `learn_res/easy-tdx-main`（PyPI `easy-tdx` 1.20.8） |
| 许可 | MIT，见 `LICENSE.easy-tdx` |
| 纳入范围 | 在线行情协议：标准市场 TCP 7709、扩展市场 MAC-EX TCP 7727（`ex/`）、`mac/`、`codec/`、`models/`、`commands/base.py`、`config.py`、`_binary.py`、`_df.py` |
| 排除范围 | 上游离线数据模块（`offline/gbbq.py` 等，参考项目已因 pytdx XOR 密钥授权不明而移除）；CLI、Web UI、回测、缠论等非协议部分未纳入 |
| 对本项目的作用 | 港/美股分钟 K 线（MAC-EX `SymbolBarCmd`，周期 1/5/15/30/60m）与逐笔；仅作观察数据源，授权与实时性未核验 |
| 上游硬限制 | 单次最多 700 根；时间为服务器北京时间；价格为 float32（需量化）；港股分钟成交量单位需 ×100（按实测结论） |
| 修改说明 | 仅重写包级 `__init__.py` 移除 `client/unified` 的即时导入，协议代码未改 |
