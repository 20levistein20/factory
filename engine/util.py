"""Small stdlib-only helpers: HTTP with retries, time parsing, safe numerics, normal distribution."""
from __future__ import annotations

import gzip
import json
import math
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from statistics import NormalDist

_N = NormalDist()
UA = "factory-arena/1.0 (paper trading; public market data only)"


class HttpError(Exception):
    def __init__(self, url, status, detail=""):
        super().__init__(f"{status} {url} {detail}"[:300])
        self.status = status


def http_json(url, method="GET", body=None, headers=None, timeout=12, retries=2, backoff=0.8):
    """GET/POST JSON. Retries 429 and 5xx with exponential backoff. Raises HttpError."""
    data = None
    hdrs = {"User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "gzip"}
    if headers:
        hdrs.update(headers)
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = HttpError(url, e.code, e.reason or "")
            if e.code not in (429, 500, 502, 503, 504):
                raise last
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = HttpError(url, 0, repr(e))
        except json.JSONDecodeError as e:
            raise HttpError(url, -1, "bad json " + str(e))
        if attempt < retries:
            time.sleep(backoff * (2 ** attempt))
    raise last


def parse_iso(s):
    """ISO-8601 string -> unix seconds (float). None on failure."""
    if not s or not isinstance(s, str):
        return None
    try:
        t = s.strip().replace("Z", "+00:00")
        if "." in t:  # trim fractional seconds to 6 digits, keep offset
            head, rest = t.split(".", 1)
            frac, off = rest, ""
            for sep in ("+", "-"):
                if sep in rest:
                    i = rest.index(sep)
                    frac, off = rest[:i], rest[i:]
                    break
            t = head + "." + (frac + "000000")[:6] + off
        d = datetime.fromisoformat(t)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except Exception:
        return None


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def hhmm(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H%M")


def fnum(x, default=None):
    """Safe float parse; returns default for None/''/nan/garbage."""
    if x is None or x == "":
        return default
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    if math.isnan(v) or math.isinf(v):
        return default
    return v


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def norm_cdf(x):
    return _N.cdf(x)


def norm_ppf(p):
    return _N.inv_cdf(clamp(p, 1e-12, 1 - 1e-12))


def r4(x):
    return None if x is None else round(x, 4)


def r2(x):
    return None if x is None else round(x, 2)
