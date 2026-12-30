# Decoders compared with sigrok

`tests/conformance.py` runs the tests of `sigrok-test` (118 decoders, real captures of `sigrok-dumps`) on the engine of Lizard Logic and compares the output with the expected files.

```bash
mkdir sigrok && cd sigrok
git clone https://github.com/sigrokproject/sigrok-test && git clone https://github.com/sigrokproject/sigrok-dumps
cd .. && .venv/bin/python tests/conformance.py sigrok
```

Result on 2026-12-23 with Python 3.15: **1897 outputs equal, 48 different**.

| Decoder | Different | Why |
|---|---|---|
| `ir_irmp` | 32 | Needs the native library `libirmp`, not included |
| `avr_isp` | 8 | The expected files are older than the decoder: it now writes other names for the chip |
| `graycode`, `timing` | 6 | From Python 3.12 `sum()` rounds better and the last digits change. With Python 3.11 they are all equal |
| `spdif` | 2 | The test runs the decoder without its channel. Not investigated further; the page does not start a decoder without its required channels |
