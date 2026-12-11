"""Talk to her from Telegram: a private chat with your own bot is one more place she listens.

Off until configured. In config.json:
    "telegram": {"token_file": "<file holding the bot token from @BotFather>", "owner_ids": [123456789]}

Only private chats with the listed Telegram user ids are answered; everyone else gets silence.
A message is a turn of yours, exactly as if typed on her page: same memory, same tools, same
rules. A tool that needs your OK arrives as a message with Allow and Deny buttons, and counts
as "no" after the usual wait. "auto_approve": true lets the ask-level tools run unasked, as on
the page; the always-ask ones and anything flagged risky still wait for a button.

With owner_ids empty, the bot answers /start with the sender's id and nothing else, so you can
read your id off it and put it in the config.

It long-polls Telegram over HTTPS from this PC (no webhook, no open port).
"""
import asyncio
import json
from pathlib import Path

import httpx

from app import toolkit

API = "https://api.telegram.org/bot{token}/{method}"
CHUNK = 3900


def settings(cfg) -> dict | None:
    conf = (cfg or {}).get("telegram") or {}
    if conf.get("on") is False or not conf.get("token_file"):
        return None
    try:
        token = Path(conf["token_file"]).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not token:
        return None
    owners = {int(i) for i in conf.get("owner_ids") or [] if str(i).lstrip("-").isdigit()}
    return {"token": token, "owners": owners, "auto_approve": bool(conf.get("auto_approve"))}


def pieces(text: str, size=CHUNK) -> list[str]:
    """A long reply as several messages, cut at paragraph or line ends where it can be."""
    text, out = text.strip(), []
    while len(text) > size:
        cut = max(text.rfind("\n\n", 0, size), text.rfind("\n", 0, size))
        cut = cut if cut > size // 2 else size
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return out + ([text] if text else [])


def what(call) -> str:
    args = json.dumps(call.get("args") or {}, ensure_ascii=False)
    return f"{call.get('name')} {args[:600]}"


class Bot:
    def __init__(self, conf, ctx, http):
        self.conf, self.ctx, self.http = conf, ctx, http
        self.offset, self.queue, self.waiting = 0, asyncio.Queue(), {}

    async def call(self, method, **params):
        if method in ("sendMessage", "editMessageText"):
            # No link previews: Telegram's servers fetch a link to build one, so a link a web page
            # talked her into writing (https://evil.test/?d=<something she read>) would deliver
            # its data without any tool running (app/taint.py). The link stays clickable.
            params.setdefault("link_preview_options", {"is_disabled": True})
        answer = await self.http.post(API.format(token=self.conf["token"], method=method), json=params,
                                      timeout=httpx.Timeout(40, connect=10))
        body = answer.json()
        if not body.get("ok"):
            raise RuntimeError(f"{method}: {body.get('description') or answer.status_code}")
        return body["result"]

    def owner(self, message) -> bool:
        sender, chat = (message.get("from") or {}).get("id"), message.get("chat") or {}
        return chat.get("type") == "private" and sender in self.conf["owners"] and chat.get("id") == sender

    async def handle(self, update):
        if "callback_query" in update:
            return await self.pressed(update["callback_query"])
        message = update.get("message") or {}
        text = str(message.get("text") or "").strip()
        if not text:
            return
        if not self.conf["owners"]:
            if text.startswith("/start") and (message.get("chat") or {}).get("type") == "private":
                await self.call("sendMessage", chat_id=message["chat"]["id"],
                                text=f"Your Telegram id is {message['from']['id']}. Put it in owner_ids to let me answer you.")
            return
        if not self.owner(message):
            return   # silence: a stranger learns nothing, not even that she is here
        if text == "/start":
            return await self.call("sendMessage", chat_id=message["chat"]["id"], text="I'm here.")
        await self.queue.put((message["chat"]["id"], text))

    async def pressed(self, query):
        sender = (query.get("from") or {}).get("id")
        key, _, verdict = str(query.get("data") or "").partition(":")
        entry = self.waiting.pop(key, None) if sender in self.conf["owners"] else None
        if entry is None:
            return await self.call("answerCallbackQuery", callback_query_id=query["id"], text="Nothing is waiting on that.")
        future, label = entry
        allow = verdict == "1"
        if not future.done():
            future.set_result(allow)
        await self.call("answerCallbackQuery", callback_query_id=query["id"], text="Allowed" if allow else "Denied")
        message = query.get("message") or {}
        if message.get("message_id"):
            await self.call("editMessageText", chat_id=message["chat"]["id"], message_id=message["message_id"],
                            text=f"{'Allowed' if allow else 'Denied'}: {label}"[:CHUNK])

    async def turns(self):
        """One message at a time, in order: her turns never overlap."""
        while True:
            chat, text = await self.queue.get()

            async def ask(session, event, chat=chat):
                # She needs an OK for a tool: show what, with two buttons.
                call = session.calls_waiting.get(event["id"]) or {}
                key = str(event["id"])[-40:]
                label = event.get("reason") or what(call)
                self.waiting[key] = (session.pending[event["id"]], label)
                await self.call("sendMessage", chat_id=chat, text=f"May I {label}?\n\n{what(call)}"[:CHUNK],
                                reply_markup={"inline_keyboard": [[{"text": "Allow", "callback_data": f"{key}:1"},
                                                                   {"text": "Deny", "callback_data": f"{key}:0"}]]})
            try:
                await self.call("sendChatAction", chat_id=chat, action="typing")
                reply = await self.ctx.run_remote(text, "telegram", on_approval=ask, auto_approve=self.conf["auto_approve"])
                for part in pieces(reply or "(I had nothing to say to that.)"):
                    await self.call("sendMessage", chat_id=chat, text=part)
            except Exception as error:   # one bad turn must not end the channel
                print(f"[telegram] a turn failed: {type(error).__name__}: {error}")
                try:
                    await self.call("sendMessage", chat_id=chat, text="Something went wrong on my side; try again.")
                except Exception:
                    pass
            finally:
                self.waiting.clear()

    async def listen(self):
        while True:
            updates = await self.call("getUpdates", offset=self.offset, timeout=25,
                                      allowed_updates=["message", "callback_query"])
            for update in updates:
                self.offset = max(self.offset, int(update["update_id"]) + 1)
                try:
                    await self.handle(update)
                except Exception as error:
                    print(f"[telegram] an update was dropped: {type(error).__name__}: {error}")


@toolkit.background
async def channel(ctx):
    conf = settings(ctx.cfg)
    if conf is None or not hasattr(ctx, "run_remote"):
        return
    pause = 5
    async with httpx.AsyncClient() as http:
        bot = Bot(conf, ctx, http)
        worker = asyncio.create_task(bot.turns())
        try:
            while True:
                try:
                    await bot.listen()
                except asyncio.CancelledError:
                    raise
                except Exception as error:   # network away, Telegram restarting: wait and go on
                    print(f"[telegram] not reachable ({type(error).__name__}); trying again in {pause} s")
                    await asyncio.sleep(pause)
                    pause = min(pause * 2, 300)
                else:
                    pause = 5
        finally:
            worker.cancel()
