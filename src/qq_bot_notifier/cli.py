"""发送 QQ 通知、监听 OpenID 或解析入站事件。"""

import argparse
import asyncio
import json
import os
import secrets
import sys
from urllib.parse import urlsplit

from .client import API_BASE, HTTP_TIMEOUT, get_authorization, request_json, send_text
from .events import parse_recipient

# 单聊消息和群 @ 消息共用这一项订阅权限。
CHAT_INTENT = 1 << 25
TARGETS = {"c2c": "QQ_USER_OPENID", "group": "QQ_GROUP_OPENID"}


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


async def listen_for_recipient(aiohttp, kind, app_id, app_secret):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)) as session:
        auth = await get_authorization(session, app_id, app_secret)
        return await asyncio.wait_for(listen_once(session, auth, kind), timeout=180)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    listen = commands.add_parser("listen", help="监听一次目标会话并输出 OpenID 和 msg_id")
    listen.add_argument("kind", choices=TARGETS)
    commands.add_parser("parse-event", help="从标准输入解析一个事件 JSON")
    send = commands.add_parser("send", help="发送一条消息并输出消息 ID")
    send.add_argument("kind", nargs="?", choices=TARGETS, help="省略时优先使用已配置的群聊 OpenID")
    send.add_argument("content", help="消息正文")
    send.add_argument(
        "--format", dest="message_format", choices=("text", "markdown"), default="text",
        help="消息正文格式，默认 text",
    )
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
            configured = [kind for kind, name in TARGETS.items() if os.getenv(name, "").strip()]
            if not configured:
                send.error("请配置 QQ_USER_OPENID 或 QQ_GROUP_OPENID，或指定 c2c/group 和 --openid")
            args.kind = "group" if "group" in configured else "c2c"
        variable = TARGETS[args.kind]
        args.openid = (args.openid if args.openid is not None else os.getenv(variable, "")).strip()
        if not args.openid:
            parser.error(f"请设置 {variable} 或传入 --openid")

    try:
        import aiohttp
    except ImportError:
        parser.error("请安装依赖：python3 -m pip install 'aiohttp>=3.9,<4'")
    try:
        if args.command == "listen":
            result = asyncio.run(listen_for_recipient(aiohttp, args.kind, app_id, secret))
        else:
            message_id = asyncio.run(send_text(
                args.content,
                kind=args.kind,
                openid=args.openid,
                app_id=app_id,
                app_secret=secret,
                reply_to=args.reply_to,
                msg_seq=args.msg_seq,
                message_format=args.message_format,
            ))
            result = {"message_id": message_id}
    except asyncio.TimeoutError:
        message = (
            "监听超时，请检查事件订阅和目标会话后重试"
            if args.command == "listen" else
            "请求超时，如已提交消息请先检查 QQ 是否收到"
        )
        print(message, file=sys.stderr)
        return 1
    except ValueError as exc:
        if args.command == "send":
            send.error(str(exc))
        print(str(exc), file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except aiohttp.ClientError as exc:
        print(f"QQ 连接失败（{type(exc).__name__}）", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    print(json.dumps(result, ensure_ascii=False))
    return 0
