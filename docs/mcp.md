# Using Lizard Logic from an assistant (MCP)

With the MCP server an assistant such as Claude Code can capture what a board really does on its pins, decode it and check it against the firmware it is writing.

## Setting it up

Lizard Logic must be running (`weblogic`). Then, once:

```bash
claude mcp add --scope user weblogic -- /path/to/Lizard-Logic/.venv/bin/weblogic mcp
```

The 🤖 button of the page shows this command with the right path for your installation, the last calls, and a switch to turn the access off. Assistants that speak MCP over HTTP can use `http://localhost:8090/mcp` directly.

If Lizard Logic runs elsewhere or on another port: `weblogic mcp --url http://host:port --token <token>`, or the variables `WEBLOGIC_URL` and `WEBLOGIC_TOKEN`. The token is only needed when Lizard Logic was started with `--host`.

## How it is used

1. `capture` arms the analyzer and answers when it is really recording, or waiting for the trigger.
2. The device is made to act: flash it, reset it, send it a command.
3. `capture_result` waits for the end and gives the activity of each channel and what the decoders found.

Tell the assistant which channel goes to which signal ("D0 is TX, D1 and D2 are SCL and SDA"). If you do not, it can use `detect`, which guesses.

| Tool | |
|---|---|
| `status` | analyzers, and tabs with their captures |
| `capture`, `capture_result`, `stop` | record, with any trigger and decoders |
| `detect` | guess the protocols of a capture ([how good it is](detection.md)) |
| `decode`, `decoders` | add a decoder to a capture; look for one |
| `decoded`, `bytes` | what was decoded, with search and time limits; the bytes that were sent |
| `edges`, `measure` | exact times of the edges and pulse widths of a channel; frequency and duty cycle of all |
| `compare` | what changed between two captures |

## What it can and cannot do

- It works in tabs of its own, which you see live in the page. It can read your tabs and add decoders to them, but it never captures in them, so your captures are not replaced.
- It does not interrupt a capture of yours: if the analyzer is busy, it is told so.
- It can only listen. The analyzer has no outputs.
- The tools give it no access to other files or programs.
- With the demo signals, the answer says that they are invented.
