# Internal Link Finder

**A free Python script that finds internal linking opportunities: pages on your site that mention a topic but don't link to the page you want to rank for it.** It also audits your whole site's internal links: orphan pages, pages with few contextual links, broken and redirected internal links, nofollow internal links and click depth.

**Try it in your browser first:** [Internal Link Finder on baqarrizvi.net](https://baqarrizvi.net/tools/internal-link-finder/)

```
$ python internal_links.py https://example.com/ --target https://example.com/pricing/ -k "pricing" -k "plans"

Target: https://example.com/pricing/   topic: pricing, plans
  Already linking: 3 pages   Link opportunities: 5 pages

  + https://example.com/blog/how-to-choose-a-plan/  (4 mentions)
    …compare what each tier includes before you pick one. Our [pricing] is per seat, so a team of five…

  + https://example.com/features/  (2 mentions; linked from the menu or footer only)
    …every feature is included in all [plans], with no add-ons…
```

## Why internal links matter

- **Search engines find and understand pages through links.** Google says it uses links to find new pages and as a signal of relevance, and recommends descriptive anchor text. A page with no internal links (an orphan) may only be found through your sitemap, and gets no context from the rest of your site.
- **Contextual links carry more meaning than menus.** A link inside a paragraph about the topic tells a search engine what the target page is about. A menu or footer link is on every page and says much less. That is why this script only counts links in the page's main content as "already linking".
- **AI search reads the same pages.** AI assistants that browse the web, and search features such as Google's AI Overviews, find supporting pages through crawling. Clear internal links from related articles help those systems reach, and understand, the page you want cited.
- **Redirected and broken internal links waste crawling.** Every internal link that goes through a redirect costs an extra request; broken links lead nowhere. Both are easy to fix once you have the list.

## What it does

**1. Link opportunities for a target page** (`--target` and `--keyword`)

- Reads every page from your sitemap (or follows links with `--crawl`).
- Takes each page's main content: `<main>` (or `role="main"`) when there is one, else `<article>`, else the body without `<nav>`, `<header>`, `<footer>` and `<aside>`.
- Finds whole-word, case-insensitive mentions of your topic phrases.
- Lists pages that mention the topic but have no contextual link to the target, with the sentence where a link would fit, most mentions first.
- Lists pages that already link, with the anchor text they use. A link through a redirect still counts.

**2. Site audit** (no `--target`)

| Check | What it means |
|---|---|
| Orphan pages | In your sitemap, but no crawled page links to them |
| Few contextual links | Fewer than 2 other pages link to them from their content (`--min-inbound` to change) |
| Broken internal links | Links to pages that return 4xx, 5xx or no response |
| Redirected internal links | Links that go through a 3xx redirect: link to the final URL instead |
| Nofollow internal links | `rel="nofollow"` on links to your own pages (links back to the same page, such as comment reply links, are ignored) |
| Click depth | Clicks from the homepage; pages more than 3 clicks deep, or not reachable from the homepage, are flagged |
| noindex | Pages that ask not to be indexed, so you can decide if they should get links |

## Install

Python 3.10 or newer.

```bash
git clone https://github.com/syedbaqarrizvi/internal-link-finder.git
cd internal-link-finder
pip install -r requirements.txt
```

## Usage

```bash
# Audit the whole site from its sitemap
python internal_links.py https://example.com/

# Save the audit as CSV (one row per page, plus one row per link problem) or JSON
python internal_links.py https://example.com/ -o links-audit.csv

# Link opportunities for one page (repeat -k for more topic phrases)
python internal_links.py https://example.com/ --target https://example.com/pricing/ -k "pricing" -k "price plans"

# Many targets at once from a CSV: target,topic|topic|topic
python internal_links.py https://example.com/ --targets targets.example.csv -o opportunities.csv

# No sitemap? Follow links from the homepage instead
python internal_links.py https://example.com/ --crawl --max-pages 300
```

| Option | Default | |
|---|---|---|
| `--target`, `-k/--keyword` | | Page to find links for, and its topic phrases |
| `--targets` | | CSV of `target,topic|topic` rows |
| `-o/--output` | | Save as `.csv` or `.json` |
| `--max-pages` | 500 | Pages to crawl |
| `--crawl` | off | Follow links instead of reading the sitemap. Pages found only through links show you what is reachable; orphans only show up in sitemap mode |
| `--min-inbound` | 2 | Flag pages with fewer contextual links than this |
| `--no-link-check` | off | Skip the status check of linked URLs that were not crawled |
| `--workers` | 4 | Parallel requests. Keep it low on small servers |

The script exits with code 1 when the audit finds broken internal links, so you can use it in CI.

## How it decides

- **Same site:** `www.` and non-`www.` hosts, and `http` and `https`, count as the same site. A trailing slash and the `#fragment` are ignored when matching a link to a page.
- **Sitemaps:** `Sitemap:` lines in robots.txt first, then `/sitemap.xml`, `/sitemap_index.xml` and `/wp-sitemap.xml`. Sitemap indexes are followed.
- **Topic matching:** whole words only, so "SEO" matches "SEO-friendly" but "chain" does not match "chainsaw". Several spaces or line breaks between words still match.
- **What it does not do:** it does not run JavaScript, so links added only by scripts are not seen. It does not judge whether a mention is a good place for a link: read the sentence and decide.

## Run the tests

```bash
python -m unittest -v
```

The tests start a small local web server, so no internet connection is needed.

## More free tools

- [Redirect Chain Checker](https://github.com/syedbaqarrizvi/redirect-chain-mapper)
- [Schema Markup Checker](https://github.com/syedbaqarrizvi/schema-markup-checker)
- [AI Crawler Checker](https://github.com/syedbaqarrizvi/ai-crawler-checker)
- All tools: [baqarrizvi.net/tools](https://baqarrizvi.net/tools/)

## License

MIT. Built by [Baqar Rizvi](https://baqarrizvi.net/), technical SEO and GEO consultant.
