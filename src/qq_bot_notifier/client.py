"""QQ 开放平台消息 API。"""

from typing import Literal, Optional
from urllib.parse import quote

TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
API_BASE = "https://api.sgroup.qq.com"
HTTP_TIMEOUT = 15
MESSAGE_COLLECTIONS = {"c2c": "users", "group": "groups"}


async def request_json(session, method, url, label, **kwargs):
    async with session.request(method, url, allow_redirects=False, **kwargs) as response:
        try:
            result = await response.json(content_type=None)
        except ValueError:
            result = None
        if not 200 <= response.status < 300:
            details = f"HTTP {response.status}"
            if isinstance(result, dict) and isinstance(result.get("code"), int):
                details += f"，QQ 错误码 {result['code']}"
            raise RuntimeError(f"{label}失败（{details}）")
        if not isinstance(result, dict):
            raise RuntimeError(f"{label}返回了无法识别的响应")
        return result


async def get_authorization(session, app_id, app_secret):
    result = await request_json(
        session, "POST", TOKEN_URL, "获取 Access Token",
        json={"appId": app_id, "clientSecret": app_secret},
    )
    token = result.get("access_token")
    if not isinstance(token, str) or not token:
        code = result.get("code", result.get("ret"))
        suffix = f"（QQ 错误码 {code}）" if isinstance(code, int) else ""
        raise RuntimeError(f"鉴权接口未返回 Access Token{suffix}，请检查 AppID 和 AppSecret")
    return {"Authorization": f"QQBot {token}"}


async def _post_message(session, auth, kind, openid, payload):
    collection = MESSAGE_COLLECTIONS[kind]
    url = f"{API_BASE}/v2/{collection}/{quote(openid, safe='')}/messages"
    result = await request_json(session, "POST", url, "发送消息", headers=auth, json=payload)
    message_id = result.get("id")
    if not isinstance(message_id, str) or not message_id:
        raise RuntimeError("接口未返回消息 ID，无法确认发送结果")
    return message_id


async def send_text(
    content: str,
    *,
    kind: Literal["c2c", "group"],
    openid: str,
    app_id: str,
    app_secret: str,
    reply_to: Optional[str] = None,
    msg_seq: int = 1,
    message_format: Literal["text", "markdown"] = "text",
) -> str:
    """发送纯文本或原生 Markdown，返回 QQ API 接受后的消息 ID。

    message_format 默认为 text。发送 markdown 需要机器人开通相应权限。
    reply_to 是当前会话的入站消息 ID。省略时，按主动推送提交。
    """
    if kind not in MESSAGE_COLLECTIONS:
        raise ValueError("kind 必须是 c2c 或 group")
    app_id, app_secret, openid = app_id.strip(), app_secret.strip(), openid.strip()
    if not app_id or not app_secret:
        raise ValueError("AppID 和 AppSecret 不能为空")
    if not openid:
        raise ValueError("OpenID 不能为空")
    if not content.strip():
        raise ValueError("消息内容不能为空")
    if reply_to is not None and not reply_to.strip():
        raise ValueError("--reply-to 需要有效的入站消息 ID")
    if not isinstance(msg_seq, int) or msg_seq < 1 or (msg_seq != 1 and not reply_to):
        raise ValueError("--msg-seq 必须为正整数，并与 --reply-to 一起使用")

    if message_format == "text":
        payload = {"msg_type": 0, "content": content}
    elif message_format == "markdown":
        payload = {"msg_type": 2, "markdown": {"content": content}}
    else:
        raise ValueError("message_format 必须是 text 或 markdown")
    if reply_to:
        payload.update(msg_id=reply_to, msg_seq=msg_seq)

    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)) as session:
        auth = await get_authorization(session, app_id, app_secret)
        return await _post_message(session, auth, kind, openid, payload)
