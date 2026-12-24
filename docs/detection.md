# How good the detection is

"What is this?" (`detect.py`) looks at when the signals change and proposes decoders with their settings and a confidence. It is a guess: look at the example of the data that comes with each one.

`tests/detection.py` runs it on the real captures of `sigrok-dumps`, without telling it the names of the channels:

```bash
PYTHONPATH=. .venv/bin/python tests/detection.py <folder that contains sigrok-dumps>
```

Result on 2026-12-23. "Found" means that the protocol is among the proposals; the channels and settings are not checked by this measurement.

| Captures of | Found |
|---|---|
| UART | 204 of 232 |
| I²C | 135 of 145 |
| SPI | 124 of 158 |
| CAN | 8 of 16 (the others are CAN FD, or were captured too slowly) |
| 1-Wire | 12 of 12 |
| SWD | 22 of 28 |
| I²S | 1 of 1 |
| WS281x LEDs | 6 of 6 |

The rules were adjusted while looking at these same captures, so with others expect it to be somewhat worse.

NEC infrared, LIN, PWM and clocks are also looked for. NEC was not recognised in the two captures there were.

## When it is wrong

For a protocol that it does not know, it sometimes proposes another one with a confidence of 0.7 or more. In captures of:

| | Wrong proposal |
|---|---|
| USB | 5 of 28 |
| JTAG | 3 of 22 |
| LPC | 2 of 8 |
| SD card | 5 of 10 (as SPI) |
| Stepper motor | 3 of 5 (as UART) |
| Gray code | 2 of 4 (as SPI) |
| AM230x / DHT | 7 of 30 (as 1-Wire) |
| MDIO | 2 of 6 (as SPI) |
| RC-5, RC-6 | 4 of 7 (as UART) |
| PS/2, S/PDIF, DCF77, SIRC | 0 of 16 |

It works better with a capture that has several transfers and at least 4 samples per bit (10 is better).
