# feature_ids: APP-01, NFR-07
"""The only update source. Every redirect is validated before opening a socket."""
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from ccwa.app.outbound import tls_context
from ccwa.core.errors import AppError

REPOSITORY = "FuHehe12/cc-wire-analyzer"
RELEASES_PAGE = f"https://github.com/{REPOSITORY}/releases"
LATEST_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
MAX_ASSET = 400*1024*1024


def allowed(url):
    try:
        value = urlsplit(url)
        host = (value.hostname or "").lower()
        if value.scheme != "https" or value.username is not None or value.password is not None or value.port not in (None, 443) or value.fragment:
            raise ValueError
        if not any(host == suffix or host.endswith("."+suffix) for suffix in ("github.com", "githubusercontent.com")):
            raise ValueError
    except ValueError:
        raise AppError("integrity_failed", details={"reason": "update_source_denied"}) from None
    return url


class CheckedRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, request, response, code, message, headers, new_url):
        return super().redirect_request(request, response, code, message, headers, allowed(new_url))


class ReleaseSource:
    def __init__(self, *, opener=None, version="dev"):
        self.opener, self.version = opener, version

    def open(self, url):
        opener = self.opener or urllib.request.build_opener(CheckedRedirect(), urllib.request.HTTPSHandler(context=tls_context()))
        request = urllib.request.Request(allowed(url), headers={"User-Agent": "CC-Wire-Analyzer/"+self.version,
            "Accept": "application/vnd.github+json" if url == LATEST_API else "application/octet-stream"})
        try:
            response = opener.open(request, timeout=30)
        except urllib.error.HTTPError as error:
            raise AppError("capability_unavailable", details={"reason": "update_source_http_error", "status": error.code}) from None
        except (urllib.error.URLError, OSError):
            raise AppError("capability_unavailable", details={"reason": "update_source_unavailable"}) from None
        try:
            allowed(response.geturl())
        except BaseException:
            response.close()
            raise
        return response

    def bytes(self, url, maximum):
        with self.open(url) as response:
            data = response.read(maximum+1)
        if len(data) > maximum:
            raise AppError("input_too_large")
        return data

    def latest(self, platform):
        try:
            value = json.loads(self.bytes(LATEST_API, 2*1024*1024))
            tag = value["tag_name"]
            if not re.fullmatch(r"v\d+\.\d+\.\d+", tag) or value.get("draft") or value.get("prerelease"):
                raise ValueError
            ending = "windows.exe" if platform == "win32" else "macos.zip" if platform == "darwin" else None
            name = f"cc-wire-analyzer-{tag}-{ending}" if ending else ""
            assets = value["assets"]
            if not isinstance(assets, list) or len(assets) > 64:
                raise ValueError
            def asset(wanted):
                matches = [item for item in assets if item.get("name") == wanted]
                if len(matches) != 1:
                    raise AppError("integrity_failed", details={"reason": "update_asset_or_checksums_missing"})
                item = matches[0]
                url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{wanted}"
                if item.get("browser_download_url") != url or type(item.get("size")) is not int or not 0 < item["size"] <= MAX_ASSET:
                    raise ValueError
                return {"name": wanted, "url": url, "size": item["size"]}
            chosen, checksum = asset(name), asset("SHA256SUMS.txt")
            notes = value.get("body") or ""
            if not isinstance(notes, str) or len(notes) > 65536:
                raise ValueError
            return {"version": tag[1:], "notes": notes, "asset": chosen, "checksums": checksum}
        except (ValueError, KeyError, TypeError, AttributeError):
            raise AppError("integrity_failed", details={"reason": "invalid_release_metadata"}) from None

    def expected_hash(self, release):
        try:
            text = self.bytes(release["checksums"]["url"], 2*1024*1024).decode("utf-8")
            sums = {}
            for line in text.splitlines():
                match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *]([A-Za-z0-9_.-]+)", line)
                if not match or match[2] in sums:
                    raise ValueError
                sums[match[2]] = match[1].lower()
            return sums[release["asset"]["name"]]
        except (UnicodeError, ValueError, KeyError):
            raise AppError("integrity_failed", details={"reason": "update_checksum_missing_or_invalid"}) from None

    def download(self, release, target, progress):
        expected = self.expected_hash(release)
        digest, size = hashlib.sha256(), 0
        asset = release["asset"]
        deadline = time.monotonic()+30*60
        with self.open(asset["url"]) as response, target.open("xb") as output:
            while data := response.read(65536):
                if time.monotonic() > deadline:
                    raise AppError("capability_unavailable", details={"reason": "update_download_timeout"})
                size += len(data)
                if size > min(MAX_ASSET, asset["size"]):
                    raise AppError("input_too_large")
                output.write(data)
                digest.update(data)
                progress(size, asset["size"])
            import os
            output.flush()
            os.fsync(output.fileno())
        if size != asset["size"] or digest.hexdigest() != expected:
            raise AppError("integrity_failed", details={"reason": "update_checksum_mismatch"})
        return expected


def newer(latest, current):
    def parts(value):
        match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", value)
        return tuple(map(int, match.groups())) if match else None
    first, second = parts(latest), parts(current)
    return first is not None and second is not None and first > second
