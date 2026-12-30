"""Single ordinary browser, no authentication or challenge bypass."""
from dataclasses import dataclass
import time
from urllib.parse import quote, urlsplit
from .geo import parse_place, place_key, zoom_for

CATEGORY_SELECTOR = 'button[jsaction*="pane.rating.category"]'

@dataclass
class Place:
    name: str
    latitude: float
    longitude: float
    url: str = ""
    address: str = ""
    phone: str = ""
    rating: str = ""
    source_id: str = ""
    category: str = ""

class CollectionPaused(Exception):
    pass

def sample(lat, lng, size, keyword):
    return [Place(f"Demo mosque {round(lat,5)}, {round(lng,5)}", lat, lng, source_id=f"demo:{lat:.7f},{lng:.7f}", category="Mosque")]

class GoogleCollector:
    def __init__(self, profile, executable=None):
        self.profile, self.executable = profile, executable
        self.pw = self.context = self.page = None
    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        try:
            self.context = self.pw.chromium.launch_persistent_context(str(self.profile), headless=False, timeout=30000, locale="en-US", viewport={"width":1280,"height":900}, **({"executable_path":self.executable} if self.executable else {}))
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
            self.page.set_default_timeout(8000)
            return self
        except Exception:
            self.pw.stop()
            raise
    def __exit__(self,*_):
        if self.context: self.context.close()
        if self.pw: self.pw.stop()

    def check(self, page, control):
        control()
        url = page.url.lower()
        if "consent.google." in url:
            deadline = time.monotonic()+90
            while "consent.google." in page.url.lower() and time.monotonic()<deadline:
                control()
                time.sleep(.5)
            if "consent.google." in page.url.lower():
                raise CollectionPaused("Google consent screen was not completed. Review it yourself and resume if appropriate.")
        url = page.url.lower()
        if "/sorry/" in url or "recaptcha" in url:
            raise CollectionPaused("Google has restricted this session. Collection stopped; no challenge bypass is attempted.")
        if page.locator('iframe[src*="recaptcha"], #captcha-form').count():
            raise CollectionPaused("A verification challenge appeared. Collection stopped.")

    @staticmethod
    def info(page, selector):
        try:
            locator = page.locator(selector).first
            if locator.count():
                return (locator.get_attribute("aria-label", timeout=1200) or locator.inner_text(timeout=1200)).strip()
        except Exception:
            pass
        return ""

    def navigate(self, page, url, control, timeout):
        control(force=True)
        response = page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        if response and response.status in {401, 403, 429}:
            raise CollectionPaused("Google restricted this request. Collection paused.")
        self.check(page, control)

    def read_listing(self, page, control, url="", name=""):
        self.check(page, control)
        try:
            page.locator(CATEGORY_SELECTOR).first.wait_for(timeout=5000)
        except Exception:
            pass
        self.check(page, control)
        page_coords = parse_place(page.url)
        coords = page_coords or parse_place(url)
        title = self.info(page, "h1") or name
        if not coords or not title:
            return None
        return Place(
            title, *coords, page.url if page_coords else url,
            address=self.info(page, 'button[data-item-id="address"]'),
            phone=self.info(page, 'button[data-item-id^="phone:"]'),
            rating=self.info(page, '[role="img"][aria-label*="stars"]'),
            source_id=place_key(page.url) or place_key(url),
            category=self.info(page, CATEGORY_SELECTOR),
        )

    def details(self, url, name, control):
        detail = self.context.new_page()
        try:
            self.navigate(detail, url, control, 30000)
            return self.read_listing(detail, control, url, name)
        finally:
            detail.close()

    def collect(self, lat, lng, size, keyword, control):
        url = f"https://www.google.com/maps/search/{quote(keyword, safe='')}/@{lat:.7f},{lng:.7f},{zoom_for(size,lat)}z"
        self.navigate(self.page, url, control, 35000)
        feed = self.page.locator('[role="feed"]').first
        cards = self.page.locator('a[href*="/maps/place/"]')
        no_results = False
        for _ in range(40):
            self.check(self.page,control)
            if feed.count() or cards.count() or ("/maps/place/" in self.page.url and self.page.locator("h1").count()): break
            if self.page.get_by_text("No results found", exact=False).count() or self.page.get_by_text("Google Maps can't find",exact=False).count():
                no_results = True
                break
            time.sleep(.5)
        if no_results: return []
        if "/maps/place/" in self.page.url and not feed.count():
            place = self.read_listing(self.page, control)
            if place:
                return [place]
        if not cards.count() and not feed.count():
            raise CollectionPaused("Could not recognize Google Maps results. Google may have changed its page or blocked access.")
        found = {}
        stable = 0
        for _ in range(65):
            self.check(self.page,control)
            items = cards.evaluate_all("""els => els.map(a=>({url:a.href,name:a.getAttribute('aria-label')||a.innerText||''}))""")
            before = len(found)
            for row in items:
                u = row["url"]
                parsed = urlsplit(u)
                if parsed.scheme == "https" and parsed.hostname in {"www.google.com","maps.google.com"}:
                    name = row["name"].strip()
                    if u not in found or name: found[u]=name
            stable = stable+1 if before == len(found) else 0
            if not feed.count() or stable >= 4: break
            feed.evaluate("(el)=>el.scrollTo(0,el.scrollHeight)")
            time.sleep(1.1)
        results = []
        for u, name in found.items():
            control()
            p = self.details(u,name,control)
            if p: results.append(p)
        if found and not results:
            raise CollectionPaused("Listings were found, but no reliable place coordinates could be extracted. The page format may have changed.")
        return results
