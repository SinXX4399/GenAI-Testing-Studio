"""reports / formatting."""

from urllib.parse import urlsplit
import re
import pandas as pd

def card_value(value):
    return value is not None and pd.notna(value) and str(value).strip().lower() not in ("", "nan", "none", "null")

def card_text(value):
    return str(value) if card_value(value) else "—"

def card_number(value):
    try:
        n = float(value)
        return n if pd.notna(n) and abs(n) != float("inf") else None
    except (TypeError, ValueError):
        return None

def reference_urls(value):
    # Conservative matching: preserve path, query, fragment and scheme.
    # Extract literal HTTP(S) links, including Markdown links.
    if not card_value(value):
        return {}
    found = {}
    for match in re.finditer(r"""https?://[^\s<>"'\x00-\x1f]+""", str(value), re.I):
        url = match.group().rstrip(".,;!?。，”’、")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        while url.endswith("]") and url.count("]") > url.count("["):
            url = url[:-1]
        try:
            p = urlsplit(url)
            if not p.hostname or p.username or p.password:
                continue
            port = p.port
            host = p.hostname.lower()
            if ":" in host:
                host = "[" + host + "]"
            scheme = p.scheme.lower()
            if port is not None and (scheme, port) not in (("http",80),("https",443)):
                host += ":" + str(port)
            normalized = p._replace(scheme=scheme,netloc=host,path=p.path or "/").geturl()
            found.setdefault(normalized,url)
        except ValueError:
            continue
    return found
