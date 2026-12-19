#!/usr/bin/env python3
"""
Solaseed Air (6J / Solaseed Smile Club) Companion Monitor & V-Point Reference Engine.

Because Solaseed Air does not publish an award availability API and gates member
award search behind login + waiting room controls, this module provides 3 compliant,
high-value capabilities:
  1. Official HND <-> Kyushu/Okinawa award chart comparison (L/R/H season, 1:1 V-Point)
     attached directly to matching Seats.aero HND/NRT domestic Economy results.
  2. Semi-annual bulk release reminders (Summer schedule: late Jan; Winter schedule: late Aug)
     covering GW, Summer (7/25-8/31), Late October (10/18-10/31), New Year (12/20-1/5), and Spring (3/20-4/5).
  3. Polite monitoring of publicly accessible, login-free official info/campaign pages
     for discount-mile campaigns ("ふらっとマイル", "減額マイル") and bulk release announcements.
     Degrades gracefully if unavailable or rate-limited; never bypasses auth or bot controls.
"""

from __future__ import annotations
import datetime as dt
import html
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

SOLASEED_MEMBERS_URL = "https://www.solaseedair.jp/members/"
SOLASEED_INFO_URL = "https://www.solaseedair.jp/info/"
SOLASEED_CAMPAIGN_URL = "https://www.solaseedair.jp/campaign/"

# Verified 2026 Solaseed Air one-way award chart from Haneda (HND)
# V-Point -> Solaseed Mile transfer rate = 100% (1:1)
SOLASEED_HND_CHART: dict[str, dict[str, Any]] = {
    "KMI": {"name": "宮崎", "L": 5000, "R": 6000, "H": 8000, "note": "ソラシド本拠地・ふらっとマイル(片道3,000mi)頻出"},
    "KMJ": {"name": "熊本", "L": 5000, "R": 6000, "H": 8000, "note": "阿蘇・黒川温泉へ。4人往復L期 40,000 Vpt"},
    "NGS": {"name": "長崎", "L": 5000, "R": 6000, "H": 8000, "note": "長崎マリオット連携＆ふらっとマイル対象実績あり"},
    "KOJ": {"name": "鹿児島", "L": 5000, "R": 6000, "H": 8000, "note": "シェラトン鹿児島連携・4人往復L期 40,000 Vpt"},
    "OIT": {"name": "大分", "L": 5000, "R": 6000, "H": 8000, "note": "別府・湯布院温泉へ。4人往復L期 40,000 Vpt"},
    "OKA": {"name": "沖縄(那覇)", "L": 9000, "R": 11000, "H": 13000, "note": "改定後L期9,000Vpt〜。UA経由ANA(6,000mi)との比較必須"},
}

NEWS_KEYWORDS = (
    "特典航空券",
    "ふらっとマイル",
    "減額マイル",
    "一斉発売",
    "夏ダイヤ",
    "冬ダイヤ",
    "ダイヤ期間",
    "スマイルクラブ",
    "マイルキャンペーン",
    "マイルで",
    "vポイント",
    "バーゲン",
    "特別運賃",
)


def estimate_solaseed_season(travel_date: dt.date) -> str:
    """Estimate Solaseed Air season band (L / R / H) from Japanese calendar."""
    m, d = travel_date.month, travel_date.day
    # Peak / High season windows
    if (m == 3 and d >= 20) or (m == 4 and d <= 5):
        return "H"
    if (m == 4 and d >= 27) or (m == 5 and d <= 6):
        return "H"
    if (m == 7 and d >= 25) or (m == 8 and d <= 31):
        return "H"
    if (m == 12 and d >= 20) or (m == 1 and d <= 5):
        return "H"
    # Low season windows (mid-Jan to Feb, early-mid Apr, mid-May to Jun, late Nov to mid-Dec)
    if (m == 1 and d >= 10) or m == 2 or (m == 4 and 6 <= d <= 24) or (m == 5 and d >= 10) or m == 6 or (m == 11 and d >= 10) or (m == 12 and d <= 18):
        if travel_date.weekday() < 4:  # Mon-Thu
            return "L"
    return "R"


