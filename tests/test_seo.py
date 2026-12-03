"""Public SEO pages for solentry.fun (2026-11-27).

Google can only see the public pages, so /about and /gate carry the
public story and /robots.txt + /sitemap.xml point at them. The login
page gets title/meta too. Logged-in pages carry noindex and no
JSON-LD. No fake claims anywhere: no earnings promises, no invented
user counts — the copycat pages promise daily returns; we do not.
"""

import json
import pathlib
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET

from helpers import make_client, signup

from tradingbot.seo import SITE_DESCRIPTION

# James's site description, picked 2026-12-02 (option 3). Verbatim,
# everywhere: every public page's meta description, og:description
# and twitter:description, and the JSON-LD descriptions.
SITE_DESC = ("SolEntry — automated Solana trading bots for pump.fun "
             "coins. Silent trading, paper and real modes, powered "
             "by $GATE fuel.")
META_DESC_TAG = ('<meta name="description" content="' + SITE_DESC + '">')
OG_DESC_TAG = ('<meta property="og:description" content="' + SITE_DESC + '">')

GATE_MINT = "3Tb3C76pfUrdTsbQZfwQv53acSq11shAnUQxGLiRpump"
OLD_LANDING_COPY = ("Trade with a bot", "Your call.", "Paper Trading",
                    "Real SOL Trading", "Open your wallet")
TEMPLATES = pathlib.Path(__file__).resolve().parent.parent / "tradingbot" / "templates"


def _ld_json(html):
    m = re.search(r'<script type="application/ld\+json">(.*?)</script>',
                  html, re.S)
    assert m, "no JSON-LD script on page"
    return json.loads(m.group(1))


def _graph_types(ld):
    return [node.get("@type") for node in ld.get("@graph", [])]


class SeoBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        _, self.client = make_client(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _get(self, path):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200, path)
        return resp.get_data(as_text=True)


class TestAboutPage(SeoBase):
    def test_about_renders_with_seo_meta(self):
        html = self._get("/about")
        self.assertIn(
            "<title>SolEntry — Solana pump.fun Trading Tool</title>",
            html)
        self.assertIn(META_DESC_TAG, html)
        self.assertIn(OG_DESC_TAG, html)
        self.assertIn(
            '<link rel="canonical" href="https://solentry.fun/about">',
            html)
        self.assertIn(
            '<meta property="og:title" content="SolEntry — Solana '
            'pump.fun Trading Tool">', html)
        self.assertIn(
            '<meta property="og:image" content="https://solentry.fun/'
            'static/fox-gold-480.jpg">', html)

    def test_about_has_the_public_story(self):
        html = self._get("/about")
        self.assertIn("Still on the $GATE?", html)
        self.assertIn("Solana", html)
        self.assertIn("pump.fun", html)
        self.assertIn("Canada", html)
        for bot in ("Clyde", "Scanner", "Trenches", "Gnat",
                    "Pit Sweeper", "Middy"):
            self.assertIn(bot, html)
        self.assertIn("$GATE", html)
        self.assertIn("/gate", html)
        self.assertIn("Log in", html)
        self.assertIn("Create an account", html)

    def test_about_states_the_beta_plainly(self):
        html = self._get("/about")
        self.assertIn("still in beta", html)
        self.assertIn("not close to the final product", html)
        self.assertIn("$150 Android phone", html)

    def test_about_json_ld_names_the_org_and_the_app(self):
        ld = _ld_json(self._get("/about"))
        types = _graph_types(ld)
        self.assertIn("Organization", types)
        self.assertIn("WebSite", types)
        self.assertIn("SoftwareApplication", types)
        org = [n for n in ld["@graph"]
               if n.get("@type") == "Organization"][0]
        self.assertEqual(org["url"], "https://solentry.fun")
        self.assertEqual(org["address"]["addressCountry"], "CA")

    def test_about_has_no_old_landing_copy(self):
        html = self._get("/about")
        for phrase in OLD_LANDING_COPY:
            self.assertNotIn(phrase, html)

    def test_about_template_has_no_old_landing_copy(self):
        src = (TEMPLATES / "about.html").read_text(encoding="utf-8")
        for phrase in OLD_LANDING_COPY:
            self.assertNotIn(phrase, src)


