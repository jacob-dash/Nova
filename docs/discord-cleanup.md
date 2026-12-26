# SPEC: tidying the Discord DM

Nova's own posts older than a week are deleted from the owner's DM with her bot account, slowly and one at a
time. Off by default, and on it only counts until told outright to delete. Deleting cannot be undone.

## Parts
- `discord/src/tidy.rs`: everything that decides (`verdict`), the queue on disk, the pace.
- `discord/src/bridge.rs` `keep_tidy`: the task that runs it. `discord.rs` `asked`: one request, bot only.
- The Node fallback (`bridge.mjs`) does not tidy: while it runs, nothing is deleted.

## Settings (`discord.env`, read again within a minute, no restart)
- `DISCORD_CLEANUP=1` switches it on (default off).
- `DISCORD_CLEANUP_DAYS` (default 7, 1 to 3650). A value that is not a number of days switches nothing on.
- `DISCORD_CLEANUP_DRY_RUN` (default 1): only counts. The log line "cleanup (dry run ...)" and `cleanup.json`
  (beside `bridge.log`) have the number, the kinds of post and what is kept, never the words of a message.
  Only `0` deletes. Changing it, or the days, throws the queue away and looks again at once.

## How it goes
Two minutes after a start, then once a day, the messages older than the limit are read through, 100 at a time.
What may go is queued in `cleanup.json` (ids only). Then one message every 2 seconds at most, oldest first: it is
read again, judged again by the same rules and deleted. A restart goes on with the queue; one deleted just before a
crash is found gone (404), which is no error. Discord's waiting times are kept in full and survive a restart.
Trouble at Discord is waited out, longer each time; three refusals in a row stop it for a day. It is a task of its
own and holds back while a message waits in the outbox, so alerts, polls and replies never wait for it.

## What Discord allows
- A bot can delete only its own messages in a DM. Deleting somebody else's takes the Manage Messages permission,
  which exists in servers only (error 50003 in a DM). What the owner wrote stays. Bulk delete is for servers only.
- Call notices and other system messages of type 1 to 5 cannot be deleted at all.

## Always kept
- what the owner or anybody else wrote; anything younger than the limit; the newest message
- pinned messages; messages of any type but a post or a reply
- open polls (their file is still in `data/discord/polls`), and Discord's own polls that are not over
- the question she waits for a yes or no to; "Needs you" posts whose request is still open (`t3_polls.json`)
- alerts still open: posts naming a service that is still down (`phone-alerts.json`), the post that told a problem
  of ops watch that is still there (`ops_watch.json`), app errors not resolved (`error_watch.json`)
- posts changed within the limit
- a file or picture with no copy of the same name and size in her `images` or `screenshots` folder. A Sherlock
  report is posted under another name than its file, so it always counts as not found and stays.

If one of those state files is there but cannot be read, nothing is deleted until it can. With
`discord_request_polls` false in `config.json` nobody notes which T3 Code requests are open: then a "Needs you" post
older than the limit can go although its request still waits (the request itself stays in T3 Code).

Screenshots are kept here up to the newest 300 (`screenshot_keep`): one deleted from the DM while its copy was there
is lost when that copy is pruned later.

## Who else looks up an old post
Nothing in Nova edits a post or keeps its id, except polls, and an open poll's post stays. Taking back a poll whose
post is gone is no error. A reply of the owner's whose original is gone reaches her without the quotation. Her
history and memory are her own and are not touched.

## Only with a bot account
The account she takes calls on is a user account. It is never used here, not even to count: without
`DISCORD_BOT_TOKEN` the log says so once and nothing is read or deleted. A bot cannot delete another account's posts
either, so what the call account wrote in its DM stays.

## Adding the bot account
1. https://discord.com/developers/applications > New Application. Bot > switch "Public Bot" off (first set
   Installation > Install Link to None). Leave all three "Privileged Gateway Intents" off: a DM's text needs none.
2. OAuth2 > URL Generator > scope `bot`, no permission ticked. Open the link and add it to a private server the
   owner is in. That shared server is only there so that the two may write to each other.
3. In that server's Privacy Settings, "Direct Messages" must be on.
4. Bot > Reset Token, and copy it straight into the private prompt or into `DISCORD_BOT_TOKEN=` in `discord.env`.
   Never into a chat, a command line or a repo.
5. Restart the bridge once (`scripts\stop-discord.ps1` in NewsMap); the token is read only at a start.

With both accounts signed in: alerts, polls, follow-ups, briefs and what Nova sends by herself go to the bot's DM, and
so do answers to what is written there. Calls, `!call`, `!hangup`, `!enroll`, `!forgetvoice` and the call account's own DM
stay with the call account; it still answers there. A reminder is posted by the account it was set through.

### To test before alerts move
While the bot is not signed in, posts go through the call account as before. But when the bot is signed in and Discord refuses
its posts (403, for example 50007 "Cannot send messages to this user"), nothing falls back: the outbox waits and
tries again. The heartbeat is held after 5 minutes, so the outside watcher speaks up. So first, with the token and
without touching the bridge, open the DM (`POST /users/@me/channels`) and post one message; the owner confirms that
the phone showed it. Then, after the restart, in this order: one outbox message, a reply to it (she must get the
quotation), one poll answered by a tap, one approval answered yes and one no, `!help`, a call by the call account,
a one minute reminder. Then the bridge stopped and started with a message waiting, and once with the fallback
`bridge.mjs`. Way back at any point: empty `DISCORD_BOT_TOKEN=` and restart the bridge.

## Tests
`cargo test tidy` in `discord/`: a stand-in for Discord on this PC, never the real one.
