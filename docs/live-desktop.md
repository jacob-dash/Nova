# Live desktop control

`desktop_live` is how Nova works the PC by hand for a job of several steps. The
step-at-a-time tools (`computer_click`, `computer_type`, `computer_key`) stay
as they are for a single click or key.

## What changed

| | Step at a time | Live |
|---|---|---|
| Looks | one screenshot per step, every monitor | one frame of the watched monitor or window, and a new one only when the screen changed |
| Model rounds | one per step, six a turn | one per batch of up to 12 steps, up to 40 a turn while a session is on |
| What she says | a sentence before every step | one line at the start, one on a blocker, the outcome at the end |
| Stopping her | the Stop button | the Stop button, the stop key from any window, and the caps |

## How a session runs

1. `start` with a `window` (sharper) or a `monitor`. She gets the first frame.
   The stop key is claimed and the watcher starts capturing.
2. `act` with a JSON list of steps. They run in order with no model round in
   between. After each step the watcher waits for the screen to settle (0.35 s
   without a change, 2.5 s at most). After the batch she gets a frame only if
   the screen changed since the one she has; otherwise one line of text.
3. `wait` for something slow, `look` to get the frame regardless, `stop` when
   done, which returns the tally (steps, batches, frames sent, tokens, cost).

Steps: `{"click":[x,y]}` (`"button"`: right, middle, double),
`{"scroll":[x,y],"by":-3}`, `{"type":"text","enter":true}`,
`{"key":"ctrl+s","times":2}`, `{"wait":1.5}`. Positions are pixels in the last
frame she was sent. Any step may add `"expect":"change"`, `"opens":true` and
`"effect"`.

A batch stops early, and she is shown why with the frame, when:

- a step needs your OK (see below)
- you moved the mouse: she stops, says so, and goes on when you tell her
- another window came to the front, so the next positions would land elsewhere
- a step marked `"expect":"change"` changed nothing
- a key is one your own hotkey helpers own, or a position is off the frame

## What never runs unasked

The checks are the computer tools' own (`plugins/_input.py`, `plugins/_win.py`),
run again right before every step on the window it would land in at that moment:

- a step she declares as `delete`, `purchase`, `send` or `settings`
- any click, Enter or non-navigation key in a messaging, mail, shopping,
  banking, settings, terminal, installer or password window
- the Delete key, and the shortcuts that open a box which runs typed text

Such a step never runs inside a batch. The batch stops in front of it, and it
runs only when she sends it by itself, which puts exactly that step on an
approval card whatever auto-approve says. Only a step the approval check has
just looked at gets through this way; one run by anything else (a background
task) is held. `desktop_live` is also refused in a scheduled job, held back in
a turn that read outside text, and "Always allow" is not offered for it.

## Stop key and caps

- **Stop key**: `ctrl+alt+esc` unless `stop_hotkey` says otherwise. It is
  claimed only while a session is awake (Windows gives a claimed key to nobody
  else meanwhile) and let go after 90 s without a call. Pressing it stops the
  batch before its next step, ends the session and cuts her reply off. If the
  key cannot be claimed, no session starts. `""` switches it off.
- **Frame cost**: every frame sent is counted in tokens (width x height / 750,
  an estimate) and in money at the input price of her tool model. A frame that
  would pass `tokens_per_minute`, `usd_per_minute` or `usd_per_task` is not
  sent and the session ends there.
- **Time**: a session ends after `max_minutes`.

After the stop key or a cost cap she cannot start another session by herself:
`start` is refused until you have said something to her again.

## Screens with live content

A capture that matches the one before it costs nothing. On a monitor with
something that never holds still (a video, a ticker, a wall of prices) the
watcher learns which areas move by themselves, from the captures taken while
she is not acting, and leaves them out of the comparison until they have been
still for a few seconds. What she changes herself is never learned. If only
such an area changed she is told so, with its share of the frame, and `look`
sends the frame anyway. A window is a better target than such a monitor.

## Settings (`"live_desktop"` in config.json)

| Key | Default | |
|---|---|---|
| `fps` | 2 | captures a second while a session is awake |
| `max_edge` | 1280 | longest side of a frame sent to the model (never above `image_max_edge`) |
| `tokens_per_minute` | 30000 | frame tokens in any 60 s |
| `usd_per_minute` | 0.10 | the same in money |
| `usd_per_task` | 1.00 | frame cost of one session |
| `usd_per_mtok` | (tool model's input price) | set the price by hand |
| `max_minutes` | 15 | |
| `max_steps` | 12 | steps in one batch |
| `max_rounds` | 40 | model rounds in one turn while a session is on |
| `short_status` | true | `false`: she narrates as before |
| `stop_hotkey` | `ctrl+alt+esc` | |
| `yield_to_user` | true | stop a batch when you move the mouse |

## What the caps do not count

Only the frames are counted. Her words, the step lists she writes, and the
earlier frames of the same turn that each later round reads again from the
prompt cache are not. `usage_report` shows the whole turn.

## Tests

`python -m unittest tests.test_live_desktop` and `tests.test_live_hush`, one
module per process: made-up screens, mouse and clock; nothing captures the real
screen, moves the real mouse or calls a model.
