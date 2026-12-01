"""下载与 GitHub API。

只认 https；GITHUB_TOKEN（Actions 自带）只发给 api.github.com，避免把令牌带到别的主机。
"""

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .errors import NotFound, PackagerError

USER_AGENT = "aide-plus-tools-packager"
API = "https://api.github.com"
TIMEOUT = 60
ATTEMPTS = 4


class _NoTokenOnRedirect(urllib.request.HTTPRedirectHandler):
    """重定向到别的主机时去掉 Authorization，且不许降级到 http"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise PackagerError(f"拒绝重定向到 {newurl}")
        request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if request is not None and urlsplit(newurl).hostname != urlsplit(req.full_url).hostname:
            request.remove_header("Authorization")
        return request


def _open(url, headers):
    if urlsplit(url).scheme != "https":
        raise PackagerError(f"只允许 https：{url}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    return urllib.request.build_opener(_NoTokenOnRedirect).open(request, timeout=TIMEOUT)


def get(url, headers=None):
    """取一个地址的全部内容；网络错误与 5xx / 429 重试，4xx 直接报"""
    for attempt in range(ATTEMPTS):
        try:
            with _open(url, headers or {}) as response:
                data = response.read()
                expected = response.headers.get("Content-Length")
                if expected is not None and int(expected) != len(data):
                    raise ConnectionError(f"只收到 {len(data)}/{expected} 字节")
                return data
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise NotFound(f"{url}: HTTP 404") from error
            if error.code < 500 and error.code != 429:
                raise PackagerError(f"{url}: HTTP {error.code}") from error
            failure = error
        except (OSError, urllib.error.URLError) as error:
            failure = error
        if attempt + 1 < ATTEMPTS:
            time.sleep(2 ** attempt * 2)
    raise PackagerError(f"{url}: {failure}")


def api(path):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return json.loads(get(f"{API}/{path.lstrip('/')}", headers))


def api_pages(path, pages=10):
    """翻页取完一个列表"""
    items = []
    for page in range(1, pages + 1):
        joiner = "&" if "?" in path else "?"
        batch = api(f"{path}{joiner}per_page=100&page={page}")
        items.extend(batch)
        if len(batch) < 100:
            return items
    raise PackagerError(f"{path}: 超过 {pages} 页")


def download(urls, sha256, size, cache):
    """依次试几个地址，直到大小与 SHA-256 都对上；cache 里已有合格的就不下"""
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / sha256
    if target.is_file():
        data = target.read_bytes()
        if hashlib.sha256(data).hexdigest() == sha256:
            return data
    problems = []
    for url in urls:
        try:
            data = get(url)
        except PackagerError as error:
            problems.append(str(error))
            continue
        actual = hashlib.sha256(data).hexdigest()
        if actual != sha256 or (size is not None and len(data) != size):
            problems.append(f"{url}: 校验不符（{len(data)} 字节，{actual}）")
            continue
        partial = cache / (sha256 + ".part")
        partial.write_bytes(data)
        partial.replace(target)
        return data
    raise PackagerError("下载失败：" + "；".join(problems))
