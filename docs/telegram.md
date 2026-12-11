# Telegram

A private chat with your own Telegram bot is one more place Nova listens. A message there is
a turn of yours, exactly as if typed on her page: same memory, same tools, same rules. What
she does shows on the open pages too, marked "telegram".

## Setting it up

1. In Telegram, talk to **@BotFather**: `/newbot`, pick a name. It gives you a token.
2. Save the token in a file only you can read, for example `telegram.token` next to her
   other keys.
3. In `config.json`:

   ```json
   "telegram": {"token_file": "<path to that file>", "owner_ids": []}
   ```

4. Restart her and send your bot `/start`. With `owner_ids` empty it answers with your
   numeric Telegram id and nothing else. Put that number in `owner_ids` and restart once more.

## What it will and will not do

- Only private chats with the ids in `owner_ids` are answered. Anyone else gets silence, in
  a group too, even from you.
- A tool that needs your OK arrives as a message naming the call, with **Allow** and **Deny**
  buttons. Only your press counts. Unanswered, it is "no" after the usual wait.
- `"auto_approve": true` lets the ask-level tools run unasked, as on the page. The
  always-ask tools, and anything flagged risky, still wait for a button. It is off unless
  you set it.
- The wake word never applies here, and "Always allow" is only offered on the page.
- It long-polls Telegram over HTTPS from the PC: no webhook, no open port. With the network
  away it retries, from 5 seconds up to 5 minutes apart.

Code: `plugins/telegram.py`, `run_remote` in `app/server.py`, `tests/test_channels.py`.
