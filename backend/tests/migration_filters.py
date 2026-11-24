"""固定在旧迁移版本做结构比对的测试共用：排除之后版本才加入的对象。"""


def later_alert_object(obj, name, kind):
    """0013 的持仓盈亏规则列、索引与外键，以及 0014 的发件箱按渠道唯一约束。"""
    table = getattr(getattr(obj, "table", None), "name", None)
    if kind == "column":
        return (table, name) in {("t_alert_rule", "account_id"), ("t_alert_log", "position")}
    if kind == "index":
        return name == "ix_t_alert_rule_account_id"
    if kind == "foreign_key_constraint":
        return table == "t_alert_rule" and [column.name for column in obj.columns] == ["account_id"]
    if kind == "unique_constraint" and table == "t_alert_outbox":
        # 0014 之前是 event_id 单列唯一，之后是 (event_id, channel)。
        return [column.name for column in obj.columns] in (["event_id"], ["event_id", "channel"])
    return False
