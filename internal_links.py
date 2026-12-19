#!/usr/bin/env python3
"""Internal link finder.

Crawls a site (from its sitemap, or by following links) and finds:

* internal link opportunities: pages that mention a topic but do not link to the
  page you want to rank for it, with the sentence where a link would fit;
* orphan pages and pages with few contextual internal links;
* broken and redirected internal links, nofollow internal links and click depth.

    python internal_links.py https://example.com/
    python internal_links.py https://example.com/ --target https://example.com/pricing/ --keyword "pricing plans"
    python internal_links.py https://example.com/ --targets targets.csv -o opportunities.csv

https://github.com/syedbaqarrizvi/internal-link-finder
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

__version__ = "1.0.0"

USER_AGENT = (
    "Mozilla/5.0 (compatible; InternalLinkFinder/%s; "
    "+https://baqarrizvi.net/tools/internal-link-finder/)" % __version__
)

SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "select", "textarea"}
CHROME_TAGS = {"nav", "header", "footer", "aside"}
BLOCK_TAGS = {
    "p", "div", "li", "ul", "ol", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "tr",
    "table", "section", "article", "main", "header", "footer", "nav", "aside", "blockquote", "pre",
    "figure", "figcaption", "dt", "dd", "dl", "form", "label", "button", "summary", "details",
}
NON_PAGE_EXT = re.compile(
    r"\.(?:jpe?g|png|gif|webp|avif|svg|ico|pdf|zip|gz|mp4|mp3|webm|woff2?|ttf|css|js|xml|txt|json)$", re.I)


# ---------- URLs ----------

def clean_url(url: str, base: str | None = None) -> str | None:
    """Absolute http(s) URL without the fragment, with lower-case scheme and host."""
    if base is not None:
        url = urljoin(base, url.strip())
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        return None
    host = p.hostname.lower()
    port = p.port if p.port and p.port not in (80, 443) else None
    netloc = host + (f":{port}" if port else "")
    return urlunsplit((p.scheme.lower(), netloc, p.path or "/", p.query, ""))


def site_host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def same_site(a: str, b: str) -> bool:
    return site_host(a) == site_host(b)


def url_key(url: str) -> str:
    """Loose identity of a page: ignores scheme, www., a trailing slash and the fragment."""
    p = urlsplit(url)
    path = p.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return site_host(url) + path + (f"?{p.query}" if p.query else "")


# ---------- HTML ----------

@dataclass
class Link:
    href: str
    text: str
    rel: str = ""
    in_content: bool = True


@dataclass
class Page:
    url: str
    status: int = 0
    final: str = ""
    redirected: bool = False
    title: str = ""
    canonical: str = ""
    noindex: bool = False
    text: str = ""
    links: list[Link] = field(default_factory=list)
    error: str = ""


class _Parser(HTMLParser):
    """One pass that keeps text and links with where they sit (main, article, nav...)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = {"main": 0, "article": 0, "chrome": 0, "skip": 0, "title": 0, "body": 0}
        self.parts: list[tuple[str, bool, bool, bool]] = []  # text, in_main, in_article, in_chrome
        self.links: list[tuple[str, str, str, bool, bool, bool]] = []
        self.current: dict | None = None
        self.open: list[tuple[str, str]] = []  # (tag, area) for tags that opened an area
        self.title = ""
        self.canonical = ""
        self.noindex = False

    def _where(self) -> tuple[bool, bool, bool]:
        return self.depth["main"] > 0, self.depth["article"] > 0, self.depth["chrome"] > 0

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag in SKIP_TAGS:
            self.depth["skip"] += 1
            return
        if tag == "meta" and a.get("name", "").lower() in ("robots", "googlebot"):
            self.noindex = self.noindex or "noindex" in a.get("content", "").lower()
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonical = a.get("href", "")
        area = None
        if tag == "title":
            area = "title"
        elif tag == "main" or a.get("role", "").lower() == "main":
            area = "main"
        elif tag == "article":
            area = "article"
        elif tag in CHROME_TAGS:
            area = "chrome"
        if area:
            self.depth[area] += 1
            self.open.append((tag, area))
        if tag in BLOCK_TAGS:
            self._text(" ")
        if tag == "a":
            self.current = {"href": a.get("href", ""), "rel": a.get("rel", "").lower(), "text": [], "alt": ""}
        elif tag == "img" and self.current is not None and not self.current["alt"]:
            self.current["alt"] = a.get("alt", "")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self.depth["skip"] = max(0, self.depth["skip"] - 1)
            return
        if tag == "a" and self.current is not None:
            c = self.current
            text = squash("".join(c["text"])) or squash(c["alt"])
            self.links.append((c["href"], text, c["rel"], *self._where()))
            self.current = None
        for i in range(len(self.open) - 1, -1, -1):
            if self.open[i][0] == tag:
                self.depth[self.open[i][1]] -= 1
                del self.open[i]
                break
        if tag in BLOCK_TAGS:
            self._text(" ")

    def handle_data(self, data):
        if self.depth["skip"]:
            return
        if self.depth["title"]:
            self.title += data
            return
        if self.current is not None:
            self.current["text"].append(data)
        self._text(data)

    def _text(self, data: str) -> None:
        self.parts.append((data, *self._where()))


def squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def parse_page(html: str, base_url: str) -> Page:
    """Title, canonical, noindex, the main content text and every link on the page.

    The main content is <main> (or role="main") when the page has one, else <article>,
    else the whole body without <nav>, <header>, <footer> and <aside>. A link counts as
    "in content" when it sits inside that area, which is what a contextual link is.
    """
    p = _Parser()
    try:
        p.feed(html)
        p.close()
    except Exception:  # noqa: BLE001 - broken HTML still gives what was parsed so far
        pass
    has_main = any(m and t.strip() for t, m, _, _ in p.parts)
    has_article = any(a and t.strip() for t, _, a, _ in p.parts)

    def in_content(m: bool, a: bool, c: bool) -> bool:
        if has_main:
            return m
        if has_article:
            return a
        return not c

    page = Page(url=base_url, title=squash(p.title), noindex=p.noindex)
    page.canonical = clean_url(p.canonical, base_url) or "" if p.canonical else ""
    page.text = squash("".join(t for t, m, a, c in p.parts if in_content(m, a, c)))[:200000]
    for href, text, rel, m, a, c in p.links:
        url = clean_url(href, base_url) if href and not href.startswith("#") else None
        if url:
            page.links.append(Link(url, text, rel, in_content(m, a, c)))
    return page


# ---------- Topic matching ----------

def phrase_pattern(phrase: str) -> re.Pattern | None:
    words = phrase.split()
    if not words:
        return None
    body = r"\s+".join(re.escape(w) for w in words)
    return re.compile(r"(?<!\w)" + body + r"(?!\w)", re.I)


def find_mentions(text: str, phrase: str) -> list[tuple[int, int]]:
    pat = phrase_pattern(phrase)
    return [(m.start(), m.end()) for m in pat.finditer(text)] if pat else []


def snippet(text: str, start: int, end: int, width: int = 90) -> str:
    """The text around a match, cut at word boundaries, with the match in [brackets]."""
    a = max(0, start - width)
    b = min(len(text), end + width)
    if a > 0:
        sp = text.find(" ", a, start)
        a = sp + 1 if sp != -1 else a
    if b < len(text):
        sp = text.rfind(" ", end, b)
        b = sp if sp != -1 else b
    return (("…" if a > 0 else "") + text[a:start] + "[" + text[start:end] + "]" + text[end:b]
            + ("…" if b < len(text) else ""))


@dataclass
class Opportunity:
    page: str
    title: str
    mentions: int
    phrase: str
    snippet: str
    nav_link: bool = False   # the page links to the target only from its menu, header or footer


@dataclass
class TargetReport:
    target: str
    phrases: list[str]
    linking: list[tuple[str, str]] = field(default_factory=list)   # page, anchor text
    opportunities: list[Opportunity] = field(default_factory=list)


def find_opportunities(pages: list[Page], target: str, phrases: list[str],
                       aliases: dict[str, str] | None = None) -> TargetReport:
    """Pages that mention one of the phrases in their main content but do not link to target.

    Only links inside the main content count as linking: a link in the menu or footer is
    on every page and carries little topical context, so such pages stay opportunities.
    """
    aliases = aliases or {}
    tkey = url_key(aliases.get(target, target))
    rep = TargetReport(target=target, phrases=phrases)
    for pg in pages:
        if pg.error or not pg.text or url_key(pg.final or pg.url) == tkey or url_key(pg.url) == tkey:
            continue
        to_target = [ln for ln in pg.links if url_key(aliases.get(ln.href, ln.href)) == tkey]
        anchors = [ln.text for ln in to_target if ln.in_content]
        if anchors:
            anchor = anchors[0] or "(no anchor text)"
            rep.linking.append((pg.final or pg.url, anchor if len(anchor) <= 100 else anchor[:99].rstrip() + "…"))
            continue
        best = None
        total = 0
        for ph in phrases:
            hits = find_mentions(pg.text, ph)
            total += len(hits)
            if hits and best is None:
                best = (ph, snippet(pg.text, *hits[0]))
        if best:
            rep.opportunities.append(Opportunity(pg.final or pg.url, pg.title, total, best[0], best[1], bool(to_target)))
    rep.opportunities.sort(key=lambda o: -o.mentions)
    return rep


