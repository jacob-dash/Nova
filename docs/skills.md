# Skills, scheduled jobs and standing approvals

Four things that let Nova get better at your jobs and do more of them unattended, without
loosening what she may do unasked.

| What | In short | Code |
| --- | --- | --- |
| **Skills** | Procedures she writes for herself and fixes as she uses them | `app/skills.py`, `plugins/skills.py` |
| **Scheduled jobs** | Whole turns she runs by herself on a schedule | `app/schedules.py`, `plugins/schedules.py` |
| **Approval rules** | Hard stops, deny rules, "Always allow", a PowerShell danger check, a timeout | `app/approvals.py`, `plugins/safeguards.py` |
| **Undo for file writes** | The file as it was before each `write_file` | `app/checkpoints.py`, `plugins/safeguards.py` |

## Skills

A skill is a short procedure for a kind of job: when it applies, the steps (which tools, in what
order), the pitfalls, and how to check it worked. Each prompt carries one line per skill (name and
when it applies). Before a job a skill covers, she reads the skill and follows it, instead of
working the job out again. When a message shares two or more meaningful words with a skill's name
and "when", that turn also gets a one-line hint naming it.

### Where skills come from

1. **She writes one herself** (`skills`, action `save`) when she worked something out the hard way,
   or when you say "remember how to do that".
2. **The review writes or fixes one after a job.** This is the part that needs no asking. When a
   turn ends, a cheap check decides whether it was worth a look:

   | The turn had | Reviewed because |
   | --- | --- |
   | four or more successful tool steps | it was a real job |
   | a failed step and then a way round it | she recovered: a pitfall worth keeping |
   | a skill that was read, and a step that still failed | the skill is wrong or incomplete |
   | "no, not like that" right after a job | you corrected how the last job was done |

   Bookkeeping calls (`remember`, `find_tools`, reading a skill) do not count as steps. Everything
   else ends there, with no model call. A turn that qualifies goes to the chat model (Haiku, on
   your plan through the CLI) with the tool calls, their outcomes, her answer, the list of skills
   and the closest existing skills in full. It answers **none** (the usual answer), **create** or
   **update**. An update replaces the whole text and keeps the old one.
3. **`learn_skill`** turns a page, a file or your description into a skill.
4. **You write one** in the Skills tab.
5. **A program on this PC hands one in** (a coding agent, a script): `POST /api/companion/skills`
   with `"proposed": true` and her local key. A new skill then waits for your OK, a change to a
   skill in use waits as its proposed new text, and a locked skill is refused. Without
   `"proposed"` the route is your own word and takes effect at once.

`"skills"` in `config.json` tunes the review:

```json
"skills": { "review": "auto", "daily_reviews": 24, "min_steps": 4 }
```

`review` is `auto`, `propose` (everything the review writes waits for your OK) or `off`.
`daily_reviews` caps the model calls per day.

### How they improve

- Every revision keeps the previous five texts. The Skills tab shows them and can put one back
  (so can `skills`, action `restore`).
- Each skill counts how often it was read and whether those turns went well. A turn that read a
  skill and still had a failed step always goes to the review, with that skill shown in full.
- Once a day the curator retires what does not earn its place in the prompt: a skill the review
  wrote that was never read in 45 days, any skill not read in 180 days, and a proposal nobody
  answered in 30. Retired skills stay in the tab and can be put back.
- **Lock** a skill in the tab and neither she nor the review can change or delete it.

### What keeps a web page from teaching her something

An active skill is read as her own instructions, so strangers' text must not become one unseen.

- A skill written from a turn that read outside text (a web page, mail, an agent's report: see
  `app/taint.py`), or by `learn_skill` from a page or file, is saved as **proposed**. She is not
  shown it and cannot read it until you press Approve in the Skills tab, or tell her to approve
  it, which shows an approval card. A proposed change to a skill in use changes nothing until then.
- The review is never shown what outside-text tools returned, only that they were called.
- In a turn that has read outside text she cannot write, approve or delete skills at all.
- A skill may not hold a key, token or password; one that looks like it does is refused.

Her page shows a note when the review learns or drafts something.

## Scheduled jobs

A reminder says a sentence when it comes due. A scheduled job is a whole turn: at its time she is
given the job's prompt, works on it with her tools and reports.

> Every weekday at 9, check the status page and my open pull requests and tell me what needs me.

She sets it up with the `schedule` tool (on demand, found through `find_tools`): add, list, show,
pause, resume, cancel, run.

| `when` | Meaning |
| --- | --- |
| `0 9 * * 1-5` | Five-field cron, local time. Names (`mon`, `jan`) and `*/15` work |
| `every 30m`, `every 2h`, `every 1d` | A fixed interval, at least ten minutes |
| `once 2026-12-24 18:00` | One run |

- **Where it runs.** As a turn in her own conversation, so you can ask about it afterwards. It
  waits until she is not talking or working.