def get_solaseed_comparison(dest: str, out_date_iso: str, live_rt_miles_1p: int) -> dict[str, Any] | None:
    """Return Solaseed Air HND V-Point reference & verdict for matching domestic destinations."""
    spec = SOLASEED_HND_CHART.get(dest.upper())
    if not spec:
        return None
    try:
        od = dt.date.fromisoformat(out_date_iso)
        season = estimate_solaseed_season(od)
    except ValueError:
        season = "R"

    ow_miles = spec[season]
    rt_1p = ow_miles * 2
    rt_4p = rt_1p * 4
    l_rt_4p = spec["L"] * 2 * 4

    if rt_1p < live_rt_miles_1p:
        verdict = f"ソラシド(推定{season}期)なら4人往復 {rt_4p:,} Vpt（今回よりお得候補）"
    elif rt_1p == live_rt_miles_1p:
        verdict = f"ソラシド(推定{season}期)とほぼ同水準（4人往復 {rt_4p:,} Vpt）"
    else:
        verdict = f"この実空席({live_rt_miles_1p:,}mi)の方がソラシド推定{season}期({rt_1p:,}Vpt)より割安"

    return {
        "dest": dest.upper(),
        "dest_ja": spec["name"],
        "est_season": season,
        "ow_vpt": ow_miles,
        "rt_vpt_1p": rt_1p,
        "rt_vpt_4p": rt_4p,
        "low_rt_vpt_4p": l_rt_4p,
        "range_label": f"L {spec['L']:,} / R {spec['R']:,} / H {spec['H']:,} Vpt(片道)",
        "verdict": verdict,
        "booking_url": SOLASEED_MEMBERS_URL,
    }


def compute_release_reminders(today: dt.date) -> dict[str, Any]:
    """Compute active semi-annual Solaseed bulk release reminders and next release countdown."""
    m, d = today.month, today.day
    active: list[dict[str, Any]] = []

    # Summer schedule bulk release window (typically late January)
    if (m == 1 and d >= 10) or (m == 2 and d <= 5):
        active.append({
            "id": f"solaseed_summer_release_{today.year}",
            "title": f"{today.year}年 夏ダイヤ一斉発売シーズン（GW・夏休み 7/25-8/31・お盆）",
            "period_note": "例年 1月下旬頃に夏ダイヤ（3月末〜10月末搭乗分）が一斉発売されます。",
            "action_tip": "Vポイント→ソラシドマイル移行は反映に数日〜約1週間かかります。4人分（九州4万〜6.4万Vpt / 沖縄7.2万〜10.4万Vpt）は発売日前に移行を完了し、発売開始と同時にスマイルクラブへログインするのが鉄則です。",
            "url": SOLASEED_INFO_URL,
        })

    # Winter schedule bulk release window (typically late August)
    if (m == 8 and d >= 10) or (m == 9 and d <= 5):
        active.append({
            "id": f"solaseed_winter_release_{today.year}",
            "title": f"{today.year}年 冬ダイヤ一斉発売シーズン（10月最終週・年末年始 12/20-1/5・春休み 3/20-4/5）",
            "period_note": "例年 8月下旬頃に冬ダイヤ（10月末〜翌3月末搭乗分）が一斉発売されます。",
            "action_tip": "10月最終週付近・年末年始(12/20-1/5)・春休み(3/20-4/5)の4人家族枠を一気に確保できる最大のチャンス！Vポイント→ソラシドマイル移行を事前に済ませて待機しましょう。",
            "url": SOLASEED_INFO_URL,
        })

    # Compute next expected release window for site display
    y = today.year
    summer_est = dt.date(y, 1, 25)
    winter_est = dt.date(y, 8, 25)
    if today <= summer_est + dt.timedelta(days=10):
        next_label = f"{y}年1月下旬頃（夏ダイヤ：GW・夏休み・お盆・10月最終週前半）"
        days_until = max(0, (summer_est - today).days)
    elif today <= winter_est + dt.timedelta(days=10):
        next_label = f"{y}年8月下旬頃（冬ダイヤ：10月最終週・年末年始 12/20-1/5・春休み 3/20-4/5）"
        days_until = max(0, (winter_est - today).days)
    else:
        next_summer = dt.date(y + 1, 1, 25)
        next_label = f"{y + 1}年1月下旬頃（夏ダイヤ：GW・夏休み 7/25-8/31・お盆）"
        days_until = max(0, (next_summer - today).days)

    return {
        "active": active,
        "next_release_label": next_label,
        "days_until_est": days_until,
    }