# ---------- Site audit ----------

@dataclass
class PageStats:
    url: str
    status: int
    title: str = ""
    depth: int | None = None
    inbound_pages: int = 0
    inbound_content: int = 0
    outbound_internal: int = 0
    issues: list[str] = field(default_factory=list)


@dataclass
class LinkIssue:
    kind: str      # broken, redirected, nofollow
    page: str
    link: str
    anchor: str
    detail: str


def audit(pages: list[Page], home: str, statuses: dict[str, int] | None = None,
          aliases: dict[str, str] | None = None, min_inbound: int = 2) -> tuple[list[PageStats], list[LinkIssue]]:
    """Inbound link counts, orphans, click depth and link problems for crawled pages.

    statuses maps an exact link URL to the first HTTP status it returned (3xx means it
    redirects); aliases maps a requested URL to where it ended up.
    """
    statuses = statuses or {}
    aliases = aliases or {}
    ok = [p for p in pages if not p.error and p.status < 400]
    by_key = {url_key(p.final or p.url): p for p in ok}
    inbound: dict[str, set[str]] = {k: set() for k in by_key}
    inbound_c: dict[str, set[str]] = {k: set() for k in by_key}
    graph: dict[str, set[str]] = {k: set() for k in by_key}
    issues: list[LinkIssue] = []
    stats: dict[str, PageStats] = {}

    for p in ok:
        src = url_key(p.final or p.url)
        seen_issue = set()
        internal = 0
        for ln in p.links:
            if not same_site(ln.href, home):
                continue
            internal += 1
            dst = url_key(aliases.get(ln.href, ln.href))
            if dst in by_key and dst != src:
                inbound[dst].add(src)
                graph[src].add(dst)
                if ln.in_content:
                    inbound_c[dst].add(src)
            st = statuses.get(ln.href)
            if (ln.href, "s") in seen_issue:
                continue
            if st is not None and st >= 400 or st == 0:
                issues.append(LinkIssue("broken", p.final or p.url, ln.href, ln.text,
                                        f"HTTP {st}" if st else "no response"))
                seen_issue.add((ln.href, "s"))
            elif st is not None and 300 <= st < 400:
                issues.append(LinkIssue("redirected", p.final or p.url, ln.href, ln.text,
                                        f"HTTP {st} to {aliases.get(ln.href, '?')}"))
                seen_issue.add((ln.href, "s"))
            # Links back to the same page (comment "Reply" links, ?replytocom=) are not real nofollow problems.
            self_link = urlsplit(ln.href).path.rstrip("/") == urlsplit(p.final or p.url).path.rstrip("/")
            if "nofollow" in ln.rel.split() and not self_link and (ln.href, "n") not in seen_issue:
                issues.append(LinkIssue("nofollow", p.final or p.url, ln.href, ln.text, "internal link with rel=nofollow"))
                seen_issue.add((ln.href, "n"))
        stats[src] = PageStats(p.final or p.url, p.status, p.title, outbound_internal=internal)

    # Click depth from the homepage.
    hkey = url_key(aliases.get(home, home))
    if hkey in graph:
        stats[hkey].depth = 0
        q = deque([hkey])
        while q:
            cur = q.popleft()
            for nxt in graph[cur]:
                if stats[nxt].depth is None:
                    stats[nxt].depth = stats[cur].depth + 1
                    q.append(nxt)

    for k, s in stats.items():
        s.inbound_pages = len(inbound[k])
        s.inbound_content = len(inbound_c[k])
        if k == hkey:
            continue
        if s.inbound_pages == 0:
            s.issues.append("orphan: no internal links from crawled pages")
        elif s.inbound_content < min_inbound:
            s.issues.append(f"few contextual links: {s.inbound_content} from page content")
        if s.depth is None and s.inbound_pages:
            s.issues.append("not reachable from the homepage")
        elif s.depth is not None and s.depth > 3:
            s.issues.append(f"deep: {s.depth} clicks from the homepage")
        if by_key[k].noindex:
            s.issues.append("noindex")
    for p in pages:
        if p.error or p.status >= 400:
            stats[url_key(p.url)] = PageStats(p.url, p.status, issues=[p.error or f"HTTP {p.status}"])
    return sorted(stats.values(), key=lambda s: (s.inbound_pages, s.url)), issues


