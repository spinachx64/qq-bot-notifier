"""发送 QQ 机器人消息和解析入站事件。"""

from .client import send_text
from .events import parse_recipient

__all__ = ["send_text", "parse_recipient"]
