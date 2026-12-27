#!/opt/homebrew/bin/python3.11
"""Record a short product video of an app being used: product_video.py FLOW.json OUT.mp4

FLOW.json is the app click check's own flow file (url on this Mac, plus clicks). The browser takes one picture
when the page opens and one after each click's result appears; the Mac's own ffmpeg joins them, two seconds
each. The video is kept only when every click made its result appear; otherwise nothing is left behind and the
exit code is 1.

shortcut: pictures joined into a video, not a live screen recording, because Playwright's own recorder needs an
ffmpeg download nobody has approved; switch to `playwright-cli video-start` once `playwright install ffmpeg` is
allowed.
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

# The click check owns the flow format and the memory floor; reuse them, never copy them.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app_check import BROWSER_TIMEOUT, read_flow, require_ram  # noqa: E402

SECONDS_PER_PICTURE = 2
# Same clicks and same pass rule as the click check's CLICK_FLOW, plus a picture at each step.
PICTURE_FLOW = """
async page => {
    const flow = FLOW_DATA;
    await page.setViewportSize({width: 320, height: 590});  // the owner's phone
    const response = await page.goto(flow.url, {timeout: 10000});
    if (!response?.ok()) throw new Error("App did not return a successful response");
    let shot = 0;
    const picture = () => page.screenshot({path: `shot-${String(shot++).padStart(3, "0")}.png`});
    await picture();
    for (const {name, target, visible} of flow.clicks) {
        try {
            const outcome = page.locator(visible);
            if (await outcome.isVisible()) throw new Error("Result already visible");
            await page.locator(target).click({timeout: 5000});
            await outcome.waitFor({state: "visible", timeout: 5000});
            await picture();
        } catch (error) {
            throw new Error(name + ": " + error.message);
        }
    }
    return {pictures: shot};
}
"""


def record(flow, video):
    require_ram()
    # The browser's throwaway profile goes on the Mac's own disk: on the Seagate, opening Chrome took 31 to 61 s
    # (app-click-check-proof/open-timings.txt). The video itself is written where the caller asked.
    with TemporaryDirectory(prefix="pv-") as directory:
        env = {**os.environ, "PWTEST_DAEMON_SESSION_DIR": directory, "NO_UPDATE_NOTIFIER": "1",
               "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"}

        def cli(*args):
            done = subprocess.run(["playwright-cli", "-s=pv", *args], cwd=directory, env=env, capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL, timeout=BROWSER_TIMEOUT)
            output = done.stdout or done.stderr
            if done.returncode or "### Error" in output:
                raise ValueError(output.partition("### Ran Playwright code")[0].strip())
            return output

        try:
            cli("open", "--browser=chrome", "--idle-timeout=30000")
            cli("run-code", PICTURE_FLOW.replace("FLOW_DATA", json.dumps(flow)))
        finally:
            cli("close")
        pictures = sorted(Path(directory).glob("shot-*.png"))
        if len(pictures) != len(flow["clicks"]) + 1:
            raise ValueError(f"expected {len(flow['clicks']) + 1} pictures, the browser left {len(pictures)}")
        joined = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-framerate", f"1/{SECONDS_PER_PICTURE}", "-i", "shot-%03d.png",
             "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-r", "25", "-pix_fmt", "yuv420p", str(video)],
            cwd=directory, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        if joined.returncode or not video.exists() or video.stat().st_size == 0:
            raise ValueError(f"ffmpeg did not write {video}: {joined.stderr.strip()[-300:]}")
    return len(pictures)


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    flow_path, video = Path(argv[0]), Path(argv[1]).resolve()
    try:
        flow = read_flow(flow_path)
        pictures = record(flow, video)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        video.unlink(missing_ok=True)  # a video of a failed flow must not pass for a product video
        print(f"product video failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"video": str(video), "bytes": video.stat().st_size, "pictures": pictures,
                      "clicks": [click["name"] for click in flow["clicks"]]}))
    print("step product-video: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
