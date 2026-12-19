"""Tests for internal_links. Run with:  python -m unittest -v"""
import io
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import internal_links as il


def page(body, title="T", head=""):
    return f"<html><head><title>{title}</title>{head}</head><body>{body}</body></html>"


NAV = '<nav><a href="/">Home</a><a href="/services/">Services</a></nav>'
SITE = {
    "/": page(NAV + "<main><h1>Welcome</h1><p>We help with <a href='/blog/a/'>technical SEO</a>.</p>"
              "<a href='/blog/b'>Post B</a></main>", "Home"),
    "/services/": page(NAV + "<main><p>Our services include redirect audits.</p></main>", "Services"),
    "/blog/a/": page(NAV + "<main><p>Redirect chains slow crawling. Fix redirect chains first.</p>"
                     "<a href='/missing/'>old link</a> <a href='/old/'>moved</a></main>", "Post A"),
    "/blog/b/": page(NAV + "<main><p>Internal links help. See <a href='/services/'>our services</a>.</p>"
                     "<a href='/blog/a/' rel='nofollow'>A</a></main>", "Post B"),
    "/orphan/": page(NAV + "<main><p>Nobody links here, but it talks about redirect chains.</p></main>", "Orphan"),
}
REDIRECTS = {"/old/": "/services/", "/blog/b": "/blog/b/"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, head_only=False):
        path = self.path.split("?")[0]
        if path in REDIRECTS:
            self.send_response(301)
            self.send_header("Location", REDIRECTS[path])
            self.end_headers()
            return
        if path == "/sitemap.xml":
            base = f"http://127.0.0.1:{self.server.server_port}"
            body = ("<?xml version='1.0'?><urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>"
                    + "".join(f"<url><loc>{base}{p}</loc></url>" for p in ("/", "/services/", "/blog/a/", "/blog/b/", "/orphan/"))
                    + "</urlset>").encode()
            ctype = "application/xml"
        elif path in SITE:
            body, ctype = SITE[path].encode(), "text/html; charset=utf-8"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def do_GET(self):
        self._send()

    def do_HEAD(self):
        self._send(True)


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()


class UrlTests(unittest.TestCase):
    def test_clean_url(self):
        self.assertEqual(il.clean_url("HTTPS://Example.com:443/a#x"), "https://example.com/a")
        self.assertEqual(il.clean_url("../b?q=1", "https://example.com/x/y/"), "https://example.com/x/b?q=1")
        self.assertIsNone(il.clean_url("mailto:a@b.c"))
        self.assertIsNone(il.clean_url("javascript:void(0)"))

    def test_url_key_ignores_www_scheme_slash(self):
        self.assertEqual(il.url_key("http://www.example.com/a/"), il.url_key("https://example.com/a"))
        self.assertNotEqual(il.url_key("https://example.com/a?x=1"), il.url_key("https://example.com/a"))
        self.assertTrue(il.same_site("https://www.example.com/", "http://example.com/x"))


class ParseTests(unittest.TestCase):
    def test_main_content_and_link_location(self):
        p = il.parse_page(SITE["/"], "https://example.com/")
        self.assertEqual(p.title, "Home")
        self.assertIn("We help with technical SEO.", p.text)
        self.assertNotIn("Services", p.text)  # nav text is not content
        where = {ln.href: ln.in_content for ln in p.links}
        self.assertFalse(where["https://example.com/services/"])
        self.assertTrue(where["https://example.com/blog/a/"])

    def test_without_main_uses_body_minus_chrome(self):
        html = page("<header>Top menu</header><div><p>Body text <a href='/x'>x</a></p></div><footer><a href='/f'>f</a></footer>")
        p = il.parse_page(html, "https://example.com/")
        self.assertEqual(p.text, "Body text x")
        self.assertEqual([ln.in_content for ln in p.links], [True, False])

    def test_role_main_and_skipped_tags(self):
        html = page("<nav>Menu</nav><div role='main'><p>Real <b>text</b></p><script>var x='no';</script></div>"
                    "<div>after</div>")
        p = il.parse_page(html, "https://example.com/")
        self.assertEqual(p.text, "Real text")

    def test_meta_canonical_noindex_and_image_alt(self):
        html = page("<main><a href='/z'><img src='i.png' alt='Zed guide'></a></main>",
                    head="<meta name='robots' content='noindex,follow'><link rel='canonical' href='/c/'>")
        p = il.parse_page(html, "https://example.com/a")
        self.assertTrue(p.noindex)
        self.assertEqual(p.canonical, "https://example.com/c/")
        self.assertEqual(p.links[0].text, "Zed guide")

    def test_fragment_links_are_ignored(self):
        p = il.parse_page(page("<main><a href='#top'>top</a><a href='tel:1'>t</a></main>"), "https://example.com/")
        self.assertEqual(p.links, [])