class TestFoldIns2026_11_27(SeoBase):
    """The six fold-ins of 2026-11-27: social links, footer fix,
    memecoin-tool keywords, audit trust section, trust framing,
    real-SOL proof. All James's orders; all honest wording only."""

    def test_social_links_visible_and_in_same_as(self):
        html = self._get("/about")
        self.assertIn("https://x.com/SolEntryDev", html)
        self.assertIn("https://www.facebook.com/61596316600708", html)
        ld = _ld_json(html)
        org = [n for n in ld["@graph"]
               if n.get("@type") == "Organization"][0]
        self.assertIn("https://x.com/SolEntryDev", org["sameAs"])
        self.assertIn("https://www.facebook.com/61596316600708",
                      org["sameAs"])
        # The old profile.php URL (from the page id) is not used.
        self.assertNotIn("profile.php", html)
        self.assertNotIn("profile.php", json.dumps(ld))

    def test_about_targets_memecoin_tool_phrases(self):
        html = self._get("/about")
        for phrase in (
                "Solana memecoin tool",
                "Solana memecoin bots",
                "Solana memecoin trading bot",
                "pump.fun trading bot",
                "Solana automated trading tool",
                "automated memecoin trading tool"):
            self.assertIn(phrase, html)

    def test_about_trust_framing_and_no_invented_counts(self):
        html = self._get("/about")
        self.assertIn("built for trust", html)
        self.assertIn("tested and trusted", html)
        self.assertIn("built to be the top Solana memecoin trading "
                      "tool", html)
        # Zero outside users exist — no invented user count, ever.
        self.assertNotIn("Trusted by millions", html)
        self.assertNotIn("millions of users", html)

    def test_about_security_section_states_the_audit_honestly(self):
        html = self._get("/about")
        self.assertIn("code-audited on 2026-11-27", html)
        self.assertIn("wallet encryption", html)
        self.assertIn("never being logged or shown", html)
        self.assertIn("no hardcoded secrets", html)
        self.assertIn("found the app clean", html)
        self.assertIn("not an independent third-party security audit",
                      html)
        # Real-SOL proof: plain words, no figures.
        self.assertIn("Tested with real SOL by the builder", html)
        self.assertIn("trades checked on-chain, numbers line up", html)
        self.assertNotIn("win rate", html)

    def test_footer_states_the_export_rule_and_social_links(self):
        # The login page suppresses the footer block; /about renders
        # the base footer for logged-out visitors.
        html = self._get("/about")
        self.assertIn("Your app wallet's private key is encrypted on "
                      "this server", html)
        self.assertIn("You can export it yourself from Settings after "
                      "entering your password", html)
        self.assertIn("it is never shown to anyone else", html)
        self.assertNotIn("never leaves this server", html)
        self.assertIn("https://x.com/SolEntryDev", html)
        self.assertIn("https://www.facebook.com/61596316600708", html)

    def test_no_false_key_claim_anywhere_public(self):
        html = self._get("/about")
        self.assertNotIn("never leaves the server", html)
        self.assertNotIn("never leaves this server", html)


class TestGatePage(SeoBase):
    def test_gate_renders_with_seo_meta(self):
        html = self._get("/gate")
        # Jinja autoescapes the apostrophe in "SolEntry's" to &#39;.
        self.assertIn(
            "<title>$GATE Solana Coin — SolEntry&#39;s Fuel Token</title>",
            html)
        self.assertIn(META_DESC_TAG, html)
        self.assertIn(OG_DESC_TAG, html)
        self.assertIn(
            '<link rel="canonical" href="https://solentry.fun/gate">',
            html)

    def test_gate_states_the_official_mint(self):
        html = self._get("/gate")
        self.assertIn(GATE_MINT, html)
        self.assertIn("1,000,000,000", html)
        self.assertIn("innett", html)
        self.assertIn("https://pump.fun/coin/" + GATE_MINT, html)
        self.assertIn("https://dexscreener.com/solana/", html)
        self.assertIn("https://solscan.io/token/" + GATE_MINT, html)

    def test_gate_states_the_packages(self):
        html = self._get("/gate")
        self.assertIn("1M $GATE", html)
        self.assertIn("100 trades", html)
        self.assertIn("550 trades", html)
        # The bundle loop renders the raw int (1450), no comma.
        self.assertIn("1450 trades", html)

    def test_gate_targets_the_search_phrases_naturally(self):
        html = self._get("/gate")
        # "$GATE Solana" — title + "official home for $GATE on Solana".
        self.assertIn("$GATE Solana", html)
        # "Solana coin GATE" — "The Solana coin $GATE is ...".
        self.assertIn("Solana coin $GATE", html)
        # "memecoin GATE" — "As a Solana memecoin, $GATE trades ...".
        self.assertIn("Solana memecoin, $GATE", html)
        # "$GATE Solana coin" — title.
        self.assertIn("$GATE Solana Coin", html)

    def test_gate_json_ld_carries_the_keywords(self):
        ld = _ld_json(self._get("/gate"))
        types = _graph_types(ld)
        self.assertIn("Organization", types)
        self.assertIn("WebPage", types)
        page = [n for n in ld["@graph"]
                if n.get("@type") == "WebPage"][0]
        self.assertEqual(page["url"], "https://solentry.fun/gate")
        self.assertEqual(page["about"]["identifier"], GATE_MINT)
        for phrase in ("$GATE Solana", "Solana coin GATE",
                       "memecoin GATE", "$GATE Solana coin"):
            self.assertIn(phrase, page["keywords"])

    def test_gate_has_no_old_landing_copy(self):
        html = self._get("/gate")
        for phrase in OLD_LANDING_COPY:
            self.assertNotIn(phrase, html)


