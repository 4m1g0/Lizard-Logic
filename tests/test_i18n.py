"""The page in Spanish and Japanese: every text of the code is in both dictionaries, and what arrives from Python is found by i18n.js."""
import ast
import html
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from weblogic import compare, demo, detect, triggers
from weblogic.capture import Capture, Writer

ROOT = Path(__file__).parent.parent / "weblogic"
STATIC = ROOT / "static"
SCRIPTS = [p for p in sorted(STATIC.glob("*.js")) if not p.name.startswith("i18n-")]
LITERAL = r"""(['"])((?:\\.|(?!\1).)*)\1"""


def unescape(s):
    return re.sub(r"\\(.)", lambda m: {"n": "\n"}.get(m[1], m[1]), s)


def dictionary(lang):
    out = {}
    for part in re.split(r"^export const ", (STATIC / f"i18n-{lang}.js").read_text(), flags=re.M)[1:]:
        pairs = [(unescape(m[2]), unescape(m[4])) for m in re.finditer(r"""^  (')((?:\\.|[^'\\])*)': (')((?:\\.|[^'\\])*)',$""", part, re.M)]
        assert len(pairs) == len({k for k, _ in pairs}), "a key is twice"
        assert len(pairs) == sum(x.startswith("  ") for x in part.splitlines()), "a line that is not read"
        out[part.split()[0]] = dict(pairs)
    return out


def used():
    """The texts of the page: t('...') in the scripts and data-i18n* in the HTML."""
    keys = {html.unescape(m) for m in re.findall(r'data-i18n(?:-\w+)?="([^"]*)"', (STATIC / "index.html").read_text())}
    for p in SCRIPTS:
        keys |= {unescape(m[2]) for m in re.finditer(r"(?<![\w.])t\(\s*" + LITERAL, p.read_text())}
    return keys


def holes(s):
    return sorted(re.findall(r"\{\w+\}", s))


def test_no_text_is_built_for_t():
    for p in SCRIPTS:
        if p.name != "i18n.js":
            assert not re.findall(r"""(?<![\w.])t\((?!['"]).*""", p.read_text()), p.name


@pytest.mark.parametrize("lang", ["es", "ja"])
def test_every_text_of_the_page_is_translated(lang):
    d = dictionary(lang)["page"]
    assert not used() - d.keys(), "without translation"
    assert not d.keys() - used(), "left over"
    for k, v in d.items():
        assert v and holes(k) == holes(v), k


def test_the_html_says_in_english_what_it_translates():
    page = (STATIC / "index.html").read_text()
    for attr, real in (("title", "title"), ("label", "aria-label"), ("option", "label"), ("value", "value")):
        for tag in re.findall(r"<[^>]*data-i18n-%s=[^>]*>" % attr, page):
            assert re.search(r'data-i18n-%s="([^"]*)"' % attr, tag)[1] == re.search(r'\s%s="([^"]*)"' % real, tag)[1], tag
    for key, text in re.findall(r'data-i18n="([^"]*)">([^<]*)<', page):
        assert key == text


def raised(name):
    """The messages written in a file: raise Problem("...") and the like, with 7 where a value goes."""
    for n in ast.walk(ast.parse((ROOT / name).read_text())):
        if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) in ("Problem", "FileError", "DeviceError", "ValueError") and n.args:
            a = n.args[0]
            if isinstance(a, ast.Constant):
                yield a.value
            elif isinstance(a, ast.JoinedStr):
                yield "".join(x.value if isinstance(x, ast.Constant) else "7" for x in a.values)


@pytest.mark.parametrize("name", ["server.py", "session.py", "triggers.py", "files.py", "fx2.py", "acquire.py"])
def test_every_error_of_python_has_a_translation(name):
    for lang in ("es", "ja"):
        keys = [re.compile(".+?".join(map(re.escape, re.split(r"\{\w+\}", k))), re.S) for k in dictionary(lang)["server"]]
        missing = [m for m in raised(name) if not any(k.fullmatch(m) for k in keys)]
        assert not missing, (lang, missing)