class MatchTests(unittest.TestCase):
    def test_whole_words_case_and_spacing(self):
        t = "Redirect  chains matter. redirect chainsaw is not a match. REDIRECT CHAINS."
        self.assertEqual(len(il.find_mentions(t, "redirect chains")), 2)
        self.assertEqual(il.find_mentions("SEO-friendly", "seo"), [(0, 3)])
        self.assertEqual(il.find_mentions("anything", "  "), [])

    def test_special_characters_are_literal(self):
        self.assertEqual(len(il.find_mentions("Learn C++ and C#.", "c++")), 1)

    def test_snippet_marks_match(self):
        text = "word " * 40 + "redirect chains" + " word" * 40
        s, e = il.find_mentions(text, "redirect chains")[0]
        snip = il.snippet(text, s, e)
        self.assertIn("[redirect chains]", snip)
        self.assertTrue(snip.startswith("…") and snip.endswith("…"))
        self.assertEqual(il.snippet("a b", 0, 1), "[a] b")


class OpportunityTests(unittest.TestCase):
    def test_find_opportunities(self):
        base = "https://example.com"
        pages = [il.parse_page(SITE[p], base + p) for p in SITE]
        for pg, path in zip(pages, SITE):
            pg.final = base + path
        rep = il.find_opportunities(pages, base + "/blog/a/", ["redirect chains", "redirects"])
        linking = [p for p, _ in rep.linking]
        self.assertIn(base + "/", linking)          # links with "technical SEO"
        self.assertIn(base + "/blog/b/", linking)   # nofollow link still counts as a link
        opp = [o.page for o in rep.opportunities]
        self.assertEqual(opp, [base + "/orphan/"])  # target page itself is skipped
        self.assertIn("[redirect chains]", rep.opportunities[0].snippet)

    def test_menu_link_does_not_count(self):
        base = "https://example.com"
        p = il.parse_page(SITE["/services/"], base + "/services/")
        p.final = p.url
        p.text += " Read about redirect chains."
        rep = il.find_opportunities([p], base + "/", ["redirect chains"])
        self.assertEqual(rep.linking, [])
        self.assertTrue(rep.opportunities[0].nav_link)

    def test_alias_counts_redirected_link(self):
        p = il.parse_page(page("<main><p>pricing <a href='/old'>x</a></p></main>"), "https://example.com/")
        p.final = p.url
        rep = il.find_opportunities([p], "https://example.com/new/", ["pricing"], {"https://example.com/old": "https://example.com/new/"})
        self.assertEqual(len(rep.linking), 1)
        self.assertEqual(rep.opportunities, [])


class CrawlTests(Server):
    def test_sitemap_crawl_and_audit(self):
        c = il.crawl(self.base + "/", workers=2, timeout=5)
        self.assertEqual(c.source, "sitemap")
        self.assertEqual(len(c.pages), 5)
        stats, issues = il.audit(c.pages, c.home, c.statuses, c.aliases)
        by = {s.url.replace(self.base, ""): s for s in stats}
        self.assertIn("orphan: no internal links from crawled pages", by["/orphan/"].issues)
        self.assertEqual(by["/"].depth, 0)
        self.assertEqual(by["/blog/b/"].depth, 1)
        self.assertEqual(by["/services/"].inbound_pages, 4)
        self.assertEqual(by["/services/"].inbound_content, 2)  # /blog/b/ and /old/ on /blog/a/
        kinds = {(i.kind, i.link.replace(self.base, "")) for i in issues}
        self.assertIn(("broken", "/missing/"), kinds)
        self.assertIn(("redirected", "/old/"), kinds)
        self.assertIn(("redirected", "/blog/b"), kinds)
        self.assertIn(("nofollow", "/blog/a/"), kinds)
        # /old/ redirects to /services/, so it counts as a link to services.
        self.assertTrue(any(i.detail.endswith("/services/") for i in issues if i.link.endswith("/old/")))

    def test_follow_links_crawl(self):
        c = il.crawl(self.base + "/", follow=True, workers=2, timeout=5, check_links=False)
        self.assertEqual(c.source, "links")
        urls = {(p.final or p.url).replace(self.base, "") for p in c.pages if not p.error and p.status < 400}
        self.assertEqual(urls, {"/", "/services/", "/blog/a/", "/blog/b/"})  # orphan is not found by links

    def test_cli_targets_csv(self):
        out = io.StringIO()
        import contextlib
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tfile = os.path.join(d, "t.csv")
            with open(tfile, "w", encoding="utf-8") as fh:
                fh.write(f"target,topic\n{self.base}/services/,redirect audits|redirect chains\n")
            res = os.path.join(d, "r.csv")
            with contextlib.redirect_stderr(out):
                code = il.main([self.base + "/", "--targets", tfile, "-o", res, "--workers", "2"])
            self.assertEqual(code, 0)
            with open(res, encoding="utf-8") as fh:
                rows = fh.read()
        self.assertIn("/orphan/,opportunity,1,", rows)
        self.assertIn("/blog/a/,linking,,moved", rows)       # via /old/, which redirects to the target
        self.assertIn("/blog/b/,linking,,our services", rows)
        self.assertNotIn(f"{self.base}/,linking", rows)  # the home page links only from its menu


if __name__ == "__main__":
    unittest.main()
