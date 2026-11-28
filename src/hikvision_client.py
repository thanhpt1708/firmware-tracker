"""Hikvision crawler and parser for firmware files using httpx."""

import json
import logging
import re
import shutil
import subprocess
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from src.draytek_client import FirmwareInfo
from src.http_client import BaseCrawlerClient

logger = logging.getLogger(__name__)


def format_file_size(bytes_size: int) -> str:
    """Format byte size into human readable string (e.g. 31.8M)."""
    if bytes_size >= 1024 * 1024 * 1024:
        return f"{bytes_size / (1024**3):.1f}G"
    if bytes_size >= 1024 * 1024:
        return f"{bytes_size / (1024**2):.1f}M"
    if bytes_size >= 1024:
        return f"{bytes_size / 1024:.0f}K"
    return f"{bytes_size}B"


class HikvisionClient(BaseCrawlerClient):
    """Client to scrape and parse Hikvision firmware releases."""

    DEFAULT_CATALOG_URL = "https://www.hikvision.com/en/support/download/firmware/"

    def __init__(self, timeout: float = 30.0, client: httpx.Client | None = None) -> None:
        super().__init__(timeout=timeout, client=client)
        self._cached_catalog_html: str | None = None
        self._catalog_fetch_failed = False
        self._catalog_error: str | None = None
        # Human-readable reason of the most recent failure, surfaced in Telegram alerts.
        self.last_error: str | None = None

    @staticmethod
    def _looks_like_catalog(html: str) -> bool:
        """Sanity check that the HTML really is the firmware catalog listing."""
        return 'class="nav-item' in html and "firmware-asstes" in html

    def _fail_catalog(self, reason: str) -> None:
        """Remember why the catalog could not be loaded for the rest of this run."""
        self.last_error = reason
        self._catalog_error = reason

    @staticmethod
    def _is_edgeone_challenge(html: str) -> bool:
        """Return True if the HTML appears to be a TencentEdgeOne JS bot challenge page."""
        if len(html) > 200_000:
            return False
        return any(
            marker in html
            for marker in ("EO-Bot-Js-Token", "EOJsChallengeSDK", "TEOJsChallengeSdk", "EO_Bot_Ssid")
        )

    @staticmethod
    def _solve_edgeone_challenge(js_html: str) -> dict[str, str] | None:
        """Solve TencentEdgeOne JS bot challenge (EO-Bot-Js-Token or __tst_status/EO_Bot_Ssid)."""
        if not HikvisionClient._is_edgeone_challenge(js_html):
            return None

        inline_scripts = [
            s.strip()
            for s in re.findall(r"<script[^>]*>(.*?)</script>", js_html, re.DOTALL | re.IGNORECASE)
            if s.strip()
        ]
        node_bin = shutil.which("node")
        if inline_scripts and node_bin:
            runner = (
                "const fs = require('fs');"
                "const vm = require('vm');"
                "const cookies = [];"
                "const sandbox = {"
                "  document: { set cookie(v) { cookies.push(String(v)); } },"
                "  location: { href: 'https://www.hikvision.com/en/support/download/firmware/' },"
                "  setTimeout: () => {},"
                "  btoa: (s) => Buffer.from(String(s), 'binary').toString('base64'),"
                "  atob: (s) => Buffer.from(String(s), 'base64').toString('binary'),"
                "  Date, Math, JSON, String, Array, Object, Int8Array, Uint8Array,"
                "  encodeURIComponent, decodeURIComponent, unescape, escape"
                "};"
                "sandbox.window = sandbox;"
                "sandbox.self = sandbox;"
                "sandbox.globalThis = sandbox;"
                "const code = fs.readFileSync(0, 'utf8');"
                "vm.runInNewContext(code, sandbox, { timeout: 15000 });"
                "console.log(JSON.stringify(cookies));"
            )
            try:
                proc = subprocess.run(  # noqa: S603
                    [node_bin, "-e", runner],
                    input="\n".join(inline_scripts),
                    capture_output=True,
                    text=True,
                    timeout=20.0,
                    check=True,
                )
                raw_cookies: list[str] = json.loads(proc.stdout.strip())
                parsed: dict[str, str] = {}
                for item in raw_cookies:
                    pair = item.split(";", 1)[0].strip()
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        parsed[k.strip()] = v.strip()
                if "EO-Bot-Js-Token" in parsed or (
                    "__tst_status" in parsed and "EO_Bot_Ssid" in parsed
                ):
                    return parsed
            except (subprocess.SubprocessError, json.JSONDecodeError, OSError) as e:
                logger.debug("Node VM challenge evaluation failed, falling back to regex: %s", e)

        if "EO_Bot_Ssid" not in js_html or "__tst_status" not in js_html:
            return None

        nums = [int(x) for x in re.findall(r"[A-Za-z_]\w*:(\d+)", js_html)]
        ssid_parts = re.findall(r"\(t,(\d+)\)", js_html)
        if not nums or not ssid_parts:
            return None

        return {
            "__tst_status": f"{sum(nums)}#",
            "EO_Bot_Ssid": "".join(ssid_parts),
        }

    def fetch_catalog(self, catalog_url: str = DEFAULT_CATALOG_URL) -> str | None:
        """Fetch the full firmware catalog HTML (caches in-memory during session)."""
        if self._cached_catalog_html is not None:
            return self._cached_catalog_html
        if self._catalog_fetch_failed:
            # Avoid hammering the site once per model after a failed fetch.
            self.last_error = self._catalog_error
            return None

        self._catalog_fetch_failed = True
        try:
            logger.info("Fetching Hikvision firmware catalog from %s...", catalog_url)
            resp = self.client.get(catalog_url)

            for attempt in range(1, 3):
                challenge_cookies = self._solve_edgeone_challenge(resp.text)
                if not challenge_cookies:
                    break
                logger.info(
                    "Detected TencentEdgeOne JS challenge (attempt %d), solving cookies...",
                    attempt,
                )
                domain = urlparse(str(resp.url)).hostname or "www.hikvision.com"
                self.client.cookies.clear()
                for name, value in challenge_cookies.items():
                    self.client.cookies.set(name, value, domain=domain, path="/")
                resp = self.client.get(catalog_url)

            logger.info(
                "Hikvision catalog response: status=%d url=%s content_type=%r "
                "content_length=%r server=%r",
                resp.status_code,
                resp.url,
                resp.headers.get("content-type"),
                resp.headers.get("content-length"),
                resp.headers.get("server"),
            )
            if resp.status_code == 200 and self._is_edgeone_challenge(resp.text):
                self._fail_catalog("Hikvision trả về trang chống bot (TencentEdgeOne) mà bộ giải không xử lý được")
                logger.error("%s (Length: %d).", self.last_error, len(resp.text))
                return None
            if resp.status_code == 200 and not self._looks_like_catalog(resp.text):
                self._fail_catalog(f"Catalog Hikvision không đúng cấu trúc ({len(resp.text)} bytes)")
                logger.error("%s, body prefix: %r", self.last_error, resp.text[:300])
                return None
            if resp.status_code == 200:
                self._catalog_fetch_failed = False
                self._cached_catalog_html = resp.text
                logger.info(
                    "Hikvision catalog loaded successfully (%.2f MB).",
                    len(resp.text) / (1024 * 1024),
                )
                return self._cached_catalog_html
            self._fail_catalog(f"Không tải được catalog Hikvision: HTTP {resp.status_code}")
            logger.error(
                "Failed to fetch catalog: HTTP %d (Length: %d, body prefix: %r)",
                resp.status_code,
                len(resp.text),
                resp.text[:300],
            )
        except httpx.HTTPError as e:
            self._fail_catalog(f"Lỗi kết nối tới Hikvision: {type(e).__name__}")
            logger.error("HTTP error while fetching Hikvision catalog: %s", e)
        return None

    def find_model_block(self, html: str, target: str) -> str | None:
        """Find and extract the enclosing HTML block for a given model target."""
        clean_target = target.lower().strip()
        variants = [
            clean_target,
            clean_target.replace("/", "-"),
            clean_target.replace("-", "").replace("/", ""),
        ]
        if not clean_target.startswith(("ids-", "ds-", "ids", "ds")):
            variants.extend([
                f"ids-{clean_target.replace('/', '-')}",
                f"ds-{clean_target.replace('/', '-')}",
            ])

        # Support common Hikvision Smart Hybrid Light suffixes (-LIU, -LIUF, -LIU-F, -LIU(F))
        if clean_target.endswith("liuf"):
            base = clean_target[:-1]
            variants.extend([base, f"{base}-f", f"{base}(f)"])
        elif clean_target.endswith("liu"):
            variants.extend([f"{clean_target}f", f"{clean_target}-f", f"{clean_target}(f)"])

        idx = -1
        html_lower = html.lower()
        for variant in variants:
            found_pos = html_lower.find(variant)
            if found_pos != -1:
                idx = found_pos
                logger.debug("Found model match with variant '%s' at offset %d", variant, idx)
                break

        if idx == -1:
            return None

        start_tag = '<div class="nav-item'
        start_idx = html.rfind(start_tag, 0, idx)
        if start_idx == -1:
            start_idx = 0

        next_idx = html.find(start_tag, idx + 10)
        if next_idx == -1:
            next_idx = len(html)

        return html[start_idx:next_idx]

    def parse_model_block(
        self,
        block_html: str,
        model_id: str,
        model_name: str,
        region: str = "Asia",
    ) -> FirmwareInfo | None:
        """Parse model block to extract latest firmware, release notes, and download links."""
        soup = BeautifulSoup(block_html, "html.parser")
        main_link = soup.find("a", class_="link")
        product_title = main_link.text.strip() if main_link else model_name
        product_path = main_link["href"] if main_link and "href" in main_link.attrs else ""
        product_url = urljoin("https://www.hikvision.com", product_path) if product_path else self.DEFAULT_CATALOG_URL

        # Extract all firmware download links
        firmware_elems = soup.select(".firmware-asstes a.assets")
        if not firmware_elems:
            logger.warning("No firmware assets found in block for %s", model_id)
            return None

        firmwares: list[dict[str, str]] = []
        for elem in firmware_elems:
            title = elem.get("data-title") or elem.text.strip()
            href = elem.get("data-href") or elem.get("data-link") or elem.get("href") or ""
            if href:
                firmwares.append({"title": title, "url": href})

        if not firmwares:
            return None

        # Select the preferred regional firmware (e.g. Asia vs Europe)
        chosen_fw = firmwares[0]
        region_clean = region.lower().strip()
        for fw in firmwares:
            if region_clean in fw["title"].lower():
                chosen_fw = fw
                break

        fw_url = chosen_fw["url"]
        fw_title = chosen_fw["title"]
        fw_zip_name = fw_url.split("/")[-1].split("?")[0]

        # Extract version
        version = "Unknown"
        ver_match = re.search(r"[vV](\d+(?:\.\d+)+)", fw_title) or re.search(r"[vV](\d+(?:\.\d+)+)", fw_zip_name)
        if ver_match:
            version = ver_match.group(1)

        # Extract build date if present (e.g. 251217 -> 2025-12-17)
        release_date = None
        build_match = re.search(r"build[_\s]?(\d{6})|_(\d{6})(?:_|\.|$)", fw_title, re.IGNORECASE) or re.search(
            r"_(\d{6})_", fw_zip_name
        )
        if build_match:
            b_str = build_match.group(1) or build_match.group(2)
            try:
                year = 2000 + int(b_str[:2])
                month = b_str[2:4]
                day = b_str[4:6]
                release_date = f"{year}-{month}-{day}"
            except ValueError:
                logger.debug("Failed to parse date from build string '%s'", b_str)

        # Extract release notes PDF
        rn_elem = soup.select_one(".release-asstes a.assets")
        rn_url = None
        if rn_elem:
            rn_url = rn_elem.get("data-href") or rn_elem.get("data-link") or rn_elem.get("href")

        # Query file size and Last-Modified via HEAD request
        firmware_size = None
        try:
            head_resp = self.client.head(
                fw_url,
                headers={"Referer": self.DEFAULT_CATALOG_URL},
                timeout=10.0,
            )
            if head_resp.status_code == 200:
                content_len = head_resp.headers.get("content-length")
                if content_len and content_len.isdigit():
                    firmware_size = format_file_size(int(content_len))

                if not release_date:
                    last_mod = head_resp.headers.get("last-modified")
                    if last_mod:
                        release_date = last_mod
        except httpx.HTTPError as e:
            logger.debug("Failed HEAD request on firmware asset %s: %s", fw_url, e)

        return FirmwareInfo(
            model_id=model_id,
            model_name=product_title if product_title != "Unknown" else model_name,
            version=version,
            version_dir_url=product_url,
            firmware_zip_url=fw_url,
            firmware_zip_name=fw_zip_name,
            firmware_size=firmware_size,
            release_note_url=rn_url,
            release_date=release_date,
            brand="hikvision",
        )

    def get_latest_firmware(
        self,
        model_id: str,
        model_name: str,
        catalog_url: str = DEFAULT_CATALOG_URL,
        region: str = "Asia",
        model_name_match: str | None = None,
    ) -> FirmwareInfo | None:
        """Find the latest firmware release for a given Hikvision model."""
        self.last_error = None
        html = self.fetch_catalog(catalog_url)
        if not html:
            self.last_error = self.last_error or "Không tải được catalog Hikvision"
            logger.warning("Could not obtain Hikvision catalog HTML")
            return None

        search_query = model_name_match or model_id
        block = self.find_model_block(html, search_query)
        if not block:
            self.last_error = f"Không tìm thấy model '{search_query}' trong catalog Hikvision"
            logger.warning("Model block not found for '%s' in Hikvision catalog", search_query)
            return None

        info = self.parse_model_block(
            block_html=block,
            model_id=model_id,
            model_name=model_name,
            region=region,
        )
        if info is None:
            self.last_error = f"Không đọc được firmware của '{search_query}' trong catalog Hikvision"
        return info
