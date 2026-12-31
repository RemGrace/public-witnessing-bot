"""A second Telegram account that talks to the bot like a person would. For checks on the test bot.

    python tools/tester.py login +380XXXXXXXXX     # once; the code and 2FA password are typed in a window
    python tools/tester.py say  @bot "/start"      # send a message, print what the bot answered
    python tools/tester.py press @bot "Записатися"  # press a button (inline or menu) whose text contains this
    python tools/tester.py last @bot 3             # last 3 messages of the chat with their buttons
    python tools/tester.py press -1001234 "Можу"   # a chat can be a numeric id (group)

Needs `pip install telethon` (not a dependency of the bot). Session and API keys live outside the repo:
TESTER_DIR (default ~/.keys/public-witnessing-bot): tester.session, and tg_api.json {"api_id":..,"api_hash":".."}.
Whoever has tester.session reads that account: never commit or send it.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

DIR = Path(os.environ.get("TESTER_DIR", Path.home() / ".keys" / "public-witnessing-bot"))


def client():
    from telethon import TelegramClient
    api = json.loads((DIR / "tg_api.json").read_text(encoding="utf-8"))
    return TelegramClient(str(DIR / "tester.session"), api["api_id"], api["api_hash"])


def ask(prompt, secret=False):
    import tkinter as tk
    from tkinter import simpledialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    value = simpledialog.askstring("Telegram: тестовый аккаунт", prompt, show="*" if secret else None, parent=root)
    root.destroy()
    if not value:
        raise SystemExit("cancelled")
    return value.strip()


def show(m):
    who = "me " if m.out else "bot"
    print(f"[{m.id}] {who}: {(m.text or '<media>')}")
    for row in (m.buttons or []):
        print("      " + " | ".join(f"[{b.text}]" for b in row))


async def last(c, chat, n=2):
    msgs = [m async for m in c.iter_messages(chat, limit=n)]
    for m in reversed(msgs):
        show(m)
    return msgs


async def main(cmd, *args):
    c = client()
    if cmd == "login":
        await c.start(phone=args[0], code_callback=lambda: ask("Код из Telegram:"),
                      password=lambda: ask("Пароль двухэтапной проверки:", secret=True))
        me = await c.get_me()
        print("logged in as", me.first_name, me.id)
        return await c.disconnect()
    await c.connect()
    if not await c.is_user_authorized():
        raise SystemExit("not logged in: run `tester.py login +380...` first")
    chat = int(args[0]) if args[0].lstrip("-").isdigit() else args[0]
    if cmd == "say":
        await c.send_message(chat, args[1])
    elif cmd == "press":
        found = None
        async for m in c.iter_messages(chat, limit=10):
            for row in (m.buttons or []):
                for b in row:
                    if args[1].lower() in b.text.lower():
                        found = found or (m, b)
            if found:
                break
        if not found:
            raise SystemExit(f"no button containing {args[1]!r} in the last 10 messages")
        m, b = found
        r = await b.click()   # menu button: sends its text; inline: returns the callback answer
        if getattr(r, "message", None) and isinstance(r.message, str):
            print("alert:", r.message)
    elif cmd != "last":
        raise SystemExit(__doc__)
    await asyncio.sleep(float(os.environ.get("TESTER_WAIT", 3)))
    await last(c, chat, int(args[-1]) if cmd == "last" and len(args) > 1 else 3)
    await c.disconnect()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    asyncio.run(main(*sys.argv[1:]))
