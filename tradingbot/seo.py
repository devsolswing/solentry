"""Public SEO for solentry.fun — meta, structured data, robots/sitemap.

Google can only see the public pages: the app behind login is
invisible to search, so these pages carry the whole public story —
what SolEntry is (/about) and the official $GATE (/gate).

Every claim here must be true. No earnings promises, no invented
user counts, no fake numbers: the copycat pages (solentry.live,
solentry.vercel.app) promise daily returns to lure deposits; we do
not. The $GATE mint below is the real mainnet mint (creator innett
on pump.fun) — the public pages always state it, even on devnet,
because the devnet mint is only a test artifact.
"""

from __future__ import annotations

from .gate_fuel import GATE_MINT_MAINNET, bundles, pumpfun_url

SITE_URL = "https://solentry.fun"
SITE_NAME = "SolEntry"
OG_IMAGE_URL = SITE_URL + "/static/fox-gold-480.jpg"

# The official $GATE — mainnet, creator innett on pump.fun.
# Never the devnet mint, never an env var: the public pages state
# the one real $GATE.
GATE_MINT = GATE_MINT_MAINNET
GATE_PUMPFUN_URL = pumpfun_url(GATE_MINT)
GATE_DEXSCREENER_URL = (
    "https://dexscreener.com/solana/"
    "4mpqPNppaNJBHcMF8TiHVEJ9Wh5of6vUYm3vzfgPgGv5"
)
GATE_SOLSCAN_URL = "https://solscan.io/token/" + GATE_MINT
FACEBOOK_PAGE_URL = "https://www.facebook.com/61596316600708"
# The public 'SolEntry Trading Tool' Facebook page (the numeric id
# in post URLs). The page id 1440294789175979 is the connector's
# Page ID, not the public URL.
X_PAGE_URL = "https://x.com/SolEntryDev"

# The site description — James's own words, picked 2026-12-02
# (option 3). One string, used verbatim for every public page's
# meta description, og:description, twitter:description and the
# JSON-LD descriptions, so Google lists the site the same way
# everywhere. The /about and /gate page BODIES keep their own
# copy (bots, $GATE mint, packages, keywords) — only the
# description slots carry this sentence.
SITE_DESCRIPTION = (
    "SolEntry — automated Solana trading bots for pump.fun coins. "
    "Silent trading, paper and real modes, powered by $GATE fuel."
)
ABOUT_DESCRIPTION = SITE_DESCRIPTION
ABOUT_TITLE = "SolEntry — Solana pump.fun Trading Tool"
GATE_DESCRIPTION = SITE_DESCRIPTION
GATE_TITLE = "$GATE Solana Coin — SolEntry's Fuel Token"
LOGIN_DESCRIPTION = SITE_DESCRIPTION
LOGIN_TITLE = "SolEntry — Log In | Solana pump.fun Trading Tool"
SIGNUP_DESCRIPTION = SITE_DESCRIPTION
SIGNUP_TITLE = "SolEntry — Create Account | Solana pump.fun Trading"

# Sitemap: public pages only, with their canonical URLs. "/" is
# NOT listed — it 302-redirects to /login, and a sitemap must list
# canonical URLs only. Lastmod is the date these pages were built.
SITEMAP_LASTMOD = "2026-11-27"
SITEMAP_PAGES = (
    ("/about", "monthly", "1.0"),
    ("/gate", "monthly", "0.9"),
    ("/login", "monthly", "0.8"),
    ("/signup", "monthly", "0.7"),
)

# App areas search must never index: the wallet, bots, coins,
# settings, logs, trenches and the API are all behind login.
ROBOTS_DISALLOW = (
    "/wallet", "/bots", "/coins", "/settings", "/logs", "/trenches",
    "/pnl", "/api/", "/donate", "/gate/buy", "/logout",
)
ROBOTS_ALLOW = ("/about", "/gate", "/login", "/signup")


def canonical_url(path: str) -> str:
    """Absolute canonical URL for a public path."""
    return SITE_URL + path


def organization_json_ld() -> dict:
    return {
        "@type": "Organization",
        "name": SITE_NAME,
        "url": SITE_URL,
        "logo": OG_IMAGE_URL,
        "description": SITE_DESCRIPTION,
        "address": {"@type": "PostalAddress", "addressCountry": "CA"},
        "sameAs": [GATE_PUMPFUN_URL, GATE_DEXSCREENER_URL,
                   FACEBOOK_PAGE_URL, X_PAGE_URL],
    }


def website_json_ld() -> dict:
    return {
        "@type": "WebSite",
        "name": SITE_NAME,
        "url": SITE_URL,
        "inLanguage": "en-CA",
    }


