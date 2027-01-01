from __future__ import annotations

import os

from ...notify import send_telegram


class TelegramNotifier:
    def send(self, text):
        send_telegram(text, os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID"))
