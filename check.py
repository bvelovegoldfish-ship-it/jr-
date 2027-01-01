import asyncio
import datetime
import json
from pathlib import Path
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
from playwright.async_api import async_playwright

CHECK_WEEKENDS_COUNT = 8
NUM_PEOPLE = "2"
DEFAULT_KEYWORDS = ["ペアランチ", "ご招待", "招待", "特典", "JRE"]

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
    """既存の menu_items / menu_lists を壊さずに日付・人数を付与"""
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

async def select_plan(page, custom_keyword: str | None) -> bool:
    """
    ページ内のプラン一覧から「ペアランチ」等を明示的にクリックして選択する。
    すでに選択済みの状態や、チェックボックス/ラジオボタン/カード形式に対応。
    """
    keywords = [custom_keyword] if custom_keyword else []
    for kw in DEFAULT_KEYWORDS:
        if kw not in keywords:
            keywords.append(kw)

    for kw in keywords:
        # 1. チェックボックス・ラジオボタンのラベルや、プラン選択カードをクリック
        js = f"""
        (kw) => {{
          const candidates = Array.from(document.querySelectorAll('label, [role="option"], [role="radio"], [role="checkbox"], li, div, button'));
          for (const el of candidates) {{
            const text = (el.innerText || el.textContent || '').trim();
            if (!text || !text.includes(kw)) continue;
            // 広すぎる親コンテナ（body等）は除外
            if (text.length > 200) continue;

            // すでに選択済み（aria-checked / checked / selected）ならそのまま成功扱い
            const input = el.querySelector('input[type="checkbox"], input[type="radio"]');
            if (input && input.checked) return 'already_selected';
            if (el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-selected') === 'true') {{
              return 'already_selected';
            }}

            // 満席・選択不可の表示なら選択しない
            if (/満席|受付終了|選択できません|sold out/i.test(text)) continue;

            el.click();
            return 'clicked';
          }}
          return 'not_found';
        }}
        """
        result = await page.evaluate(js, kw)
        if result in ("clicked", "already_selected"):
            await page.wait_for_timeout(2000)  # プラン選択後の空き時間再読込を待機
            return True

    return False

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
            keyword = shop.get("keyword")
            shop_result = {"name": name, "url": raw_url, "days": {}}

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

                    # ペアランチプランを明示的に選択
                    plan_selected = await select_plan(page, keyword)

                    if not plan_selected:
                        # 通常プランの空きを誤検知しないよう、未選択であることを明示
                        shop_result["days"][d_str] = "plan_not_found"
                    else:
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