class _AnchorExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[tuple[str, str]] = []
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            ad = dict(attrs)
            href = (ad.get("href") or "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:")):
                self._href = href
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if text:
                self.items.append((self._href, text))
            self._href = None
            self._buf = []


def parse_solaseed_public_links(page_html: str, base_url: str) -> list[dict[str, str]]:
    """Extract relevant award/campaign/release announcements from public Solaseed HTML."""
    # Never attempt to parse waiting-room or bot-challenge pages
    lower_html = page_html[:4000].lower()
    if any(tok in lower_html for tok in ("queue-it", "待合室", "cf-browser-verification", "just a moment", "captcha")):
        return []

    parser = _AnchorExtractor()
    try:
        parser.feed(page_html)
    except Exception:
        return []

    seen_urls: set[str] = set()
    hits: list[dict[str, str]] = []
    for href, raw_text in parser.items:
        text = html.unescape(raw_text).strip()
        if len(text) < 8 or len(text) > 180:
            continue
        low = text.lower()
        if not any(kw in low for kw in NEWS_KEYWORDS):
            continue
        full_url = urllib.parse.urljoin(base_url, href)
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        date_m = re.search(r"(202\d[./年-]\s*\d{1,2}[./月-]\s*\d{1,2}日?)", text)
        date_str = date_m.group(1) if date_m else ""
        tag = (
            "🔥 減額マイル/ふらっとマイル" if ("ふらっとマイル" in text or "減額" in text)
            else ("📅 一斉発売/ダイヤ告知" if ("一斉発売" in text or "ダイヤ" in text) else "🟢 ソラシド特典・キャンペーン")
        )
        hits.append({
            "id": f"solaseed_news|{full_url}",
            "tag": tag,
            "date": date_str,
            "title": text,
            "url": full_url,
        })
    return hits[:12]


def fetch_solaseed_public_news(timeout: int = 15) -> dict[str, Any]:
    """
    Politely fetch public, login-free Solaseed info & campaign pages.
    Returns status='ok' with matched items, or status='unavailable' on block/offline.
    """
    all_hits: list[dict[str, str]] = []
    seen: set[str] = set()
    errors: list[str] = []

    for url in (SOLASEED_INFO_URL, SOLASEED_CAMPAIGN_URL):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; MilesAlmanacNewsReader/1.0)",
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "ja,en;q=0.5",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(512_000)
                charset = resp.headers.get_content_charset() or "utf-8"
                page_html = raw.decode(charset, errors="replace")
                for h in parse_solaseed_public_links(page_html, url):
                    if h["url"] not in seen:
                        seen.add(h["url"])
                        all_hits.append(h)
        except Exception as exc:
            errors.append(f"{url}: {exc}")

    return {
        "checked_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "status": "ok" if (all_hits or not errors) else "unavailable",
        "items": all_hits[:10],
        "errors": errors,
    }


def build_solaseed_watch_payload(fetch_live_news: bool = False, today: dt.date | None = None) -> dict[str, Any]:
    today = today or dt.date.today()
    reminders = compute_release_reminders(today)
    news = fetch_solaseed_public_news() if fetch_live_news else {
        "checked_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "status": "offline_baseline",
        "items": [],
        "errors": [],
    }
    routes_table = [
        {
            "dest": code,
            "dest_ja": spec["name"],
            "L_ow": spec["L"],
            "R_ow": spec["R"],
            "H_ow": spec["H"],
            "L_4p_rt": spec["L"] * 8,
            "R_4p_rt": spec["R"] * 8,
            "H_4p_rt": spec["H"] * 8,
            "note": spec["note"],
        }
        for code, spec in SOLASEED_HND_CHART.items()
    ]
    return {
        "members_url": SOLASEED_MEMBERS_URL,
        "info_url": SOLASEED_INFO_URL,
        "campaign_url": SOLASEED_CAMPAIGN_URL,
        "vpoint_note": "Vポイント→ソラシドマイルは100%（1:1）等価交換。ただし反映に数日〜約1週間かかるため、一斉発売・ふらっとマイル前に事前移行が必須です。",
        "reminders": reminders,
        "news": news,
        "routes_table": routes_table,
    }
