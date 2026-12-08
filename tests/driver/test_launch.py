"""Launch: a browser for the duration of a block, and nothing left over.

A launch owns everything it created -- the process, the pipe and the profile
directory -- and the point of the context manager is that leaving the block
disposes of all three.
"""

import os
import re

import pytest

from wirespec.browser import Browser
from wirespec.cdp import browser as browser_domain
from wirespec.errors import LaunchError
from wirespec.page import Page

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_launch_gives_a_live_chrome_and_takes_it_away_again(chrome_binary: str) -> None:
    """The whole of §6.1's first line, in one test: a context
    manager whose body has a browser and whose exit has none."""
    async with Browser.launch() as browser:
        version = await browser.connection.send(browser_domain.GetVersion())
        assert "Chrome" in version.product
        pid = browser.connection.transport.pid
        assert pid > 0
        profile = browser.user_data_dir
        assert os.path.isdir(profile)
    assert browser.connection.closed
    assert not os.path.exists(profile), "the profile directory outlived the browser that owned it"


async def test_a_machine_with_no_chrome_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Naming what it looked for, because the fix is either a package or an
    environment variable and the message is what decides which."""
    monkeypatch.delenv("E2E_CHROME_BINARY", raising=False)
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(LaunchError) as raised:
        async with Browser.launch():
            pass
    assert "E2E_CHROME_BINARY" in str(raised.value)
    assert "google-chrome" in str(raised.value)


def _descendants(root: int) -> list[str]:
    """The command line of every process under ``root``."""
    children: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                with open(f"/proc/{entry}/stat") as stat:
                    parent = int(stat.read().rsplit(")", 1)[1].split()[1])
            except OSError:
                continue
            children.setdefault(parent, []).append(int(entry))
    found, todo = [], list(children.get(root, []))
    while todo:
        pid = todo.pop()
        todo += children.get(pid, [])
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as cmdline:
                found.append(cmdline.read().replace(b"\0", b" ").decode(errors="replace"))
        except OSError:
            pass
    return found


async def test_chrome_runs_only_what_a_page_needs(browser: Browser, page: Page) -> None:
    """A test browser is not somebody's Chrome: no built-in extensions, and
    no background service beyond the network and storage a page uses.

    Measured on a parallel suite before this: the built-in extensions were five
    of every eight renderers, and the on-device model service cost more than
    every page renderer together. None of it is anything a test reads.
    """
    await page.goto("/index.html")
    processes = _descendants(browser.connection.transport.pid)
    extensions = [p for p in processes if "--extension-process" in p]
    services = {m.group(1).rsplit(".", 1)[-1] for p in processes if (m := re.search(r"--utility-sub-type=(\S+)", p))}
    assert not extensions, f"{len(extensions)} extension renderers are running"
    assert services <= {"NetworkService", "StorageService"}, f"unneeded services: {sorted(services)}"