# ---------- Fetching ----------

def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"})
    return s


def fetch_page(url: str, session: requests.Session, timeout: float = 15.0) -> Page:
    try:
        r = session.get(url, timeout=timeout, allow_redirects=True)
    except requests.RequestException as e:
        return Page(url=url, error=f"request failed: {e.__class__.__name__}")
    final = clean_url(r.url) or url
    ctype = r.headers.get("content-type", "")
    if r.status_code < 400 and "html" not in ctype.lower():
        return Page(url=url, status=r.status_code, final=final, error=f"not HTML ({ctype.split(';')[0] or 'no type'})")
    page = parse_page(r.text, final) if r.status_code < 400 else Page(url=final)
    page.url = url
    page.final = final
    page.status = r.history[0].status_code if r.history else r.status_code
    page.redirected = bool(r.history)
    if "noindex" in r.headers.get("x-robots-tag", "").lower():
        page.noindex = True
    return page


def check_link(url: str, session: requests.Session, timeout: float = 10.0) -> tuple[int, str]:
    """First-hop status of a link and, for a redirect, where it points."""
    try:
        r = session.head(url, timeout=timeout, allow_redirects=False)
        if r.status_code in (403, 405, 501):
            r = session.get(url, timeout=timeout, allow_redirects=False, stream=True)
            r.close()
    except requests.RequestException:
        return 0, ""
    loc = r.headers.get("location", "")
    return r.status_code, (clean_url(loc, url) or "") if loc else ""


def sitemap_urls(site: str, session: requests.Session, timeout: float = 15.0, limit: int = 5000) -> list[str]:
    """Page URLs from the site's sitemaps (robots.txt Sitemap: lines, then common paths)."""
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(site))
    candidates = []
    try:
        r = session.get(origin + "/robots.txt", timeout=timeout)
        if r.status_code == 200:
            candidates += [ln.split(":", 1)[1].strip() for ln in r.text.splitlines()
                           if ln.lower().startswith("sitemap:")]
    except requests.RequestException:
        pass
    candidates += [origin + "/sitemap.xml", origin + "/sitemap_index.xml", origin + "/wp-sitemap.xml"]
    seen: set[str] = set()
    for sm in candidates:
        urls = _read_sitemap(sm, session, timeout, seen, limit)
        if urls:
            return [u for u in dict.fromkeys(urls) if same_site(u, site)][:limit]
    return []


def _read_sitemap(url: str, session, timeout, seen: set, limit: int, depth: int = 0) -> list[str]:
    if url in seen or depth > 2:
        return []
    seen.add(url)
    try:
        r = session.get(url, timeout=timeout)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.content)
    except (requests.RequestException, ET.ParseError):
        return []
    locs = [el.text.strip() for el in root.iter() if el.tag.endswith("loc") and el.text]
    if root.tag.endswith("sitemapindex"):
        out: list[str] = []
        for loc in locs:
            out += _read_sitemap(loc, session, timeout, seen, limit, depth + 1)
            if len(out) >= limit:
                break
        return out
    return [u for u in (clean_url(x) for x in locs) if u]


@dataclass
class Crawl:
    home: str
    pages: list[Page]
    statuses: dict[str, int]
    aliases: dict[str, str]
    source: str


