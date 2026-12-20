"""固定在旧迁移版本做结构比对的测试共用：排除之后版本才加入的对象。"""


def later_alert_object(obj, name, kind):
    """0013 持仓规则、0014 发件箱按渠道唯一、0015 证券资产类别列之后才加入的对象。

    include_object 回调返回 True 表示「排除该差异」。
    """
    table = getattr(getattr(obj, "table", None), "name", None)
    # 0018 尾盘工作流、0019 策略观察台账、0020 组合观察台账、0021 合约候选池、
    # 0025 标的池监控：在旧版本结构比对中整体忽略。
    later_tables = {
        "t_tail_session",
        "t_strategy_observation",
        "t_portfolio_backtest_observation",
        "t_exchange_trend_candidate",
        "t_notification_channel",
        "t_symbol_pool",
        "t_symbol_pool_member",
        "t_symbol_pool_rule",
        "t_symbol_pool_state",
        "t_symbol_pool_event",
    }
    if kind == "table" and name in later_tables:
        return True
    if table in later_tables:
        return True
    if kind == "column":
        if (table, name) in {
            ("t_alert_rule", "account_id"),
            ("t_alert_rule", "quiet_start"),
            ("t_alert_rule", "quiet_end"),
            ("t_alert_rule", "rule_config"),
            ("t_alert_rule", "max_triggers_per_day"),
            ("t_alert_rule", "once"),
            ("t_alert_rule", "channel_ids"),
            ("t_alert_schedule", "channel_ids"),
            ("t_alert_outbox", "channel_id"),
            ("t_alert_outbox", "channel_name"),
            ("t_alert_outbox", "target_key"),
            ("t_alert_log", "position"),
            ("t_alert_log", "trigger_bucket"),
            ("t_security", "asset_class"),
            ("t_security", "venue_symbol"),
            ("t_security", "underlying_symbol"),
            ("t_security", "settle_asset"),
        }:
            return True
        return False
    if kind == "index":
        return name in {
            "ix_t_alert_rule_account_id",
            "uq_alert_log_rule_bucket",
            "ix_alert_outbox_channel_id",
            # 0024 将 ix_alert_outbox_due 替换为渠道前缀索引。
            "ix_alert_outbox_due",
            "ix_alert_outbox_channel_due",
        }
    if kind == "foreign_key_constraint":
        return table == "t_alert_rule" and [column.name for column in obj.columns] == ["account_id"]
    if kind == "unique_constraint" and table == "t_alert_outbox":
        # 0014 前单列唯一，0014 为 (event_id, channel)，0023 为 (event_id, target_key)。
        return [column.name for column in obj.columns] in (
            ["event_id"],
            ["event_id", "channel"],
            ["event_id", "target_key"],
        )
    return False
