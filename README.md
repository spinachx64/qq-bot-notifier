# QQ 机器人通知工具

## 1. 安装和配置

需要 Python 3.9+。 [PyPI 项目页](https://pypi.org/project/qq-bot-notifier/)

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install qq-bot-notifier
```

参考 [.env.example](.env.example) 创建 `.env`，填写同一个机器人的 `QQ_APP_ID` 和 `QQ_APP_SECRET`，并开通所需的单聊或群聊事件权限。OpenID 可以先留空。 [QQ 开放平台](https://q.qq.com/)

首次配置或修改 `.env` 后，执行以下命令导出变量：

```bash
set -a
source ./.env
set +a
```

## 2. 获取接收者 OpenID

```bash
qq-bot listen c2c    # 在目标单聊发校验码
qq-bot listen group  # 在目标群 @机器人并发校验码
```

按场景运行一条命令，等终端显示校验码后发送。把输出的 `openid` 填入 `.env` 中对应的变量，再重新导出变量。

| 场景 | 事件 | OpenID 字段 | `.env` 变量 |
| --- | --- | --- | --- |
| QQ 单聊 | `C2C_MESSAGE_CREATE` | `d.author.user_openid` | `QQ_USER_OPENID` |
| QQ 群聊 | `GROUP_AT_MESSAGE_CREATE` | `d.group_openid` | `QQ_GROUP_OPENID` |

已有事件 JSON 时，可以直接解析：

```bash
qq-bot parse-event < event.json
```

## 3. 发送消息

只填一个 OpenID 时自动发送到对应目标。两个都填时默认发群聊，指定 `c2c` 可发单聊。

```bash
qq-bot send '博客更新了'        # 自动选择
qq-bot send c2c '博客更新了'    # 单聊
qq-bot send group '博客更新了'  # 群聊
```

默认发送纯文本。用 `--format markdown` 为本条消息指定 Markdown 格式。使用者需自行在 QQ 开放平台为机器人开通原生 Markdown 权限。

```bash
qq-bot send group --format markdown '**博客更新了**'
```

指定场景后，可用 `--openid` 临时覆盖目标。主动推送受 QQ 平台权限与额度限制。回复同一会话时，使用 `--reply-to '<入站 msg_id>'`。

## 在 Python 项目中引用

```python
import asyncio
import os

from qq_bot_notifier import send_text

app_id = os.environ["QQ_APP_ID"]
app_secret = os.environ["QQ_APP_SECRET"]

# 单聊
message_id = asyncio.run(send_text(
    "博客更新了",
    kind="c2c",
    openid=os.environ["QQ_USER_OPENID"],
    app_id=app_id,
    app_secret=app_secret,
))

# 群聊：取消下面这段的注释，并注释掉上面的单聊调用。
# message_id = asyncio.run(send_text(
#     "博客更新了",
#     kind="group",
#     openid=os.environ["QQ_GROUP_OPENID"],
#     app_id=app_id,
#     app_secret=app_secret,
# ))
```

调用 `send_text()` 时可传入 `message_format="markdown"` 发送原生 Markdown。

在已有的异步函数中直接使用 `await send_text(...)`。如需从事件中取得目标，调用 `parse_recipient(event)`，返回 `kind`、`openid` 和事件携带的 `msg_id`。

## API

| 用途 | 请求 |
| --- | --- |
| 换取令牌 | `POST https://bots.qq.com/app/getAppAccessToken`，JSON 字段为 `appId`、`clientSecret` |
| 发送单聊 | `POST https://api.sgroup.qq.com/v2/users/{openid}/messages` |
| 发送群聊 | `POST https://api.sgroup.qq.com/v2/groups/{group_openid}/messages` |

发送请求使用 `Authorization: QQBot <access_token>`。 [QQ 机器人发送消息接口](https://github.com/tencent-connect/bot-docs/blob/main/docs/develop/api-v2/server-inter/message/send-receive/send.md)
