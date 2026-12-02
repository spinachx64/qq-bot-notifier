#!/usr/bin/env python3
"""QQ 官方机器人单聊／群聊工具。

1. 安装依赖（Python 3.9+）
   python3 -m pip install 'aiohttp>=3.9,<4'

2. 从 QQ 开放平台 https://q.qq.com/ 复制同一机器人的 AppID 和 AppSecret，
   注入环境变量 QQ_APP_ID 和 QQ_APP_SECRET。以 Bash 为例：
   export QQ_APP_ID='你的 AppID'
   read -rsp 'AppSecret: ' QQ_APP_SECRET
   echo
   export QQ_APP_SECRET

3. 获取 OpenID。等终端打印校验码后，用目标 QQ 私聊机器人并发出校验码，
   或在目标群 @机器人并发出校验码。机器人须已开通相应的场景和事件权限。
   监听最多等待 180 秒。
   python3 qq_bot.py listen c2c
   python3 qq_bot.py listen group

   已有回调服务时，也可以直接解析保存的事件 JSON，无需凭据或网络：
   python3 qq_bot.py parse-event < event.json

4. 将输出的 openid（同一个 AppID 下的标识）用于发送。
   只配置一个 OpenID 时，send 自动使用该目标；两个都配置时默认发群聊。
   python3 qq_bot.py send '博客更新了'

   也可以显式指定 c2c 或 group。
   python3 qq_bot.py send c2c '博客更新了'
   python3 qq_bot.py send group '博客更新了'
   python3 qq_bot.py send group '收到，感谢' --reply-to '刚收到的 msg_id'

   指定 c2c 或 group 后，可用 --openid 覆盖本次目标。省略 --reply-to 时为主动
   发送，能否投递取决于机器人、目标会话和平台的权限与额度。被动回复应使用
   同一会话内仍有效的入站 msg_id。有 URL 的正文还受平台消息 URL 配置约束。

单聊事件 C2C_MESSAGE_CREATE 的 d.author.user_openid 是用户 OpenID。
群事件 GROUP_AT_MESSAGE_CREATE 的 d.group_openid 是群 OpenID。
d.id 是本条入站消息的 ID。普通 QQ 号、群号和群成员 member_openid
不能填作这里的目标 OpenID。

接口参考：https://github.com/tencent-connect/qqbot-nodejs/blob/main/USAGE.md
"""

import argparse
import asyncio
import json
import os
import secrets
import sys
from urllib.parse import quote, urlsplit

TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
API_BASE = "https://api.sgroup.qq.com"
# 单聊消息和群 @ 消息共用这一项订阅权限。
CHAT_INTENT = 1 << 25
TARGETS = {
    "c2c": ("users", "QQ_USER_OPENID"),
    "group": ("groups", "QQ_GROUP_OPENID"),
}


def parse_recipient(event):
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


async def get_access_token(session, app_id, secret):
    result = await request_json(
        session, "POST", TOKEN_URL, "获取 Access Token",
        json={"appId": app_id, "clientSecret": secret},
    )
    token = result.get("access_token")
    if not isinstance(token, str) or not token:
        code = result.get("code", result.get("ret"))
        suffix = f"（QQ 错误码 {code}）" if isinstance(code, int) else ""
        raise RuntimeError(f"鉴权接口未返回 Access Token{suffix}，请检查 AppID 和 AppSecret")
    return token


async def send_text(session, auth, kind, openid, content, reply_to=None, msg_seq=1):
    """发送一条文本，返回 QQ API 接受后的消息 ID。"""
    collection, _ = TARGETS[kind]
    url = f"{API_BASE}/v2/{collection}/{quote(openid, safe='')}/messages"
    payload = {"msg_type": 0, "content": content}
    if reply_to:
        payload.update(msg_id=reply_to, msg_seq=msg_seq)
    result = await request_json(session, "POST", url, "发送消息", headers=auth, json=payload)
    message_id = result.get("id")
    if not isinstance(message_id, str) or not message_id:
        raise RuntimeError("接口未返回消息 ID，无法确认发送结果")
    return message_id


