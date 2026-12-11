# The sandbox and run_code

`run_code` lets Nova write a Python or bash program and run it somewhere that is not
your PC. She uses it for exact arithmetic, data files, text processing, conversions and
charts, instead of working a number out in her head or reaching for PowerShell.

## Where a program runs

In a Kubernetes cluster, in a namespace that holds nothing else. One run is one pod: it
starts, runs the program, hands back what it printed and the files it left in `./out`,
and is deleted. Nothing is kept between runs.

Plain containers share the host's kernel, so one kernel bug is an escape. These pods run
on **gVisor** instead: the program's system calls go to gVisor's own kernel, a separate
user-space process, and never reach the node's Linux kernel directly. This is the same
isolation Google uses for untrusted code (GKE Sandbox, Cloud Run).

| Layer | What it stops |
|---|---|
| gVisor kernel (RuntimeClass `gvisor`, `gvisor-offline`) | kernel exploits, container escapes |
| "restricted" pod policy: not root, no capabilities, read-only root, seccomp, no host paths | the usual container break-outs |
| No network device at all (`gvisor-offline`), the default | reaching anything, anywhere |
| With `network: true`: public internet only, public DNS | reaching your PC, the other apps, the database, the cluster API, your home network |
| Memory limit with swap off, scratch space counted as memory, a deadline, 4 runs at once | using the node up |
| No service-account token in the pod; Nova's own token can only make and delete pods here | using the cluster |
| An admission policy that refuses any pod here without the above | a caller (or a bug in Nova) asking for less |

The rules live in the cluster, so they hold whatever Nova sends. Two details that were
found by testing, not assumed:

- The cluster applies a new pod's network rules a few tenths of a second after it
  starts. A run with the internet therefore starts the program only after its entry
  point has watched a private address refuse it several times. A run without the
  internet has no network device, so there is nothing to wait for.
- gVisor keeps a pod's memory where the kubelet limits RAM but not swap. The runtime is
  started through a small wrapper that turns swap off for the pod first.

## What Nova may do with it

| Call | Asks you? |
|---|---|
| No network (with or without files of yours) | No, when auto-approve is on. The program can tell nobody anything. |
| Network, no files | No, when auto-approve is on. Like reading a web page. |
| Network and files from your PC | Always, naming the files. |
| Network, in a turn that has read outside text (a page, an email) | Not run: outside text could have written the program. |

Files that hold keys or passwords are never handed to a program. Output from a run with
the internet counts as outside text for the rest of the turn.

Each run is kept in `data/sandbox/<time>/` (the program, its output, the files it
made); the newest 40 stay.

## Limits

60 s by default (`timeout`, at most 900). 768 MB for memory and written files together
(`memory_mb`, at most 2048). 700 KB of program and input files in, 1 MB of printed
output and 4 MB of files out. Python 3.13 with numpy, pandas, matplotlib, pillow, sympy,
requests, httpx, beautifulsoup4, lxml, pyyaml and openpyxl; bash, curl and jq. With the
network on, `pip install` works for that run. A run takes about 3.5 s before the program
starts.

## Setting it up

The cluster side is a kit of its own (namespace, policies, image, gVisor install); its
apply script writes one JSON file with the API address, a token, the CA and the image.
Name that file in `config.json`:

```json
"sandbox": {"config": "<path to sandbox.json>", "timeout": 60, "memory_mb": 768}
```

Without it `run_code` says no sandbox is set up and runs nothing. It never falls back
to running a program on the PC. `"enabled": false` turns it off.

Code: `app/sandbox.py` (the client, plain HTTPS to the Kubernetes API),
`plugins/sandbox.py` (the tool), `tests/test_sandbox.py` (against a stand-in API).
