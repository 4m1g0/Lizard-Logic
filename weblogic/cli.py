"""`weblogic` command."""
from __future__ import annotations

import argparse
import logging
import os
import secrets
import socket
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

from . import __version__


def _lock(folder: Path):
    """Only one server uses the folder of captures; a second one works in a temporary folder."""
    folder.mkdir(parents=True, exist_ok=True)
    f = open(folder / "lock", "a+")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="weblogic", description="Logic analyzer in the browser, for the 8-channel Saleae Logic and compatible ones.")
    p.add_argument("command", nargs="?", choices=["serve", "mcp"], default="serve",
                   help="mcp: MCP server over stdin/stdout for AI assistants, which uses the Lizard Logic that is running (docs/mcp.md)")
    p.add_argument("--url", default=os.environ.get("WEBLOGIC_URL", "http://127.0.0.1:8090"), help="for mcp: where Lizard Logic is running")
    p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to use it from other computers (needs a token)")
    p.add_argument("--port", type=int, default=8090)
    p.add_argument("--token", default=os.environ.get("WEBLOGIC_TOKEN", ""), help="access token; generated if --host is not this computer")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser")
    p.add_argument("--no-demo", action="store_true", help="hide the demo signals")
    p.add_argument("--version", action="version", version=__version__)
    a = p.parse_args(argv)
    if a.command == "mcp":
        from .mcp.stdio import main as mcp_main
        sys.exit(mcp_main(a.url, a.token))
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    from aiohttp import web

    from .server import App, cache_folder
    if a.host not in ("127.0.0.1", "localhost", "::1") and not a.token:
        a.token = secrets.token_urlsafe(12)
    with socket.socket(socket.AF_INET6 if ":" in a.host else socket.AF_INET) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((a.host, a.port))
        except OSError as e:
            sys.exit(f"Port {a.port} cannot be used ({e.strerror}). Is Lizard Logic already running? Choose another one with --port.")
    base, temp = cache_folder(), None
    lock = _lock(base)
    if lock is None:
        temp = tempfile.TemporaryDirectory(prefix="web-logic-")
        base = Path(temp.name)
        print("Another Lizard Logic is running: the captures of this one will be lost when it closes.")
    here = "localhost" if a.host in ("127.0.0.1", "0.0.0.0", "::", "::1") else a.host
    tail = f"/?token={a.token}" if a.token else "/"
    print(f"Lizard Logic {__version__}: http://{here}:{a.port}{tail}", flush=True)
    if a.host in ("0.0.0.0", "::"):
        print(f"from other computers: http://{socket.gethostname()}:{a.port}{tail}", flush=True)
    if not a.no_browser:
        threading.Timer(1.0, webbrowser.open, (f"http://{here}:{a.port}{tail}",)).start()
    try:
        web.run_app(App(base, a.token, not a.no_demo).build(), host=a.host, port=a.port, print=None)
    finally:
        if temp:
            temp.cleanup()


if __name__ == "__main__":
    main()
