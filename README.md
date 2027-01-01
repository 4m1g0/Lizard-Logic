# Lizard Logic (web)

A logic analyzer in the browser for the **8-channel Saleae Logic** (the original one, USB `0925:3881`) and the many compatible analyzers with a Cypress FX2 chip.
A Python server talks to the analyzer and the page shows the signals and what they say, with the 131 protocol decoders of [sigrok](https://sigrok.org).

![SPI flash commands decoded](docs/img/spi-flash.png)

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/weblogic                     # opens http://localhost:8090/ ; without an analyzer, choose "Demo signals"
# options: --port 8090  --host 0.0.0.0 (other computers; prints an address with a token)  --no-browser  --no-demo
```

On Linux, the first time, allow your user to use the analyzer (the page also shows this command when it is needed):

```bash
sudo cp weblogic/firmware/60-web-logic.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger
```

## What it does

- **Capture** at 20 kS/s to 24 MS/s, for a time, a number of samples or until stopped. Samples go to disk, so the length is not limited by the memory (24 MB per second at the highest rate).
- **Trigger** on levels and edges of any channels at once, with the part before it, and **Repeat** to catch one event after another.
- **Trigger on a protocol or a pulse**: bytes or errors in UART, addresses, bytes or a NACK in I²C, bytes in SPI ("stop when the sensor answers NACK", "when the flash gets `9F`"), or a pulse that is too short or too long.
- **Look**: zoom and move at the same speed whatever the length. No pulse disappears when zooming out, however narrow.
- **Measure**: the mouse over a pulse shows its width, period, frequency and duty cycle; Shift + drag (or long press and drag) measures between two edges, with a table of edges, frequency and duty cycle of each channel; markers with names.
- **Phone**: the page adapts to small screens; drag to move, pinch to zoom, tap a pulse to measure it, long press to measure or leave a marker.
- **Decode** while capturing, several protocols at once, stacked (SPI › SPI flash, I²C › LM75, UART › Modbus...). Decoders of your own go in `~/.local/share/libsigrokdecode/decoders`, as with sigrok.
- **What is this?** guesses the protocol, the channels and the baud rate, and adds the decoders ([how good it is](docs/detection.md)).
- **Compare** two captures: which signals changed, and which messages are only in one of them, with the other one drawn dotted on top.
- **Decoded** text in a table that can be searched, filtered and exported as CSV; the **bytes** that were sent can be seen and saved.
- **Files**: opens and saves sigrok `.sr`, VCD, CSV and raw samples, whole or between the cursors. A `.sr` saved here also keeps the names, colours, markers and decoders.
- **Assistants**: an MCP server lets Claude and others capture and check what a firmware really sends ([docs/mcp.md](docs/mcp.md)).
- Several captures in tabs. They are still there after closing the program (in `~/.cache/web-logic`).

Press **?** in the page for the keyboard and mouse. The page is in English, Spanish or Japanese: it follows the browser, and another language can be chosen there too.

## Compared with PulseView

Not included: analyzers other than the FX2 ones, analog channels and their math, groups of traces. `ir_irmp` needs a native library (`libirmp`) that is not included; the other infrared decoders
(NEC, RC-5, RC-6, SIRC) work.

The Saleae Logic 4, Logic 8, Logic Pro 8 and Pro 16 (USB `21a9:....`) are different inside, with a closed protocol, and do not work here. The page says so if one is plugged in.

## How it is made

| File | |
|---|---|
| `fx2.py` | the USB analyzer: loads the fx2lafw firmware and receives the samples |
| `demo.py` | pretend signals |
| `acquire.py`, `trigger.py` | the capture process, separate so that nothing delays the USB; trigger by software |
| `triggers.py` | triggers on pulses, UART, I²C and SPI |
| `capture.py` | samples in a file mapped by all the processes, and the pyramid (AND / OR of every 64, 64², 64³ samples) that makes drawing fast |
| `srd.py` | runs the sigrok decoders: jumps between the points where the signals change instead of looking at every sample |
| `decode.py` | a process for each stack of decoders, and the storage of its results |
| `detect.py`, `compare.py` | guess the protocols; find what changed between two captures |
| `mcp/` | the server for assistants |
| `files.py` | `.sr`, VCD, CSV, raw |
| `session.py`, `server.py`, `cli.py` | tabs, web server, command |
| `static/` | the page, without dependencies |

## Tests

```bash
.venv/bin/pip install -e .[test] && .venv/bin/python -m pytest
```

`tests/conformance.py` runs the decoders over the real captures of sigrok and compares every line with the results that sigrok expects (about 40 s; needs `sigrok-test` and
`sigrok-dumps` cloned in one folder). See [docs/conformance.md](docs/conformance.md). `tests/detection.py` measures the detection with the same captures.

**The USB part has been tested against an imitation of the analyzer, not with a real one yet.**

## License

GPL-3.0-or-later. The decoders and the firmware are from the sigrok project: see [NOTICE.md](NOTICE.md).
