"""Bounded public web reads: RSS/Atom feeds and news search, used for discovery and as
fallback evidence when the model's own web-search tool is unavailable."""

from html.parser import HTMLParser
import ipaddress
import socket
from urllib import request
from urllib.error import URLError
from urllib.parse import quote_plus, urlsplit
import xml.etree.ElementTree as ET

USER_AGENT = 'income-research-agent/0.1 (+personal research; RSS reader)'
MAX_BYTES = 2_000_000


class FetchBlocked(RuntimeError):
    pass


def _public_host(hostname):
    try:
        infos = socket.getaddrinfo(hostname, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise FetchBlocked(f'DNS lookup failed for {hostname}') from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise FetchBlocked(f'{hostname} resolves to a non-public address')


def check_url(url):
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
        raise FetchBlocked('Only public https URLs are fetched')
    _public_host(parts.hostname)


class _CheckedRedirects(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = request.build_opener(_CheckedRedirects)


def fetch(url, timeout=20):
    check_url(url)
    req = request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept': '*/*'})
    try:
        with _opener.open(req, timeout=timeout) as response:
            body = response.read(MAX_BYTES + 1)
    except URLError as exc:
        raise FetchBlocked(f'Fetch failed: {getattr(exc, "reason", exc)}') from exc
    if len(body) > MAX_BYTES:
        raise FetchBlocked('Response too large')
    return body


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def strip_html(text):
    parser = _Text()
    parser.feed(text or '')
    return ' '.join(' '.join(parser.parts).split())


def _local(tag):
    return tag.rsplit('}', 1)[-1]


def parse_feed(body, limit=10):
    """Parse RSS 2.0 or Atom into [{'title','url','summary','published','source'}]."""
    root = ET.fromstring(body)
    items = []
    for element in root.iter():
        if _local(element.tag) not in {'item', 'entry'}:
            continue
        entry = {'title': '', 'url': '', 'summary': '', 'published': '', 'source': ''}
        for child in element:
            name = _local(child.tag)
            text = (child.text or '').strip()
            if name == 'title':
                entry['title'] = strip_html(text)
            elif name == 'link':
                entry['url'] = child.get('href') or text
            elif name in {'description', 'summary', 'content'} and not entry['summary']:
                entry['summary'] = strip_html(text)[:600]
            elif name in {'pubDate', 'published', 'updated'} and not entry['published']:
                entry['published'] = text
            elif name == 'source':
                entry['source'] = text
        if entry['title'] and entry['url'].startswith('http'):
            items.append(entry)
        if len(items) >= limit:
            break
    return items


def news_search_url(query):
    return (
        'https://news.google.com/rss/search?q='
        + quote_plus(query + ' when:90d')
        + '&hl=en&gl=US&ceid=US:en'
    )


def gather(queries, feeds, per_query=6, fetcher=fetch):
    """Collect recent headlines. Returns (items, problems); one failing source never
    stops the rest."""
    items, problems, seen = [], [], set()
    targets = [(q, news_search_url(q)) for q in queries] + [(f, f) for f in feeds]
    for label, url in targets:
        try:
            found = parse_feed(fetcher(url), per_query)
        except (FetchBlocked, ET.ParseError, OSError) as exc:
            problems.append(f'{label}: {exc}')
            continue
        for item in found:
            if item['url'] in seen:
                continue
            seen.add(item['url'])
            items.append(dict(item, query=label))
    return items, problems


def digest(items, limit=60):
    """Compact text form of collected items for a prompt."""
    lines = []
    for n, item in enumerate(items[:limit], 1):
        line = f'[{n}] {item["title"]}'
        if item.get('source'):
            line += f' — {item["source"]}'
        if item.get('published'):
            line += f' ({item["published"][:16]})'
        line += f'\n    {item["url"]}'
        if item.get('summary') and item['summary'] != item['title']:
            line += f'\n    {item["summary"][:300]}'
        lines.append(line)
    return '\n'.join(lines)
