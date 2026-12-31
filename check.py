import asyncio
import datetime
import json
from pathlib import Path
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
from playwright.async_api import async_playwright

CHECK_WEEKENDS_COUNT = 4  # 今日から先の土日を何日分調べるか
NUM_PEOPLE = "2"

def load_shops():
    path = Path("shops.json")
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)

def get_upcoming_weekends(count=4):
    dates = []
    d = datetime.date.today() + datetime.timedelta(days=1)
    while len(dates) < count:
        if d.weekday() >= 5:
            dates.append(d.strftime("%Y-%m-%d"))
        d += datetime.timedelta(days=1)
    return dates

def add_params(url, date_str, people):
    parsed = urlparse(url)
    params = parse_qs(parsed.query)
    if "tablecheck.com" in parsed.netloc:
        params["start_date"] = [date_str]
        params["num_people"] = [people]
    return urlunparse(parsed._replace(query=urlencode(params, doseq=True)))

async def pass_landing(page):
    if "/landing" not in page.url:
        return
    for sel in ["a:has-text('予約')", "button:has-text('予約')", "a:has-text('空席')", "a[href*='/reserve?']"]:
        loc = page.locator(sel).first
        try:
            if await loc.is_visible(timeout=1500):
                await loc.click()
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
                await page.wait_for_timeout(2000)
                return
        except Exception:
            continue

async def extract_times(page):
    js = """
    () => {
      const els = document.querySelectorAll('button, a, [role="button"], [role="option"], option');
      const res = [];
      const re = /\\b([0-2]?\\d:[0-5]\\d)\\b/;
      for (const el of els) {
        const s = window.getComputedStyle(el);
        if (s.display === 'none' || s.visibility === 'hidden') continue;
        if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
        const t = (el.innerText || el.textContent || '').trim();
        if (/満席|受付終了|不可|sold out|unavailable/i.test(t)) continue;
        const m = t.match(re);
        if (m) res.push(m[1]);
      }
      return [...new Set(res)].sort();
    }
    """
    times = await page.evaluate(js)
    return [t for t in times if 10 <= int(t.split(":")[0]) < 16]

async def main():
    shops = load_shops()
    dates = get_upcoming_weekends(CHECK_WEEKENDS_COUNT)
    results = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(locale="ja-JP", viewport={"width": 1280, "height": 900})
        page = await context.new_page()

        for shop in shops:
            name = shop.get("name", "名称未設定")
            raw_url = shop.get("url", "")
            shop_result = {"name": name, "url": raw_url, "days": {}}

            # TableCheck以外は現状リンク確認用としてスキップ（必要なら後で拡張可能）
            if "tablecheck.com" not in raw_url:
                for d_str in dates:
                    shop_result["days"][d_str] = "unsupported"
                results.append(shop_result)
                continue

            for d_str in dates:
                url = add_params(raw_url, d_str, NUM_PEOPLE)
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    await page.wait_for_timeout(3000)
                    await pass_landing(page)
                    await page.wait_for_timeout(2000)
                    times = await extract_times(page)
                    shop_result["days"][d_str] = times if times else []
                except Exception:
                    shop_result["days"][d_str] = None
                await page.wait_for_timeout(1500)
            results.append(shop_result)

        await browser.close()

    output = {
        "updated_at": (datetime.datetime.utcnow() + datetime.timedelta(hours=9)).strftime("%Y/%m/%d %H:%M"),
        "dates": dates,
        "shops": results,
    }
    with open("results.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    asyncio.run(main())
