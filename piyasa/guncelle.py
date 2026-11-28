#!/usr/bin/env python3
"""Weekly refresh of piyasa/fiyatlar.json (ONE MOBİLE second-hand phone prices).

Source: Akakçe's public phone listing (https://www.akakce.com/cep-telefonu.html,
allowed by its robots.txt), read from the schema.org ItemList each page
embeds: product name, brand, cheapest price and store count.

Method — the list's second-hand prices move with the market price of the
same model:
  * For every model + storage found on Akakçe with enough stores, the price
    is multiplied by (this week's cheapest price / the one recorded last
    week in kaynak.json), clamped to ±15% per run.
  * Everything else (not listed this week, or no previous week to compare
    with) only follows the USD/TRY rate since the list's last update — the
    same adjustment the app already applies daily — so rebasing `usdTry` to
    today never loses that drift.
  * The first run has no previous week, so it changes nothing beyond the
    rate rebase and just records the baseline.
Nothing is ever added, removed or invented. Standard library only.

Usage: python3 piyasa/guncelle.py [--dry-run]
"""
import json
import re
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIST_PATH = HERE / "fiyatlar.json"
BASELINE_PATH = HERE / "kaynak.json"
REPORT_PATH = HERE / "rapor.md"
UA = "Mozilla/5.0 (compatible; ONE-MOBILE-fiyat-guncelleme/1.0; +https://github.com/snlbtz/onemobile-desktop-releases)"
PAGES = 25
MAX_STEP = 0.15
MIN_STORES = 3

BRANDS = {
    "apple": "Apple", "samsung": "Samsung", "xiaomi": "Xiaomi", "redmi": "Xiaomi", "poco": "Xiaomi",
    "oppo": "Oppo", "vivo": "Vivo", "realme": "Realme", "honor": "Honor", "tecno": "Tecno",
    "infinix": "Infinix", "huawei": "Huawei",
}
DROP_WORDS = {"apple", "samsung", "galaxy", "xiaomi", "oppo", "vivo", "realme", "honor", "tecno", "infinix", "huawei"}


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "tr-TR,tr;q=0.9"})
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.read().decode("utf-8", "replace")


def products(page: str):
    """(brand, name, price, stores) from the page's schema.org ItemList."""
    out = []
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for node in data.get("@graph", [data]) if isinstance(data, dict) else data:
            if not isinstance(node, dict) or node.get("@type") != "ItemList":
                continue
            for el in node.get("itemListElement", []):
                item = el.get("item") or {}
                try:
                    price = float((item.get("offers") or {}).get("price"))
                except (TypeError, ValueError):
                    continue
                stores = re.search(r"(\d+)\s*mağaza", item.get("description", ""))
                out.append(((item.get("brand") or {}).get("name", ""), item.get("name", ""), price,
                            int(stores.group(1)) if stores else 0))
    return out


def norm(name: str) -> str:
    s = name.lower().replace("ı", "i").replace("İ", "i")
    s = s.replace(" plus", "+").replace("plus", "+")
    return "".join(w for w in re.split(r"\s+", s) if w and w not in DROP_WORDS)


def strip_net(key: str) -> str:
    return re.sub(r"[45]g", "", key)


def split(brand: str, name: str):
    """('Samsung', 'Galaxy S24 Ultra 256 GB') -> ('Samsung', 's24ultra', '256')."""
    m = re.search(r"\b(\d+)\s*(GB|TB)\b", name, re.I)
    if not m:
        return None
    b = BRANDS.get(brand.strip().lower()) or BRANDS.get(name.split()[0].lower())
    if not b:
        return None
    gb = int(m.group(1)) * (1024 if m.group(2).upper() == "TB" else 1)
    return b, norm(name[: m.start()]), str(gb)


def match(rows, models):
    exact, loose = {}, {}
    for mdl in models:
        key = (mdl["brand"], norm(mdl["name"]))
        exact[key] = mdl
        loose.setdefault((mdl["brand"], strip_net(key[1])), []).append(mdl)
    found = {}
    for brand, name, price, stores in rows:
        parts = split(brand, name)
        if not parts or stores < MIN_STORES:
            continue
        b, key, gb = parts
        mdl = exact.get((b, key))
        if mdl is None:
            cands = loose.get((b, strip_net(key)), [])
            if len(cands) > 1:
                # "A5 4G" with both "A5" and "A5 5G" listed: the plain one.
                cands = [c for c in cands if norm(c["name"]) == strip_net(key)]
            mdl = cands[0] if len(cands) == 1 else None
        if mdl is not None and gb in mdl["prices"]:
            found.setdefault(f"{mdl['id']}|{gb}", []).append(price)
    return {k: round(statistics.median(v), 2) for k, v in found.items()}


def r250(x):
    return int(round(x / 250.0) * 250)


