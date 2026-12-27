"""Run the browser portion of a registered build or live-copy check."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory, gettempdir
from typing import TypedDict
from urllib.parse import urlsplit

TEMP_ROOT = Path(gettempdir())
MIN_AVAILABLE_RAM = 4 * 1024**3
BROWSER_TIMEOUT = 60

CLICK_FLOW = """
async page => {
    const flow = FLOW_DATA;
    const response = await page.goto(flow.url, {timeout: 10000});
    if (!response?.ok()) throw new Error("App did not return a successful response");
    const clicks = [];
    for (const {name, target, visible} of flow.clicks) {
        try {
            const outcome = page.locator(visible);
            if (await outcome.isVisible()) throw new Error("Result already visible");
            const start = Date.now();
            await page.locator(target).click({timeout: 5000});
            await outcome.waitFor({state: "visible", timeout: 5000});
            clicks.push({name, ms: Date.now() - start});
        } catch (error) {
            throw new Error(name + ": " + error.message);
        }
    }
    return {clicks};
}
"""


class Click(TypedDict):
    name: str
    target: str
    visible: str


class Flow(TypedDict):
    url: str
    clicks: list[Click]


class Timing(TypedDict):
    name: str
    ms: int


def read_flow(path: Path) -> Flow:
    raw = json.loads(path.read_text())
    if not isinstance(raw, dict) or not isinstance(raw.get("url"), str):
        raise ValueError("Flow requires a local app URL")
    url = urlsplit(raw["url"])
    if (
        url.scheme not in ("http", "https")
        or url.hostname not in ("localhost", "127.0.0.1", "::1")
        or url.username is not None
    ):
        raise ValueError("Flow URL must be on loopback without credentials")
    clicks = raw.get("clicks")
    if not isinstance(clicks, list) or not clicks:
        raise ValueError("Flow requires at least one click")
    for click in clicks:
        if not isinstance(click, dict) or not all(
            isinstance(click.get(field), str) and click[field].strip()
            for field in ("name", "target", "visible")
        ):
            raise ValueError("Each click requires name, target and visible selectors")
    return {"url": raw["url"], "clicks": clicks}


def require_ram() -> None:
    reading = subprocess.check_output(["vm_stat"], text=True, timeout=5)
    size = re.search(r"page size of (\d+) bytes", reading)
    counts = re.findall(
        r"^Pages (?:free|inactive|speculative|purgeable):\s+(\d+)\.",
        reading,
        re.MULTILINE,
    )
    if not size or len(counts) != 4:
        raise ValueError("Could not verify available RAM with vm_stat")
    available = int(size[1]) * sum(map(int, counts))
    if available <= MIN_AVAILABLE_RAM:
        raise ValueError("Browser check requires more than 4 GiB of available RAM")


def browser_clicks(flow: Flow) -> list[Timing]:
    require_ram()
    with TemporaryDirectory(prefix="pw-", dir=TEMP_ROOT) as directory:
        env = {
            **os.environ,
            "PWTEST_DAEMON_SESSION_DIR": directory,
            "NO_UPDATE_NOTIFIER": "1",
            "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1",
        }

        def cli(*args: str) -> str:
            result = subprocess.run(
                ["playwright-cli", "-s=pw", *args],
                cwd=directory, env=env, capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=BROWSER_TIMEOUT,
            )
            output = result.stdout or result.stderr
            if result.returncode or "### Error" in output:
                raise ValueError(output.partition("### Ran Playwright code")[0].strip())
            return output

        try:
            cli("open", "--browser=chrome", "--idle-timeout=30000")
            run = cli("run-code", CLICK_FLOW.replace("FLOW_DATA", json.dumps(flow)))
        finally:
            cli("close")

    _, section, output = run.partition("### Result\n")
    if not section:
        raise ValueError("No click receipt from Playwright")
    receipt, _ = json.JSONDecoder().raw_decode(output.lstrip())
    timings = receipt["clicks"]
    if [timing["name"] for timing in timings] != [
        click["name"] for click in flow["clicks"]
    ]:
        raise ValueError("The browser receipt did not cover every click")
    return timings


def require_revision(live: Path, expected: str) -> None:
    if live.resolve() != Path.cwd().resolve():
        raise ValueError("Run the merged check from the live checkout")
    root, head = subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel", "HEAD"], text=True, timeout=15,
    ).splitlines()
    if Path(root).resolve() != live.resolve() or head != expected:
        raise ValueError(f"expected live revision {expected}, found {head}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("no-screen")
    modes.add_parser("build").add_argument("flow", type=Path)
    merged = modes.add_parser("merged")
    merged.add_argument("flow", type=Path)
    merged.add_argument("live", type=Path)
    merged.add_argument("revision")
    args = parser.parse_args()
    if args.mode == "no-screen":
        print("app-test skipped: no screen")
        return 0
    try:
        if args.mode == "merged":
            require_revision(args.live, args.revision)
        clicks = browser_clicks(read_flow(args.flow))
        if args.mode == "merged":
            require_revision(args.live, args.revision)
            print(json.dumps({"revision": args.revision, "clicks": clicks}))
            print(f"step merged-test: PASS {args.revision}")
        else:
            print(json.dumps({"clicks": clicks}))
            print("step app-test: PASS")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as err:
        print(f"app check failed: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