class TestLoginSignupSeo(SeoBase):
    def test_login_page_has_title_and_meta(self):
        html = self._get("/login")
        self.assertIn(
            "<title>SolEntry — Log In | Solana pump.fun Trading "
            "Tool</title>", html)
        self.assertIn(META_DESC_TAG, html)
        self.assertIn(OG_DESC_TAG, html)
        self.assertIn(
            '<link rel="canonical" href="https://solentry.fun/login">',
            html)
        ld = _ld_json(html)
        self.assertIn("Organization", _graph_types(ld))

    def test_signup_page_has_title_and_meta(self):
        html = self._get("/signup")
        self.assertIn(
            "<title>Create Account — SolEntry</title>", html)
        self.assertIn(META_DESC_TAG, html)
        self.assertIn(OG_DESC_TAG, html)
        self.assertIn(
            '<link rel="canonical" href="https://solentry.fun/signup">',
            html)


class TestSiteDescription2026_12_02(SeoBase):
    """James's site description (picked 2026-12-02, option 3).

    One sentence, verbatim, on every public page: the meta
    description, og:description and the JSON-LD descriptions. The
    /about and /gate page BODIES keep their own copy — only the
    description slots carry this sentence.
    """

    def test_constant_is_james_exact_string(self):
        from tradingbot import seo
        self.assertEqual(SITE_DESCRIPTION, SITE_DESC)
        for name in ("ABOUT_DESCRIPTION", "GATE_DESCRIPTION",
                     "LOGIN_DESCRIPTION", "SIGNUP_DESCRIPTION"):
            self.assertEqual(getattr(seo, name), SITE_DESC, name)

    def test_every_public_page_carries_the_description(self):
        # /login is the page Google lists for solentry.fun itself
        # (the root 302-redirects there), so it must carry it too.
        for path in ("/about", "/gate", "/login", "/signup"):
            html = self._get(path)
            self.assertIn(META_DESC_TAG, html, path)
            self.assertIn(OG_DESC_TAG, html, path)

    def test_json_ld_descriptions_carry_it(self):
        for path in ("/about", "/gate", "/login"):
            ld = _ld_json(self._get(path))
            descs = [n.get("description") for n in ld["@graph"]
                     if n.get("description")]
            self.assertTrue(descs, path)
            for desc in descs:
                self.assertEqual(desc, SITE_DESC, path)


class TestRobotsAndSitemap(SeoBase):
    def test_robots_txt(self):
        resp = self.client.get("/robots.txt")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.content_type.startswith("text/plain"))
        body = resp.get_data(as_text=True)
        self.assertIn("Sitemap: https://solentry.fun/sitemap.xml", body)
        self.assertIn("Allow: /about", body)
        self.assertIn("Allow: /gate", body)
        for blocked in ("/wallet", "/bots", "/coins", "/settings",
                        "/api/"):
            self.assertIn(f"Disallow: {blocked}", body)

    def test_sitemap_xml(self):
        resp = self.client.get("/sitemap.xml")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.content_type.startswith("application/xml"))
        body = resp.get_data(as_text=True)
        root = ET.fromstring(body)
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        locs = [el.text for el in root.findall("s:url/s:loc", ns)]
        for path in ("/about", "/gate", "/login", "/signup"):
            self.assertIn("https://solentry.fun" + path, locs)
        for loc in locs:
            self.assertNotIn("/wallet", loc)
            self.assertNotIn("/api/", loc)


class TestLoggedInPagesHiddenFromSearch(SeoBase):
    def test_wallet_carries_noindex_and_no_json_ld(self):
        signup(self.client, "seouser")
        html = self._get("/wallet")
        self.assertIn('<meta name="robots" content="noindex, nofollow">',
                      html)
        self.assertNotIn("application/ld+json", html)

    def test_root_still_redirects_to_login_logged_out(self):
        resp = self.client.get("/", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])


if __name__ == "__main__":
    unittest.main()
