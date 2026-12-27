#!/opt/homebrew/bin/python3.11
"""Film a page folder being clicked: video_check.py SITE-FOLDER CLICKS.json NAME

Passes (exit 0) only when this run saved the video videos/NAME.mp4 beside this file. NAME is a plain job name:
lowercase words joined by dashes. CLICKS.json is a list of {"name","target","visible"}: what to click and what
must then show. The page is served on this Mac only, on a free port this program binds itself.

One run per name at a time. macOS drops the lock when the run ends, however it ends, so a killed run blocks nobody.
"""
import fcntl
import functools
import json
import re
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True  # the video tool lives in another job's folder; leave nothing there
sys.path.insert(0, str(Path(__file__).resolve().parent))

VIDEOS = Path(__file__).resolve().parent / "videos"
NAME_RULE = re.compile(r"[a-z]+(-[a-z]+)*")


class QuietPages(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def film(site, clicks_path, out):
    if not (site / "index.html").is_file():
        raise ValueError(f"no index.html in {site}")
    from product_video import read_flow, record  # the tool and the click check own the flow rules; reuse them
    pages = functools.partial(QuietPages, directory=str(site.resolve()))
    with TemporaryDirectory(prefix="vc-") as scratch, ThreadingHTTPServer(("127.0.0.1", 0), pages) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            flow_path = Path(scratch) / "flow.json"
            flow_path.write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_address[1]}/",
                                             "clicks": json.loads(clicks_path.read_text())}))
            pictures = record(read_flow(flow_path), out)
        finally:
            server.shutdown()
    if not out.is_file() or out.stat().st_size == 0:
        raise ValueError(f"the video tool left no video at {out}")
    return pictures


def main(argv):
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    site, clicks_path, name = Path(argv[0]), Path(argv[1]), argv[2]
    if not NAME_RULE.fullmatch(name):
        print("video check failed: NAME must be a plain job name (lowercase words joined by dashes)", file=sys.stderr)
        return 2
    out = VIDEOS / f"{name}.mp4"
    VIDEOS.mkdir(exist_ok=True)
    lock = open(VIDEOS / f".{name}.lock", "w")  # the empty file stays; removing it would let two runs in
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        print(f"video check failed: another run is filming {name}", file=sys.stderr)
        return 1
    try:
        try:
            out.unlink(missing_ok=True)  # an old video must never stand in for this run
            pictures = film(site, clicks_path, out)
            # the report is part of the run: if it cannot be written, the run failed and its video goes too
            print(json.dumps({"video": str(out), "bytes": out.stat().st_size, "pictures": pictures}), flush=True)
            print("step product-video: PASS", flush=True)
        except BaseException:
            out.unlink(missing_ok=True)  # a failed run leaves no video
            raise
    except (OSError, ValueError, KeyError, TypeError, ImportError, subprocess.SubprocessError) as error:
        print(f"video check failed: {error}", file=sys.stderr)
        return 1
    finally:
        lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