- **Where the report goes** (`deliver`). `auto`: said aloud when you are at the PC with her page
  open, otherwise sent to your Discord DM. `discord`: always the DM. `quiet`: only kept. The
  Schedule tab shows each job's last ten runs.
- **When it fails** (the model did not answer, an error, no report at all) you get a DM whatever
  `deliver` says: once, then once a day while it goes on failing, and again after it has worked.
- **What it may use.** Nobody is there to press Allow, so a job may use the tools that never ask,
  plus the ones listed in its own `tools`, which you approve on a card when the job is made. Any
  other tool, and any call flagged as risky, is refused and she says so in the report. Tools that
  act on whatever is on screen (clicks, typing) cannot be given to a job.
- Outside text read during a run holds back acting tools for the rest of that run, as in any turn.
- Runs missed while she was off are skipped, except a `once` job, which runs late. When she starts,
  one DM names the daily and weekly jobs that were missed.

## Approval rules

Every tool has a level (`safe`, `ask`, `always`; see the guide) and may flag one risky call. On top:

- **Hard stops.** A few PowerShell commands are never run, whatever is clicked: formatting or
  repartitioning a disk, `bcdedit`, deleting a whole drive, `wsl --unregister`, deleting system
  registry hives.
- **Deny rules.** `tool: pattern` lines, refused outright even with auto-approve on. The pattern
  is matched, ignoring case, against the call's arguments as JSON; `*` is anything.

  ```json
  "approvals": { "deny": ["run_powershell: *wsl*--unregister*"], "timeout_seconds": 600 }
  ```

  She can add or remove one when you ask (`approval_rules`; that always shows a card). Those are
  kept in `data/approvals.json`.
- **PowerShell danger check.** `run_powershell` runs unasked while auto-approve is on. A command
  that deletes recursively, changes services, scheduled tasks, the registry, the firewall or
  Defender, rewrites git history, shuts down the PC or WSL, uninstalls a program, deletes in the
  cluster, or runs a script straight from the internet now always waits for you, with the reason
  on the card. That part is a list of patterns (`RISKY` in `app/approvals.py`).
- **A second look.** A command no pattern matched, and that is not plainly read-only (`Get-...`,
  `dir`, `git status`, `sk get pods` and the like, with no redirect, script block or call), is
  shown to the chat model with one question: could this delete, overwrite, break or send out
  something? "Yes" puts it on a card with the model's reason, like a pattern would. It takes
  about 2 seconds, once per distinct command. If the reviewer cannot be reached the command
  waits for you instead of running. `"approvals": {"judge": "off"}` goes back to patterns only.
- **Always allow.** An approval card has a third button. It remembers that exact call (same tool,
  same arguments) and runs it without a card from then on. It is not offered for clicks, typing
  and the browser, where the same call is a different act on another day. The Schedule tab lists
  what is always allowed and can take it back. She cannot add one herself.
- **Timeout.** A card nobody answers is taken as "no" after `timeout_seconds` (600; `0` waits for
  ever), so one unseen request cannot hold her up all night.

## Her model of you

Her memory holds facts (what she was told to remember) and a summary (what happened). The
model of you is the third thing: conclusions. How you want to be answered, what you care
about, how you work, what wears your patience, in under 180 words, in her instructions on
every turn (`app/usermodel.py`).

It is revised when old conversation is folded into the summary, by one more call of the chat
model on the same stretch. Only your words and her replies are read: tool results (web pages,
mail, agents) never reach it, and a line that reads as an order to her is dropped. New
evidence replaces a line it contradicts. Ask her "what's your model of me" to see it, tell
her a line is wrong to have it corrected, and "put it back" undoes the last change (tool
`user_model`). `"user_model": {"on": false}` stops it and takes it out of her instructions.

Two more things happen without her being asked (`app/recall.py`):

- **Older conversation is looked up for every message.** Before she answers, the conversation
  already folded into the summary is searched for the words of your message, and up to four
  matching lines (yours and hers, with dates, never tool results) are put in that turn's context.
  One indexed query of a few milliseconds, no model call. `"memory": {"recall": false}` stops it.
- **Lasting facts are saved when the summary is written.** One more call of the chat model reads
  only what you said in that stretch and saves up to three facts, as `remember` would: who you
  are, people and pets, standing preferences, projects, dated plans. Nothing that is already
  remembered, a one-off request, a secret, or a line that would loosen her rules. She stops
  adding at 60; edit or delete them like any memory. `"memory": {"harvest": false}` stops it.

The summary itself is 400 words unless `"summary_words"` says otherwise, and drops a topic once
it was finished.

## Undo for file writes

Each time `write_file` is about to replace a file, the old content (or the fact that there was no
file) is kept under `data/checkpoints/`. `undo_file` lists them and puts one back; that keeps the
current file first, so an undo can be undone. The newest 300 are kept and files over 5 MB are not
copied. It covers `write_file` only: PowerShell is not tracked, and coding agents work in git.
