"""E2E 用のサーバ。Edge を開かず、画面のサーバだけを動かす。

`conftest.py` の `e2e_server` がポート 0 で起動し、OS が選んだポートをファイルで受け取る (決まった
ポートだと、2 つ同時に流したときに相手のサーバへつながる)。手で動かすときは 5180 番で待ち受ける。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import config  # noqa: E402
from dictionary.store import DictionaryStore  # noqa: E402
from web.rpc_common import WebSession  # noqa: E402
from web.server import create_server  # noqa: E402
from web.undo_stack import UndoStack  # noqa: E402

# E2E だけの決まったトークン (本番は起動ごとに作る)。画面を開く URL に付ける。
TOKEN = "e2e-fixed-session-token"


def wait_for_port_file(path: Path, proc: subprocess.Popen) -> int:
    """サーバ `proc` が `path` にポートを書くのを待つ。先に終わっていたら、そのエラーを出す。"""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if path.exists():
            return int(path.read_text(encoding="utf-8"))
        if proc.poll() is not None:
            error = proc.stderr.read().decode("utf-8", "replace")
            raise RuntimeError(f"E2E 用のサーバが起動できなかった: {error}")
        time.sleep(0.1)
    raise RuntimeError("E2E 用のサーバが 20 秒以内に起動しなかった")


def main() -> None:
    server = create_server(
        str(config.resource_path("web")),
        WebSession(DictionaryStore(), UndoStack()),
        port=int(os.environ.get("PDFTOSVG_E2E_PORT", "5180")),
        token=TOKEN,
    )
    port = server.server_address[1]
    print(f"http://127.0.0.1:{port}/?token={TOKEN}", flush=True)
    port_file = os.environ.get("PDFTOSVG_E2E_PORT_FILE")
    if port_file:
        # 書きかけを読まれないよう、別の名前で書いてから置き換える
        Path(port_file + ".tmp").write_text(str(port), encoding="utf-8")
        os.replace(port_file + ".tmp", port_file)
    server.serve_forever()


if __name__ == "__main__":
    main()