def crawl(site: str, session: requests.Session | None = None, max_pages: int = 500, follow: bool = False,
          workers: int = 4, timeout: float = 15.0, check_links: bool = True, check_limit: int = 1000) -> Crawl:
    session = session or new_session()
    home = clean_url(site if "://" in site else "https://" + site) or site
    home = clean_url("/", home) or home
    start = [] if follow else sitemap_urls(home, session, timeout, max_pages)
    source = "sitemap" if start else "links"
    pages: list[Page] = []
    statuses: dict[str, int] = {}
    aliases: dict[str, str] = {}
    done: set[str] = set()

    def record(pg: Page) -> None:
        pages.append(pg)
        statuses[pg.url] = pg.status if not pg.error or pg.status else 0
        if pg.final and pg.final != pg.url:
            aliases[pg.url] = pg.final
            statuses.setdefault(pg.final, 200 if pg.status < 400 else pg.status)
        done.update({url_key(pg.url), url_key(pg.final or pg.url)})

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        if start:
            queue = list(dict.fromkeys([home] + start))[:max_pages]
            for pg in pool.map(lambda u: fetch_page(u, session, timeout), queue):
                record(pg)
        else:
            frontier = deque([home])
            queued = {url_key(home)}
            while frontier and len(pages) < max_pages:
                batch = [frontier.popleft() for _ in range(min(len(frontier), workers * 2, max_pages - len(pages)))]
                for pg in pool.map(lambda u: fetch_page(u, session, timeout), batch):
                    record(pg)
                    for ln in pg.links:
                        k = url_key(ln.href)
                        if (same_site(ln.href, home) and k not in queued and not NON_PAGE_EXT.search(urlsplit(ln.href).path)
                                and "nofollow" not in ln.rel.split()):
                            queued.add(k)
                            frontier.append(ln.href)

        if check_links:
            todo = []
            for pg in pages:
                for ln in pg.links:
                    if same_site(ln.href, home) and ln.href not in statuses and ln.href not in todo:
                        todo.append(ln.href)
            for href, (st, loc) in zip(todo[:check_limit],
                                       pool.map(lambda u: check_link(u, session, timeout), todo[:check_limit])):
                statuses[href] = st
                if loc:
                    aliases[href] = loc
    return Crawl(home, pages, statuses, aliases, source)


# ---------- Output ----------

def print_audit(c: Crawl, stats: list[PageStats], issues: list[LinkIssue], fh=sys.stdout) -> None:
    ok = [s for s in stats if s.status and s.status < 400]
    print(f"\n{c.home}  ({len(c.pages)} pages from {'the sitemap' if c.source == 'sitemap' else 'following links'})", file=fh)
    orphans = [s for s in ok if any(i.startswith("orphan") for i in s.issues)]
    weak = [s for s in ok if any(i.startswith("few contextual") for i in s.issues)]
    broken = [i for i in issues if i.kind == "broken"]
    redir = [i for i in issues if i.kind == "redirected"]
    nof = [i for i in issues if i.kind == "nofollow"]
    print(f"  Orphan pages: {len(orphans)}   Few contextual links: {len(weak)}   "
          f"Broken links: {len(broken)}   Redirected links: {len(redir)}   Nofollow internal: {len(nof)}", file=fh)
    for title, rows in (("Orphan pages (no internal links point here)", orphans),
                        ("Pages with few links from other pages' content", weak)):
        if rows:
            print(f"\n  {title}", file=fh)
            for s in rows[:50]:
                print(f"    {s.inbound_content:>3} in content / {s.inbound_pages:>3} pages  {s.url}", file=fh)
    for title, rows in (("Broken internal links", broken), ("Internal links that redirect (link to the final URL instead)", redir),
                        ("Nofollow internal links", nof)):
        if rows:
            print(f"\n  {title}", file=fh)
            for i in rows[:50]:
                print(f"    {i.link}  ({i.detail})  on {i.page}  anchor: {i.anchor or '-'}", file=fh)
    bad = [s for s in stats if not s.status or s.status >= 400]
    if bad:
        print("\n  Pages that could not be crawled", file=fh)
        for s in bad[:50]:
            print(f"    {s.url}  {'; '.join(s.issues)}", file=fh)


def print_target(rep: TargetReport, fh=sys.stdout) -> None:
    print(f"\nTarget: {rep.target}   topic: {', '.join(rep.phrases)}", file=fh)
    print(f"  Already linking: {len(rep.linking)} pages   Link opportunities: {len(rep.opportunities)} pages", file=fh)
    for o in rep.opportunities[:100]:
        nav = "; linked from the menu or footer only" if o.nav_link else ""
        print(f"\n  + {o.page}  ({o.mentions} mention{'s' if o.mentions != 1 else ''}{nav})", file=fh)
        print(f"    {o.snippet}", file=fh)
    if rep.linking:
        print("\n  Already linking", file=fh)
        for page, anchor in rep.linking[:100]:
            print(f"    {page}  anchor: {anchor}", file=fh)


