from __future__ import annotations

from pathlib import Path
from typing import Optional

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService

from spotify_graph.config import Settings, get_settings


def build_chrome_driver(
    *,
    headless: bool = True,
    settings: Optional[Settings] = None,
) -> webdriver.Chrome:
    """Start Chrome tuned for fast, read-only page visits.

    The browser sandbox stays on, and no implicit wait is set: every wait in
    this project is explicit, so a missing element costs nothing.
    """
    conf = settings or get_settings()

    options = ChromeOptions()
    options.page_load_strategy = "eager"  # do not wait for images and trackers
    options.add_argument("--window-size=1600,1000")
    options.add_argument("--lang=en-US")  # counts are parsed from English labels
    options.add_argument("--mute-audio")
    options.add_argument("--disable-notifications")
    # A long crawl would otherwise fill the disk with cached pages and pictures.
    options.add_argument("--disk-cache-size=52428800")
    options.add_argument("--media-cache-size=10485760")
    options.add_experimental_option("prefs", {"intl.accept_languages": "en-US,en"})
    if headless:
        options.add_argument("--headless=new")

    driver_path: Optional[str] = conf.chrome_driver_path
    if driver_path:
        service = ChromeService(executable_path=str(Path(driver_path).expanduser()))
        driver = webdriver.Chrome(service=service, options=options)
    else:
        driver = webdriver.Chrome(options=options)

    driver.set_page_load_timeout(30)
    driver.set_script_timeout(15)
    driver.implicitly_wait(0)
    return driver


__all__ = ["build_chrome_driver"]