def main():
    dry = "--dry-run" in sys.argv
    today = (datetime.now(timezone.utc) + timedelta(hours=3)).date().isoformat()
    data = json.loads(LIST_PATH.read_text("utf-8"))
    baseline = json.loads(BASELINE_PATH.read_text("utf-8")) if BASELINE_PATH.exists() else {"date": None, "prices": {}}
    shape = [(m["id"], sorted(m["prices"]), sorted(m["new"] or {})) for m in data["models"]]
    report = [f"# Piyasa fiyat raporu — {today}", ""]

    def give_up(reason):
        report.append(f"**Fiyatlar güncellenmedi:** {reason}")
        if not dry:
            REPORT_PATH.write_text("\n".join(report) + "\n", "utf-8")
        print("\n".join(report))
        print("COMMIT_MSG=Piyasa fiyatları: " + today + " (güncellenmedi)")

    rows, errors = [], []
    for p in range(1, PAGES + 1):
        url = "https://www.akakce.com/cep-telefonu.html" if p == 1 else f"https://www.akakce.com/cep-telefonu,{p}.html"
        try:
            found = products(fetch(url))
        except Exception as e:  # noqa: BLE001
            errors.append(f"sayfa {p}: {e}")
            break
        if not found:
            break
        rows += found
        time.sleep(1.5)
    if len(rows) < 200:
        return give_up(f"Akakçe'den yeterli veri okunamadı ({len(rows)} ürün; {'; '.join(errors) or 'boş sayfa'}).")

    try:
        rate = round(json.loads(fetch("https://open.er-api.com/v6/latest/USD"))["rates"]["TRY"], 2)
    except Exception as e:  # noqa: BLE001
        return give_up(f"dolar kuru alınamadı ({e}).")

    current = match(rows, data["models"])
    # Old models (iPhone 11–14 and the like) still show up "new" on Akakçe at
    # odd leftover-stock prices far above their used value; those prices
    # swing for reasons unrelated to the used market, so such models only
    # follow the exchange rate.
    used = {f"{m['id']}|{gb}": v for m in data["models"] for gb, v in m["prices"].items()}
    current = {k: v for k, v in current.items() if v <= used[k] * 2.2}
    kur = rate / data["usdTry"]
    moved, clamped, by_rate = 0, [], 0

    for m in data["models"]:
        prices, new = dict(m["prices"]), dict(m["new"]) if m["new"] else None
        for gb, old in m["prices"].items():
            key = f"{m['id']}|{gb}"
            then, now = baseline["prices"].get(key), current.get(key)
            if then and now:
                step = now / then
                limited = min(max(step, 1 - MAX_STEP), 1 + MAX_STEP)
                prices[gb] = r250(old * limited)
                if new and gb in new:
                    new[gb] = int(round(new[gb] * limited))
                if prices[gb] != old:
                    moved += 1
                if limited != step:
                    clamped.append(f"{m['name']} {gb} GB: piyasa %{(step - 1) * 100:+.0f}, uygulanan %{(limited - 1) * 100:+.0f}")
            else:
                prices[gb] = r250(old * kur)
                if new and gb in new:
                    new[gb] = int(round(new[gb] * kur))
                by_rate += 1
        if new:
            for gb in new:
                if gb not in prices:
                    new[gb] = int(round(new[gb] * kur))
        tiers = [prices[g] for g in sorted(prices, key=int)]
        if any(b < a * 0.95 for a, b in zip(tiers, tiers[1:])) or not all(1000 <= v <= 400000 for v in tiers):
            prices = {g: r250(v * kur) for g, v in m["prices"].items()}
        m["prices"], m["new"] = prices, new

    assert [(m["id"], sorted(m["prices"]), sorted(m["new"] or {})) for m in data["models"]] == shape
    data["updatedAt"], data["usdTry"] = today, rate
    baseline = {"date": today, "prices": {**baseline["prices"], **current}}

    first = not any(k in current for k in json.loads(BASELINE_PATH.read_text("utf-8"))["prices"]) if BASELINE_PATH.exists() else True
    report += [
        f"Dolar kuru: {rate} ₺ · Akakçe'den {len(rows)} ürün okundu, listedeki {len(current)} model/hafıza eşleşti.",
        "",
        ("İlk çalıştırma: bu haftanın fiyatları başlangıç olarak kaydedildi, piyasa değişimi gelecek haftadan itibaren uygulanacak."
         if first else f"- Piyasa değişimiyle güncellenen fiyat: **{moved}**"),
        f"- Sadece kur farkıyla güncellenen: {by_rate}",
        f"- %15 sınırına takılan: {len(clamped)}",
        "",
    ]
    if clamped:
        report += ["## Sınırlanan değişiklikler", "", *[f"- {c}" for c in clamped], ""]
    if not dry:
        LIST_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", "utf-8")
        BASELINE_PATH.write_text(json.dumps(baseline, ensure_ascii=False, indent=1, sort_keys=True) + "\n", "utf-8")
        REPORT_PATH.write_text("\n".join(report) + "\n", "utf-8")
    print("\n".join(report))
    print(f"COMMIT_MSG=Piyasa fiyatları: {today} ({moved} piyasa, {by_rate} kur, {len(clamped)} sınırlandı)")


if __name__ == "__main__":
    main()