def write_audit_csv(stats, issues, fh) -> None:
    w = csv.writer(fh)
    w.writerow(["type", "page", "status", "depth", "inbound_pages", "inbound_content", "outbound_internal", "link", "anchor", "detail"])
    for s in stats:
        w.writerow(["page", s.url, s.status, "" if s.depth is None else s.depth, s.inbound_pages, s.inbound_content,
                    s.outbound_internal, "", "", "; ".join(s.issues)])
    for i in issues:
        w.writerow([i.kind, i.page, "", "", "", "", "", i.link, i.anchor, i.detail])


def write_targets_csv(reports: list[TargetReport], fh) -> None:
    w = csv.writer(fh)
    w.writerow(["target", "topic", "page", "status", "mentions", "anchor_or_snippet"])
    for r in reports:
        for o in r.opportunities:
            w.writerow([r.target, o.phrase, o.page, "opportunity", o.mentions, o.snippet])
        for page, anchor in r.linking:
            w.writerow([r.target, "; ".join(r.phrases), page, "linking", "", anchor])


def read_targets(path: str) -> list[tuple[str, list[str]]]:
    """CSV or text file: target URL, then one or more topics (extra columns or separated by |)."""
    out = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.reader(fh):
            if not row or not row[0].strip() or row[0].startswith("#") or row[0].strip().lower() == "target":
                continue
            phrases = [p.strip() for cell in row[1:] for p in cell.split("|") if p.strip()]
            out.append((row[0].strip(), phrases))
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Find internal link opportunities, orphan pages and broken internal links.")
    p.add_argument("site", help="site to crawl, e.g. https://example.com/")
    p.add_argument("--target", help="page you want more internal links to")
    p.add_argument("-k", "--keyword", action="append", default=[], help="topic phrase for --target (repeatable)")
    p.add_argument("--targets", help="CSV of target,topic[|topic...] rows for many targets at once")
    p.add_argument("-o", "--output", help="save results as .csv or .json")
    p.add_argument("--max-pages", type=int, default=500)
    p.add_argument("--crawl", action="store_true", help="follow links from the homepage instead of reading the sitemap")
    p.add_argument("--min-inbound", type=int, default=2, help="flag pages with fewer contextual links than this (default 2)")
    p.add_argument("--no-link-check", action="store_true", help="skip status checks of linked URLs")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--timeout", type=float, default=15.0)
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)

    targets: list[tuple[str, list[str]]] = []
    if args.target:
        if not args.keyword:
            p.error("--target needs at least one --keyword")
        targets.append((args.target, args.keyword))
    if args.targets:
        targets += read_targets(args.targets)
    for t, phrases in targets:
        if not phrases:
            p.error(f"no topic given for {t}")

    out = sys.stdout if not args.output else sys.stderr
    print(f"Crawling {args.site} (up to {args.max_pages} pages)...", file=sys.stderr)
    c = crawl(args.site, max_pages=args.max_pages, follow=args.crawl, workers=args.workers,
              timeout=args.timeout, check_links=not args.no_link_check)
    if not c.pages:
        print("No pages could be crawled.", file=sys.stderr)
        return 2

    if targets:
        reports = [find_opportunities(c.pages, clean_url(t, c.home) or t, ph, c.aliases) for t, ph in targets]
        for r in reports:
            print_target(r, out)
        if args.output:
            with open(args.output, "w", newline="", encoding="utf-8") as fh:
                if args.output.lower().endswith(".json"):
                    json.dump([{"target": r.target, "topics": r.phrases,
                                "linking": [{"page": a, "anchor": b} for a, b in r.linking],
                                "opportunities": [o.__dict__ for o in r.opportunities]} for r in reports], fh, indent=2)
                else:
                    write_targets_csv(reports, fh)
            print(f"\nSaved to {args.output}", file=sys.stderr)
        return 0

    stats, issues = audit(c.pages, c.home, c.statuses, c.aliases, args.min_inbound)
    print_audit(c, stats, issues, out)
    if args.output:
        with open(args.output, "w", newline="", encoding="utf-8") as fh:
            if args.output.lower().endswith(".json"):
                json.dump({"site": c.home, "source": c.source, "pages": [s.__dict__ for s in stats],
                           "link_issues": [i.__dict__ for i in issues]}, fh, indent=2)
            else:
                write_audit_csv(stats, issues, fh)
        print(f"\nSaved to {args.output}", file=sys.stderr)
    return 1 if any(i.kind == "broken" for i in issues) else 0


if __name__ == "__main__":
    sys.exit(main())
