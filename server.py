"""Local studio. Python 3.10+, no pip packages."""
import base64
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import webbrowser

import agent

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("STUDIO_DATA", ROOT / "data"))
PORT = int(os.getenv("STUDIO_PORT", "8765"))
KEY = os.environ.get("DEEPSEEK_API_KEY", "")
ENCODER = shutil.which("ffmpeg")
RENDER_LOCK = threading.Lock()


@contextlib.contextmanager
def db():
    DATA.mkdir(exist_ok=True, parents=True)
    with contextlib.closing(sqlite3.connect(DATA / "studio.sqlite")) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS sample (id TEXT PRIMARY KEY, code TEXT UNIQUE COLLATE NOCASE, rev INTEGER, body TEXT)")
        yield conn


def save(sample, delete=False):
    sid, code = sample["id"], sample["code"].strip()
    if not re.fullmatch("[a-zA-Z0-9-]{1,64}", sid) or not code or not sample["name"].strip():
        raise ValueError("请填写编码和样品名")
    rev = int(sample.get("rev", 0))
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT rev FROM sample WHERE id=?", (sid,)).fetchone()
        if (old and rev != old[0]) or (not old and (delete or rev)):
            raise ValueError("其他页面已修改记录，请刷新后再试")
        if delete:
            conn.execute("DELETE FROM sample WHERE id=?", (sid,))
            return {}
        sample.update(code=code, rev=rev+1)
        try:
            conn.execute("INSERT INTO sample VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET code=excluded.code,rev=excluded.rev,body=excluded.body",
                         (sid, code, rev+1, json.dumps(sample, ensure_ascii=False)))
        except sqlite3.IntegrityError:
            raise ValueError("此编码已使用，同款请修改原记录的件数") from None
    return sample


def render(frames, kind):
    if not ENCODER:
        raise ValueError("未找到 FFmpeg，可使用浏览器录制 WebM")
    if len(frames) != 4 or kind not in ("gif", "mp4"):
        raise ValueError("需要四幅分镜")
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        path = Path(folder)
        for i, frame in enumerate(frames):
            jpg = base64.b64decode(frame, validate=True)
            if not jpg.startswith(b"\xff\xd8\xff"):
                raise ValueError("画面解码失败")
            (path / f"{i}.jpg").write_bytes(jpg)
        # The input is a set of complete, captioned portrait slides.
        gif = kind == "gif"
        fps, size = (10, "360x640") if gif else (25, "720x1280")
        lengths = (2, 3, 3, 2) if gif else (3, 6, 7, 4)
        a, b, c, d = (v*fps for v in lengths)
        duration = f"if(eq(in,0),{a},if(eq(in,1),{b},if(eq(in,2),{c},{d})))"
        vf = ("scale=1440:2560,zoompan=z='1+0.034*sin(PI*frame/duration)':"
              f"x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d='{duration}':s={size}:fps={fps},setsar=1")
        if gif:
            vf += ",split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer"
        target = path / ("out." + kind)
        cmd = [ENCODER, "-v", "error", "-threads", "2", "-i", str(path / "%d.jpg"), "-vf", vf]
        cmd += ["-loop", "0"] if gif else ["-c:v", "libx264", "-preset", "veryfast",
                                          "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
        subprocess.run([*cmd, str(target)], check=True, timeout=180)
        return target.read_bytes()


class Studio(BaseHTTPRequestHandler):
    def reply(self, data, mime="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        host = self.headers.get("Host")
        return (host in (f"127.0.0.1:{PORT}", f"localhost:{PORT}") and
                self.headers.get("Origin", "http://" + host) == "http://" + host)

    def do_GET(self):
        if not self.allowed():
            return self.send_error(403)
        assets = {"/": ("index.html", "text/html; charset=utf-8"),
                  "/studio.js": ("studio.js", "text/javascript; charset=utf-8"),
                  "/style.css": ("style.css", "text/css"), "/hero.svg": ("hero.svg", "image/svg+xml")}
        if self.path in assets:
            file, mime = assets[self.path]
            return self.reply((ROOT / file).read_bytes(), mime)
        if self.path == "/api":
            with db() as conn:
                rows = [json.loads(r[0]) for r in conn.execute("SELECT body FROM sample ORDER BY rowid DESC")]
            return self.reply(dict(rows=rows, key=bool(KEY), encoder=bool(ENCODER), model=agent.MODEL))
        self.send_error(404)

    def do_POST(self):
        global KEY
        if not self.allowed() or self.headers.get("Content-Type") != "application/json":
            return self.send_error(403)
        try:
            n = int(self.headers["Content-Length"])
            if not 0 < n <= 15000000:
                raise ValueError("请求过大，请减小图片")
            body = json.loads(self.rfile.read(n))
            if self.path == "/save" or self.path == "/delete":
                return self.reply(save(body, self.path == "/delete"))
            if self.path == "/key":
                KEY = body["key"].strip()
                return self.reply({"key": bool(KEY)})
            if self.path == "/render":
                with RENDER_LOCK:
                    content = render(body["frames"], body["kind"])
                return self.reply(content, "image/gif" if body["kind"] == "gif" else "video/mp4")
            key = KEY
            if not key:
                raise ValueError("请先在设置里填写 DeepSeek 密钥")
            if self.path == "/search":
                return self.reply(agent.search(body["term"], key))
            if self.path == "/draft":
                return self.reply(agent.draft(body["sample"], body["refs"], key))
            self.send_error(404)
        except ValueError as exc:
            self.reply({"error": str(exc)})
        except (subprocess.SubprocessError, OSError):
            self.reply({"error": "处理失败，请检查本地存储、FFmpeg 或网络连接"})
        except (TypeError, KeyError, AttributeError, sqlite3.Error):
            self.reply({"error": "数据格式或本地数据库异常，请检查后重试"})


if __name__ == "__main__":
    link = f"http://127.0.0.1:{PORT}/"
    try:
        http = ThreadingHTTPServer(("127.0.0.1", PORT), Studio)
    except OSError:
        print("Port busy. If already running, visit", link)
        sys.exit(1)
    print("Studio:", link, "  Ctrl+C to stop.", flush=True)
    if "--no-browser" not in sys.argv:
        webbrowser.open(link)
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        http.server_close()