def software_app_json_ld() -> dict:
    return {
        "@type": "SoftwareApplication",
        "name": SITE_NAME,
        "applicationCategory": "FinanceApplication",
        "operatingSystem": "Web",
        "url": SITE_URL,
        "description": ABOUT_DESCRIPTION,
        "author": {"@type": "Organization", "name": SITE_NAME,
                   "url": SITE_URL},
    }


def site_json_ld() -> dict:
    """Organization + WebSite: the site-wide graph for public pages."""
    return {"@context": "https://schema.org",
            "@graph": [organization_json_ld(), website_json_ld()]}


def about_json_ld() -> dict:
    """The /about graph: site-wide plus the app itself."""
    return {"@context": "https://schema.org",
            "@graph": [organization_json_ld(), website_json_ld(),
                       software_app_json_ld()]}


def gate_json_ld() -> dict:
    """The /gate graph: site-wide plus the $GATE page itself."""
    webpage = {
        "@type": "WebPage",
        "name": "$GATE Solana Coin — SolEntry's Fuel Token",
        "url": SITE_URL + "/gate",
        "description": GATE_DESCRIPTION,
        # The phrases people search for this coin, as page keywords
        # (schema.org CreativeWork.keywords) — the same phrases the
        # page copy uses in plain sentences.
        "keywords": ("$GATE Solana, Solana coin GATE, memecoin GATE, "
                     "$GATE Solana coin, SolEntry"),
        "about": {"@type": "Thing", "name": "$GATE",
                  "identifier": GATE_MINT},
    }
    return {"@context": "https://schema.org",
            "@graph": [organization_json_ld(), website_json_ld(),
                       webpage]}


def defaults(path: str, logged_in: bool) -> dict:
    """Template SEO vars for every page.

    Logged-in pages get noindex + no JSON-LD: the app behind login
    is not for search. Logged-out pages get the site defaults, which
    public routes override with page_seo().
    """
    return {
        "seo_title": SITE_NAME,
        "seo_description": SITE_DESCRIPTION,
        "seo_canonical": canonical_url(path),
        "seo_og_image": OG_IMAGE_URL,
        "seo_json_ld": None if logged_in else site_json_ld(),
        "seo_robots": "noindex, nofollow" if logged_in else None,
    }


def page_seo(page: str) -> dict:
    """Template SEO vars for one public page."""
    pages = {
        "about": {
            "seo_title": ABOUT_TITLE,
            "seo_description": ABOUT_DESCRIPTION,
            "seo_canonical": canonical_url("/about"),
            "seo_og_image": OG_IMAGE_URL,
            "seo_json_ld": about_json_ld(),
            "seo_robots": None,
        },
        "gate": {
            "seo_title": GATE_TITLE,
            "seo_description": GATE_DESCRIPTION,
            "seo_canonical": canonical_url("/gate"),
            "seo_og_image": OG_IMAGE_URL,
            "seo_json_ld": gate_json_ld(),
            "seo_robots": None,
            # The page body needs the mint + links, not just the meta.
            "gate_mint": GATE_MINT,
            "gate_pumpfun_url": GATE_PUMPFUN_URL,
            "gate_dexscreener_url": GATE_DEXSCREENER_URL,
            "gate_solscan_url": GATE_SOLSCAN_URL,
            "gate_bundles": bundles(),
        },
        "login": {
            "seo_title": LOGIN_TITLE,
            "seo_description": LOGIN_DESCRIPTION,
            "seo_canonical": canonical_url("/login"),
            "seo_og_image": OG_IMAGE_URL,
            "seo_json_ld": site_json_ld(),
            "seo_robots": None,
        },
        "signup": {
            "seo_title": SIGNUP_TITLE,
            "seo_description": SIGNUP_DESCRIPTION,
            "seo_canonical": canonical_url("/signup"),
            "seo_og_image": OG_IMAGE_URL,
            "seo_json_ld": site_json_ld(),
            "seo_robots": None,
        },
    }
    return pages[page]


def robots_txt() -> str:
    """robots.txt: public pages open, app areas closed, sitemap."""
    lines = ["User-agent: *"]
    for path in ROBOTS_ALLOW:
        lines.append(f"Allow: {path}")
    for path in ROBOTS_DISALLOW:
        lines.append(f"Disallow: {path}")
    lines.append(f"Sitemap: {SITE_URL}/sitemap.xml")
    return "\n".join(lines) + "\n"


def sitemap_xml() -> str:
    """sitemap.xml: public pages only, canonical URLs."""
    from xml.sax.saxutils import escape

    urls = []
    for path, changefreq, priority in SITEMAP_PAGES:
        urls.append(
            "  <url>\n"
            f"    <loc>{escape(SITE_URL + path)}</loc>\n"
            f"    <lastmod>{SITEMAP_LASTMOD}</lastmod>\n"
            f"    <changefreq>{changefreq}</changefreq>\n"
            f"    <priority>{priority}</priority>\n"
            "  </url>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(urls)
        + "\n</urlset>\n"
    )