def test_the_two_languages_translate_the_same_server_texts():
    es, ja = dictionary("es")["server"], dictionary("ja")["server"]
    assert es.keys() == ja.keys()
    for d in (es, ja):
        for k, v in d.items():
            assert v and holes(k) == holes(v), k
    # and none is left over: its words are still written somewhere in Python
    source = " ".join(n.value for p in ROOT.glob("*.py") for n in ast.walk(ast.parse(p.read_text())) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    for k in es:
        assert all(w in source for part in re.split(r"\{\w+\}", k) for w in re.findall(r"[A-Za-z]{3,}", part)), k


def capture(folder, rate):
    """A capture of the demo signals."""
    folder.mkdir()
    Capture.create(folder)
    a = demo.pattern(rate)
    w = Writer(folder, 1, rate, len(a))
    w.write(a)
    w.close()
    c = Capture(folder)
    c.update()
    return c


def python_texts(tmp_path):
    """Messages as Python really writes them, not as the dictionary says them."""
    names = [f"D{i}" for i in range(8)]
    out = [triggers.describe(triggers.clean(s, 8), names) for s in (
        *({"type": "pulse", "ch": 1, "level": level, "op": op, "min": 1e-6, "max": 2e-6} for level in "10e" for op in triggers.OPS),
        *({"type": "uart", "ch": 0, "match": m, "data": '"OK"'} for m in ("any", "error", "data")),
        *({"type": "i2c", "scl": 1, "sda": 2, "match": m, "addr": a, "rw": rw, "data": "41"}
          for m in ("nack", "address", "data", "start", "stop") for a in (None, "48") for rw in ("any", "r")),
        *({"type": "spi", "clk": 4, "data_ch": 5, "cs": cs, "data": "9F"} for cs in (None, 3)))]
    out += [triggers.check_rate({"type": "uart", "baud": 115200}, 1000), triggers.check_rate({"type": "pulse", "op": "shorter", "max": 1e-9}, 1000)]
    cap = capture(tmp_path / "fast", 4_000_000)
    r = detect.detect(cap, list(demo.NAMES), list(range(8)))
    assert {f["name"] for f in r["found"]} >= {"UART", "I²C", "SPI"}
    for f in r["found"]:
        out += [f["why"], *([f["preview"]] if f["name"] == "I²C" else [])]
    slow = capture(tmp_path / "slow", 200_000)
    out += detect.detect(slow, list(demo.NAMES), list(range(8)))["notes"]
    d = compare.signals(cap, slow, list(range(8)), list(demo.NAMES), 0, 1000)
    out += [c["diff"]["what"] for c in d["channels"] if c["diff"] and c["diff"]["what"] not in ("high", "low", "first change")]
    return out


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to run i18n.js")
def test_what_python_writes_is_translated_in_the_browser(tmp_path):
    for p in STATIC.glob("i18n*.js"):
        shutil.copy(p, tmp_path / p.name)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    texts = python_texts(tmp_path)
    extra = ["Trigger: Choose the channel for the clock.", "Capture 3", "anything else stays"]
    (tmp_path / "run.js").write_text(
        "globalThis.localStorage = {wlLang: process.argv[2]};\nconst {tr, t} = await import('./i18n.js');\n"
        f"console.log(JSON.stringify([{json.dumps(texts + extra)}.map(tr), t('{{n}} items', {{n: 3}})]));\n")

    def run(lang):
        return json.loads(subprocess.run(["node", "run.js", lang], cwd=tmp_path, capture_output=True, text=True, check=True).stdout)
    assert run("en") == [texts + extra, "3 items"]
    for lang, trigger, items in (("es", "Disparo: Elige el canal: el reloj.", "3 elementos"), ("ja", "トリガー：クロックのチャンネルを選んでください。", "3件")):
        out, n = run(lang)
        assert n == items and out[-1] == "anything else stays"
        assert not [a for a, b in zip(texts, out) if a == b and a not in ("I²C: NACK", "I²C: 41", "SPI D5: 9F")]          # those are the same in every language
        assert out[-3] == trigger


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to run the scripts of the page")
def test_the_language_and_the_lengths_that_are_read_back(tmp_path):
    for p in [*STATIC.glob("i18n*.js"), STATIC / "util.js"]:
        shutil.copy(p, tmp_path / p.name)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text("""
const [chosen, browser] = process.argv.slice(2);
globalThis.localStorage = {wlLang: chosen};
Object.defineProperty(globalThis, 'navigator', {value: {language: browser}});
globalThis.addEventListener = () => {};
const {lang} = await import('./i18n.js'), {fmtLength, parseLength} = await import('./util.js');
console.log(JSON.stringify([lang(), fmtLength(0, 1e6), ['until stopped', 'hasta parar', '停止まで', fmtLength(0, 1e6)].map(s => parseLength(s, 1e6)), parseLength('1 ms', 1e6)]));
""")
    for chosen, browser, want, forever in (("", "es-ES", "es", "hasta parar"), ("", "ja", "ja", "停止まで"), ("", "fr-FR", "en", "until stopped"),
                                           ("en", "es-ES", "en", "until stopped"), ("ja", "en-US", "ja", "停止まで")):
        out = subprocess.run(["node", "run.js", chosen, browser], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
        assert json.loads(out) == [want, forever, [0, 0, 0, 0], 1000]
