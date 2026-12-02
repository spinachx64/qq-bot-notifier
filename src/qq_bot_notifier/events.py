"""从 QQ 入站事件提取接收者。"""


def parse_recipient(event: object) -> dict[str, str]:
    """从 QQ WebSocket 或 Webhook 的原始事件提取发送目标和回复所需的 ID。"""
    if not isinstance(event, dict):
        raise ValueError("事件必须是 JSON 对象")
    event_type = event.get("t")
    if event_type not in ("C2C_MESSAGE_CREATE", "GROUP_AT_MESSAGE_CREATE"):
        raise ValueError("需要 C2C_MESSAGE_CREATE 或 GROUP_AT_MESSAGE_CREATE 事件")
    data = event.get("d")
    if not isinstance(data, dict):
        raise ValueError("事件缺少 d 对象")
    if event_type == "C2C_MESSAGE_CREATE":
        kind, field = "c2c", "d.author.user_openid"
        author = data.get("author")
        openid = author.get("user_openid") if isinstance(author, dict) else None
    else:
        kind, field = "group", "d.group_openid"
        openid = data.get("group_openid")
    if not isinstance(openid, str) or not openid.strip():
        raise ValueError(f"事件缺少 {field}")
    recipient = {"kind": kind, "openid": openid}
    msg_id = data.get("id")
    if isinstance(msg_id, str) and msg_id:
        recipient["msg_id"] = msg_id
    return recipient
