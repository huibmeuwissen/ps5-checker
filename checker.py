"""PS5-voorraadchecker.

Kijkt bij Coolblue en Alternate of er een nieuwe
PS5 te koop is (verkocht door de winkel zelf) en stuurt een pushmelding via ntfy.

Draait via GitHub Actions (zie .github/workflows/ps5.yml). Lokaal testen:
    pip install -r requirements.txt
    NTFY_TOPIC=... python checker.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------- instellingen

MAX_PRICE = float(os.environ.get("MAX_PRICE", "850"))
PRICE_DROP = float(os.environ.get("PRICE_DROP", "50"))  # melding bij prijsdaling van minstens dit bedrag
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
STATE_FILE = Path(os.environ.get("STATE_FILE", "state/state.json"))
TZ = ZoneInfo("Europe/Amsterdam")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
}

# Vaste productpagina's (aangevuld met wat op de overzichtspagina's gevonden wordt).
COOLBLUE_PRODUCTS = [
    "https://www.coolblue.nl/product/941836/playstation-5-slim-digital-edition.html",
    "https://www.coolblue.nl/product/941835/playstation-5-slim-disc-edition.html",
    "https://www.coolblue.nl/product/942411/playstation-5-slim-digital-edition-bluebuilt-oplaadstation.html",
    "https://www.coolblue.nl/product/963048/playstation-5-slim-digital-edition-covers-zwart.html",
    "https://www.coolblue.nl/product/963050/playstation-5-slim-digital-edition-covers-zwart-oplaadstation.html",
    "https://www.coolblue.nl/product/952848/playstation-5-slim-disc-edition-oplaadstation.html",
    "https://www.coolblue.nl/product/948334/playstation-5-slim-digital-edition-extra-controller-wit.html",
    "https://www.coolblue.nl/product/948539/playstation-5-slim-digital-edition-extra-controller-wit-bluebuilt-oplaadstation.html",
]
COOLBLUE_LISTING = "https://www.coolblue.nl/consoles/playstation5"

BOL_PRODUCTS = [
    "https://www.bol.com/nl/nl/p/sony-playstation-5-bia-y/9300000166374057/",
    "https://www.bol.com/nl/nl/p/playstation-5-videogameconsole-disc-edition-slim-2-dualsense-draadloze-controllers-1tb/9300000169743291/",
]

MEDIAMARKT_PRODUCTS = [
    "https://www.mediamarkt.nl/nl/product/_sony-playstation-5-console-slim-2-dualsense-controllers-qware-ps5-gamingset-bundel-1803212.html",
    "https://www.mediamarkt.nl/nl/product/_sony-playstationr5-digital-edition-825-gb-bundel-met-twee-dualsenser-draadloze-controllers-825-gb-1891649.html",
    "https://www.mediamarkt.nl/nl/product/_playstation-bundel-ps5-disc-edition-1tb-qware-ps5-gaming-starterkit-1916328.html",
]
MEDIAMARKT_LISTING = "https://www.mediamarkt.nl/nl/category/playstation-5-consoles-1134.html"

GALAXUS_PRODUCTS = [
    "https://www.galaxus.nl/nl/s1/product/sony-playstation-5-slim-digitale-editie-spelcomputer-39726222",
    "https://www.galaxus.nl/nl/s1/product/sony-playstation-5-slim-disc-edition-spelcomputer-39726201",
]

ALTERNATE_LISTING = "https://www.alternate.nl/listing.xhtml?q=playstation+5+console&s=price_asc"
AMAZON_SEARCH = "https://www.amazon.nl/s?k=playstation+5+slim+console"


# ---------------------------------------------------------------- datamodel

@dataclass
class Item:
    shop: str
    name: str
    url: str
    price: float | None = None
    online: bool = False          # online bestelbaar, verkocht door de winkel zelf
    pickup_stores: int = 0        # aantal winkels waar je hem kunt ophalen
    seller: str = ""
    note: str = ""

    @property
    def key(self) -> str:
        return f"{self.shop}|{self.url}"

    @property
    def interesting(self) -> bool:
        if not (self.online or self.pickup_stores > 0):
            return False
        return self.price is None or self.price <= MAX_PRICE


@dataclass
class ShopResult:
    shop: str
    ok: bool
    items: list[Item] = field(default_factory=list)
    error: str = ""


# ---------------------------------------------------------------- hulpfuncties

session = requests.Session()
session.headers.update(HEADERS)


def fetch(url: str) -> str:
    time.sleep(random.uniform(0.5, 1.5))
    try:
        r = session.get(url, timeout=25)
    except requests.RequestException as e:
        raise RuntimeError(f"niet bereikbaar ({type(e).__name__})") from None
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    text = r.text
    low = text.lower()
    if any(s in low for s in ("captcha", "ben je een mens", "are you a human",
                              "attention required", "access denied")) and len(text) < 60000:
        raise RuntimeError("geblokkeerd (botcontrole)")
    return text


def parse_price(s: str | None) -> float | None:
    if not s:
        return None
    if re.fullmatch(r"\s*\d+(\.\d{1,2})?\s*", s):  # bv. "1406.50" uit JSON-LD
        return float(s)
    s = s.strip().replace("€", "").replace("EUR", "").strip()
    m = re.search(r"(\d{1,3}(?:[.\s]\d{3})*|\d+)(?:[,.](\d{2}|-|–))?", s)
    if not m:
        return None
    whole = re.sub(r"[.\s]", "", m.group(1))
    cents = m.group(2) if m.group(2) and m.group(2).isdigit() else "0"
    try:
        return float(f"{whole}.{cents}")
    except ValueError:
        return None


def jsonld_offers(soup: BeautifulSoup) -> list[dict]:
    """Haal schema.org Product-offers uit de pagina (de meeste winkels hebben die)."""
    offers = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, dict):
                if "@graph" in d:
                    stack.extend(d["@graph"])
                t = d.get("@type")
                if t == "Product" or (isinstance(t, list) and "Product" in t):
                    o = d.get("offers")
                    if isinstance(o, dict):
                        o = [o.get("offers", o)] if o.get("@type") != "AggregateOffer" else (o.get("offers") or [o])
                    for off in (o or []):
                        if isinstance(off, dict):
                            off = dict(off)
                            off["_name"] = d.get("name", "")
                            offers.append(off)
            elif isinstance(d, list):
                stack.extend(d)
    return offers


def in_stock(availability: str | None) -> bool | None:
    if not availability:
        return None
    a = availability.lower()
    if "instock" in a or "limitedavailability" in a or "onlineonly" in a:
        return True
    if "outofstock" in a or "soldout" in a or "discontinued" in a or "preorder" in a \
            or "backorder" in a or "instoreonly" in a:
        return False
    return None


def page_text(soup: BeautifulSoup) -> str:
    main = soup.find("main") or soup.body or soup
    return re.sub(r"\s+", " ", main.get_text(" "))


# ---------------------------------------------------------------- winkels

def check_coolblue() -> ShopResult:
    res = ShopResult("Coolblue", ok=True)
    urls = list(COOLBLUE_PRODUCTS)
    try:
        listing = fetch(COOLBLUE_LISTING)
        for m in re.finditer(r'href="(/product/\d+/playstation-5-slim[^"]+?\.html)"', listing):
            u = "https://www.coolblue.nl" + m.group(1)
            if u not in urls:
                urls.append(u)
    except Exception as e:  # lijst is optioneel
        res.error = f"overzicht: {e}"
    errors = 0
    for url in urls[:20]:
        try:
            soup = BeautifulSoup(fetch(url), "html.parser")
        except Exception as e:
            errors += 1
            res.error = str(e)
            continue
        txt = page_text(soup)
        h1 = soup.find("h1")
        name = h1.get_text(" ", strip=True) if h1 else url.rsplit("/", 1)[-1]
        it = Item("Coolblue", name, url)
        offers = jsonld_offers(soup)
        stock = in_stock(offers[0].get("availability")) if offers else None
        if True:
            # De verkoopprijs staat direct vóór de voorraadstatus, bv. "804,- Uitverkocht".
            m = re.search(r"(\d[\d.]*),-\s+(?:Voordelige Tweedekans|Uitverkocht|Tijdelijk uitverkocht|"
                          r"Niet op voorraad|Op voorraad|Morgen|Nog wel op te halen)", txt)
            it.price = parse_price(m.group(1) + ",00") if m else None
        if it.price is None and offers:
            it.price = parse_price(str(offers[0].get("price", "")))
        m = re.search(r"op te halen in (\d+) winkel", txt, re.I)
        if m:
            it.pickup_stores = int(m.group(1))
        sold_out = bool(re.search(r"\b(Uitverkocht|Niet op voorraad|Tijdelijk uitverkocht)\b", txt))
        if stock is True and not sold_out:
            it.online = True
        elif stock is None and not sold_out and re.search(r"In mijn winkelwagen", txt):
            it.online = True
        res.items.append(it)
    if errors and errors == len(urls[:20]):
        res.ok = False
    return res


def check_bol() -> ShopResult:
    res = ShopResult("bol", ok=True)
    errors = 0
    for url in BOL_PRODUCTS:
        try:
            soup = BeautifulSoup(fetch(url), "html.parser")
        except Exception as e:
            errors += 1
            res.error = str(e)
            continue
        txt = page_text(soup)
        h1 = soup.find("h1")
        name = h1.get_text(" ", strip=True) if h1 else "PS5 (bol)"
        it = Item("bol", name, url)
        m = re.search(r"Verkoop door\s+(?:Verkoop door\s+)?([^\s]+(?:\s[A-Z][\w-]*)?)", txt)
        it.seller = m.group(1).strip() if m else ""
        m = re.search(r"De prijs van dit product is ([\d.]+) euro(?: en (\d+) cent)?", txt)
        if m:
            it.price = float(m.group(1).replace(".", "")) + (int(m.group(2)) / 100 if m.group(2) else 0)
        offers = jsonld_offers(soup)
        stock = in_stock(offers[0].get("availability")) if offers else None
        not_available = bool(re.search(r"Niet leverbaar|Levertijd tijdelijk onbekend|Tijdelijk uitverkocht", txt.split("Kies je model")[-1][:300]))
        sold_by_bol = it.seller.lower().startswith("bol")
        if sold_by_bol and (stock is True or (stock is None and "In winkelwagen" in txt)) and not not_available:
            it.online = True
        elif not sold_by_bol and it.seller:
            it.note = f"externe verkoper: {it.seller}"
        res.items.append(it)
    if errors == len(BOL_PRODUCTS):
        res.ok = False
    return res


def check_mediamarkt() -> ShopResult:
    res = ShopResult("MediaMarkt", ok=True)
    errors = 0
    for url in MEDIAMARKT_PRODUCTS:
        try:
            html = fetch(url)
        except Exception as e:
            errors += 1
            res.error = str(e)
            continue
        soup = BeautifulSoup(html, "html.parser")
        txt = page_text(soup)
        h1 = soup.find("h1")
        name = h1.get_text(" ", strip=True) if h1 else "PS5 (MediaMarkt)"
        it = Item("MediaMarkt", name, url)
        offers = jsonld_offers(soup)
        if offers:
            it.price = parse_price(str(offers[0].get("price", "")))
            seller = offers[0].get("seller") or {}
            it.seller = seller.get("name", "") if isinstance(seller, dict) else str(seller)
            stock = in_stock(offers[0].get("availability"))
        else:
            stock = None
        m = re.search(r"Verkoop en verzending door (\S+(?: \S+)?)", txt)
        if m:
            it.seller = m.group(1)
        external = bool(it.seller) and "mediamarkt" not in it.seller.lower()
        blocked = bool(re.search(r"geen bezorging mogelijk|binnenkort weer beschikbaar", txt, re.I))
        if not external and not blocked and (stock is True or "Online op voorraad" in txt):
            it.online = True
        if external:
            it.note = f"externe verkoper: {it.seller}"
        res.items.append(it)
    if errors == len(MEDIAMARKT_PRODUCTS):
        res.ok = False
    return res


def check_galaxus() -> ShopResult:
    res = ShopResult("Galaxus", ok=True)
    errors = 0
    for url in GALAXUS_PRODUCTS:
        try:
            soup = BeautifulSoup(fetch(url), "html.parser")
        except Exception as e:
            errors += 1
            res.error = str(e)
            continue
        txt = page_text(soup)
        h1 = soup.find("h1")
        name = h1.get_text(" ", strip=True) if h1 else "PS5 (Galaxus)"
        it = Item("Galaxus", name, url)
        offers = jsonld_offers(soup)
        stock = in_stock(offers[0].get("availability")) if offers else None
        if offers:
            it.price = parse_price(str(offers[0].get("price", "")))
        if it.price is None:
            m = re.search(r"EUR\s?([\d.]+,(?:\d{2}|–|-))", txt)
            it.price = parse_price(m.group(1)) if m else None
        backorder = bool(re.search(r"niet op voorraad|Levering tussen|bij leverancier|besteld", txt, re.I))
        it.online = stock is True and not backorder
        if backorder and re.search(r"Levering tussen[^.]{0,40}", txt):
            it.note = re.search(r"Levering tussen[^.]{0,40}", txt).group(0)
        res.items.append(it)
    if errors == len(GALAXUS_PRODUCTS):
        res.ok = False
    return res


def check_alternate() -> ShopResult:
    res = ShopResult("Alternate", ok=True)
    try:
        soup = BeautifulSoup(fetch(ALTERNATE_LISTING), "html.parser")
    except Exception as e:
        return ShopResult("Alternate", ok=False, error=str(e))
    for box in soup.select(".productBox"):
        t = re.sub(r"\s+", " ", box.get_text(" "))
        if not re.search(r"PlayStation 5 (Slim|Pro|Digital)", t, re.I) or "console" not in t.lower():
            continue
        name_m = re.search(r"Sony[^€]{0,90}?(?=Harde schijf|\(|game console)", t)
        name = name_m.group(0).strip() if name_m else "PS5 (Alternate)"
        href = box.get("href") or (box.find("a") or {}).get("href", "")
        url = href if href.startswith("http") else "https://www.alternate.nl" + href
        it = Item("Alternate", name, url or ALTERNATE_LISTING)
        pm = re.search(r"€\s?([\d.]+,\d{2})", t)
        it.price = parse_price(pm.group(1)) if pm else None
        it.online = bool(re.search(r"\bOp voorraad\b", t)) and "Niet op voorraad" not in t
        res.items.append(it)
    return res


def check_amazon() -> ShopResult:
    """Best effort: Amazon blokkeert scripts vaak. Meldt alleen als er bij een
    PS5-console een 'aanbevolen aanbod' (koopknop) is onder de maximumprijs."""
    res = ShopResult("Amazon.nl", ok=True)
    try:
        soup = BeautifulSoup(fetch(AMAZON_SEARCH), "html.parser")
    except Exception as e:
        return ShopResult("Amazon.nl", ok=False, error=str(e))
    for r in soup.select('[data-component-type="s-search-result"]'):
        t = re.sub(r"\s+", " ", r.get_text(" "))
        head = t[:140]
        if not re.search(r"PlayStation.?5|PS5", head) or "console" not in head.lower():
            continue
        if re.search(r"skin|cover|stand|oplaad|tas|koel|hoes|fan|mount|faceplate|drive|ventilator|wand", head, re.I):
            continue
        a = r.select_one('a[href*="/dp/"]')
        url = "https://www.amazon.nl" + a["href"].split("/ref")[0] if a else AMAZON_SEARCH
        it = Item("Amazon.nl", head[:70], url)
        price_el = r.select_one(".a-price .a-offscreen")
        it.price = parse_price(price_el.get_text()) if price_el else None
        featured = "Geen aanbevolen aanbod" not in t and price_el is not None
        it.online = featured
        it.note = "controleer zelf of Amazon de verkoper is"
        res.items.append(it)
    return res


# bol, MediaMarkt en Amazon blokkeren scripts (HTTP 403/503); die worden daarom niet
# gecontroleerd. Gebruik daarvoor de voorraadmeldingen in hun eigen apps.
SHOPS = [check_coolblue, check_alternate]  # Galaxus blokkeert scripts (HTTP 403)


# ---------------------------------------------------------------- melden

def notify(title: str, message: str, url: str | None = None, priority: str = "default",
           tags: str = "video_game", dry_run: bool = False) -> None:
    if dry_run or not NTFY_TOPIC:
        print(f"[MELDING{' (dry-run)' if dry_run else ''}] {title}\n{message}\n{url or ''}\n")
        return
    headers = {"Title": title.encode("utf-8"), "Priority": priority, "Tags": tags}
    if url:
        headers["Click"] = url
    requests.post(f"{NTFY_SERVER}/{NTFY_TOPIC}", data=message.encode("utf-8"),
                  headers=headers, timeout=20)


def fmt_price(p: float | None) -> str:
    return "prijs onbekend" if p is None else f"€{p:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def describe(it: Item) -> str:
    where = "online te bestellen" if it.online else f"op te halen in {it.pickup_stores} winkel(s)"
    extra = f" ({it.note})" if it.note else ""
    return f"{it.shop}: {it.name} – {fmt_price(it.price)} – {where}{extra}"


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {"available": {}, "fail_streak": {}, "last_summary": ""}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="geen meldingen versturen, alleen printen")
    ap.add_argument("--summary", action="store_true", help="altijd een statusoverzicht sturen")
    args = ap.parse_args()

    now = datetime.now(TZ)
    state = load_state()
    results: list[ShopResult] = []
    for fn in SHOPS:
        try:
            results.append(fn())
        except Exception as e:  # een kapotte winkel mag de rest niet stoppen
            results.append(ShopResult(fn.__name__.replace("check_", ""), ok=False, error=repr(e)))

    found: dict[str, Item] = {}
    for r in results:
        print(f"== {r.shop}: {'ok' if r.ok else 'FOUT'} {r.error}")
        for it in r.items:
            print("   ", describe(it) if (it.online or it.pickup_stores) else
                  f"{it.name} – {fmt_price(it.price)} – niet beschikbaar{(' (' + it.note + ')') if it.note else ''}")
            if it.interesting:
                found[it.key] = it

    # 1) Nieuwe voorraad -> meteen hoge-prioriteit melding
    previously = state.get("available", {})
    new = [it for k, it in found.items() if k not in previously]
    for it in new:
        notify(f"PS5 beschikbaar bij {it.shop}!", describe(it) +
               "\nSnel zijn: voorraad is vaak binnen minuten op.",
               url=it.url, priority="urgent", tags="rotating_light,video_game", dry_run=args.dry_run)
    # Nog steeds beschikbaar na 20 minuten? Eén herinnering.
    for k, it in found.items():
        prev = previously.get(k)
        if prev and not prev.get("_reminded"):
            first = datetime.fromisoformat(prev.get("_since", now.isoformat()))
            if (now - first).total_seconds() >= 20 * 60:
                notify(f"Nog steeds: PS5 bij {it.shop}", describe(it), url=it.url,
                       priority="high", tags="bell", dry_run=args.dry_run)
                prev["_reminded"] = True
    # Prijs van een beschikbare PS5 flink gezakt (>= PRICE_DROP)? Melden.
    for k, it in found.items():
        prev = previously.get(k)
        if not prev or it.price is None:
            continue
        ref = prev.get("_notified_price", prev.get("price"))
        if ref is not None and it.price <= ref - PRICE_DROP:
            notify(f"Prijsdaling: PS5 bij {it.shop}",
                   f"{it.name} nu {fmt_price(it.price)} (was {fmt_price(ref)}).",
                   url=it.url, priority="high", tags="chart_with_downwards_trend", dry_run=args.dry_run)
            prev["_notified_price"] = it.price
    # Weer weg? Laten weten, zodat je niet voor niets gaat kijken.
    for k, prev in previously.items():
        if k not in found:
            notify(f"PS5 bij {prev.get('shop')} weer uitverkocht",
                   f"{prev.get('name')} is niet meer beschikbaar.", priority="low",
                   tags="x", dry_run=args.dry_run)
    new_state = {}
    for k, v in found.items():
        d = asdict(v)
        prev = previously.get(k, {})
        d["_since"] = prev.get("_since", now.isoformat())
        d["_reminded"] = prev.get("_reminded", False)
        d["_notified_price"] = prev.get("_notified_price", prev.get("price", v.price))
        new_state[k] = d
    state["available"] = new_state

    # 2) Winkel die steeds faalt -> één waarschuwing na 6 mislukte checks op rij
    streaks = state.setdefault("fail_streak", {})
    for r in results:
        streaks[r.shop] = 0 if r.ok else streaks.get(r.shop, 0) + 1
        if streaks[r.shop] == 6:
            notify(f"PS5-checker: {r.shop} lukt niet",
                   f"De laatste 6 checks bij {r.shop} mislukten ({r.error}). "
                   "Die winkel wordt nu mogelijk niet goed gecontroleerd.",
                   priority="low", tags="warning", dry_run=args.dry_run)

    status_lines = []
    for r in results:
        if not r.ok:
            status_lines.append(f"{r.shop}: niet gelukt ({r.error[:60]})")
            continue
        hits = [it for it in r.items if it.interesting]
        prices = [i.price for i in r.items if i.price]
        low = f", laagste {fmt_price(min(prices))}" if prices else ""
        status_lines.append(f"{r.shop}: " + ("BESCHIKBAAR – " + "; ".join(describe(h) for h in hits)
                                             if hits else f"niets ({len(r.items)} gecheckt{low})"))
    state["last_results"] = status_lines
    state["last_items"] = [f"{it.shop} | {it.name[:60]} | {fmt_price(it.price)} | "
                           f"{'online' if it.online else ''}{' ophalen:' + str(it.pickup_stores) if it.pickup_stores else ''}"
                           f"{' | ' + it.note if it.note else ''} | {it.url}"
                           for r in results for it in r.items]

    # 3) Dagelijks overzicht rond 08:30 (of op verzoek) zodat je weet dat hij draait
    today = now.strftime("%Y-%m-%d")
    if args.summary or (now.hour >= 8 and state.get("last_summary") != today):
        lines = []
        for r in results:
            if not r.ok:
                lines.append(f"{r.shop}: niet gelukt ({r.error[:60]})")
                continue
            hits = [it for it in r.items if it.interesting]
            prices = [i.price for i in r.items if i.price]
            low = f", laagste prijs {fmt_price(min(prices))}" if prices else ""
            lines.append(f"{r.shop}: " + ("BESCHIKBAAR – " + "; ".join(describe(h) for h in hits)
                                          if hits else f"niets op voorraad ({len(r.items)} gecheckt{low})"))
        notify("PS5-checker: dagoverzicht", "\n".join(lines), priority="low",
               tags="clipboard", dry_run=args.dry_run)
        if not args.summary:
            state["last_summary"] = today

    state["last_run"] = now.isoformat(timespec="seconds")
    save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