async def listen_once(session, auth, kind):
    gateway = await request_json(
        session, "GET", f"{API_BASE}/gateway", "获取 WebSocket 网关", headers=auth,
    )
    url = gateway.get("url")
    if not isinstance(url, str) or urlsplit(url).scheme != "wss":
        raise RuntimeError("QQ 未返回有效的 WebSocket 网关地址")
    marker = f"qq-id-{secrets.token_hex(4)}"
    expected = "C2C_MESSAGE_CREATE" if kind == "c2c" else "GROUP_AT_MESSAGE_CREATE"

    async with session.ws_connect(url) as ws:
        try:
            hello = await ws.receive_json(timeout=15)
        except TypeError as exc:
            raise RuntimeError(f"QQ 网关在 Hello 前断开（关闭码 {ws.close_code}）") from exc
        if not isinstance(hello, dict) or hello.get("op") != 10:
            raise RuntimeError("QQ 网关未返回 Hello")
        hello_data = hello.get("d")
        interval_ms = hello_data.get("heartbeat_interval") if isinstance(hello_data, dict) else None
        if not isinstance(interval_ms, (int, float)) or not 0 < interval_ms:
            raise RuntimeError("QQ 网关未返回有效的 Hello 心跳配置")
        await ws.send_json({
            "op": 2,
            "d": {
                "token": auth["Authorization"],
                "intents": CHAT_INTENT,
                "shard": [0, 1],
                "properties": {"$os": sys.platform, "$browser": "qq_bot.py", "$device": "qq_bot.py"},
            },
        })
        loop = asyncio.get_running_loop()
        heartbeat_interval = interval_ms / 1000 * 0.8
        next_heartbeat = loop.time() + heartbeat_interval
        sequence = None
        while True:
            delay = next_heartbeat - loop.time()
            if delay <= 0:
                await ws.send_json({"op": 1, "d": sequence})
                next_heartbeat = loop.time() + heartbeat_interval
                continue
            try:
                frame = await ws.receive(timeout=delay)
            except asyncio.TimeoutError:
                continue
            if frame.type.name != "TEXT":
                raise RuntimeError(f"QQ 网关连接中断（关闭码 {ws.close_code}）")
            event = json.loads(frame.data)
            if not isinstance(event, dict):
                raise RuntimeError("QQ 网关返回了无法识别的事件")
            op = event.get("op")
            if op in (7, 9):
                raise RuntimeError(f"QQ 网关要求重连或拒绝会话（op={op}），请检查事件权限后重试")
            if op == 1:
                await ws.send_json({"op": 1, "d": sequence})
                next_heartbeat = loop.time() + heartbeat_interval
            if op != 0:
                continue
            sequence = event.get("s", sequence)
            event_type = event.get("t")
            if event_type == "READY":
                where = "请在目标 QQ 私聊中发送" if kind == "c2c" else "请在目标群 @机器人并发送"
                print(f"{where} {marker}", file=sys.stderr, flush=True)
            if event_type == expected:
                data = event.get("d")
                content = data.get("content") if isinstance(data, dict) else None
                if isinstance(content, str) and content.rstrip().endswith(marker):
                    return parse_recipient(event)


async def run_online(aiohttp, args, app_id, secret):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        token = await get_access_token(session, app_id, secret)
        auth = {"Authorization": f"QQBot {token}"}
        if args.command == "listen":
            return await asyncio.wait_for(listen_once(session, auth, args.kind), timeout=180)
        message_id = await send_text(
            session, auth, args.kind, args.openid, args.content, args.reply_to, args.msg_seq,
        )
        return {"message_id": message_id}


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    listen = commands.add_parser("listen", help="监听一次目标会话并输出 OpenID 和 msg_id")
    listen.add_argument("kind", choices=TARGETS)
    commands.add_parser("parse-event", help="从标准输入解析一个事件 JSON")
    send = commands.add_parser("send", help="发送一条文本消息并输出消息 ID")
    send.add_argument("kind", nargs="?", choices=TARGETS, help="省略时优先使用已配置的群聊 OpenID")
    send.add_argument("content", help="文本正文")
    send.add_argument("--openid", help="覆盖 QQ_USER_OPENID 或 QQ_GROUP_OPENID")
    send.add_argument("--reply-to", metavar="MSG_ID", help="关联同一会话中刚收到的消息")
    send.add_argument("--msg-seq", type=int, default=1, help="同一入站消息的回复序号，默认 1")
    if sys.argv[1:2] == ["send"]:
        args = send.parse_intermixed_args(sys.argv[2:], namespace=argparse.Namespace(command="send"))
    else:
        args = parser.parse_args()

    if args.command == "parse-event":
        try:
            print(json.dumps(parse_recipient(json.load(sys.stdin)), ensure_ascii=False))
        except ValueError as exc:
            parser.error(str(exc))
        return 0

    app_id = os.getenv("QQ_APP_ID", "").strip()
    secret = os.getenv("QQ_APP_SECRET", "").strip()
    if not app_id or not secret:
        parser.error("请设置 QQ_APP_ID 和 QQ_APP_SECRET")
    if args.command == "send":
        if args.kind is None:
            if args.openid is not None:
                send.error("使用 --openid 时请明确指定 c2c 或 group")
            configured = [kind for kind, (_, name) in TARGETS.items() if os.getenv(name, "").strip()]
            if not configured:
                send.error("请配置 QQ_USER_OPENID 或 QQ_GROUP_OPENID，或指定 c2c/group 和 --openid")
            args.kind = "group" if "group" in configured else "c2c"
        _, variable = TARGETS[args.kind]
        args.openid = (args.openid if args.openid is not None else os.getenv(variable, "")).strip()
        if not args.openid:
            parser.error(f"请设置 {variable} 或传入 --openid")
        if not args.content.strip():
            parser.error("消息内容不能为空")
        if args.reply_to is not None and not args.reply_to.strip():
            parser.error("--reply-to 需要有效的入站消息 ID")
        if args.msg_seq < 1 or (args.msg_seq != 1 and not args.reply_to):
            parser.error("--msg-seq 必须为正整数，并与 --reply-to 一起使用")

    try:
        import aiohttp
    except ImportError:
        parser.error("请安装依赖：python3 -m pip install 'aiohttp>=3.9,<4'")
    try:
        result = asyncio.run(run_online(aiohttp, args, app_id, secret))
    except asyncio.TimeoutError:
        message = (
            "监听超时，请检查事件订阅和目标会话后重试"
            if args.command == "listen" else
            "请求超时，如已提交消息请先检查 QQ 是否收到"
        )
        print(message, file=sys.stderr)
        return 1
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except aiohttp.ClientError as exc:
        print(f"QQ 连接失败（{type(exc).__name__}）", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
