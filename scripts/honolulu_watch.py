#!/usr/bin/env python3
"""
Honolulu VIP Family-of-4 (Business / First) Priority Alert & 360d/355d Release Calendar.

Monitors Japan <-> Honolulu (HNL/KOA) Business & First Class around Japanese long holidays
(expanded +/- 3 days around Spring Break 3/20-4/5, GW 4/27-5/6, Summer 7/25-8/31,
Silver Week 9/17-9/25, Late October 10/18-10/31 (Sat+Sun span), and New Year 12/20-1/5) across 3 tiers:
  1. roundtrip_4plus : Outbound AND return both >= 4 seats (Business/First)
  2. oneway_4plus    : Outbound OR return >= 4 seats (grab immediately via one-way award!)
  3. split_2plus2    : Same date with >= 2 distinct flights/airports/programs each having >= 2 seats (2+2 split)

Also computes exact upcoming JAL (360 days prior, 00:00 JST) and ANA (355 days prior, 09:00 JST)
award release battle dates for each major holiday and triggers 7-day prep & 1-day battle reminders.
"""

from __future__ import annotations
import collections
import datetime as dt
import re
import sys
import time
from typing import Any

from editorial_catalog import AIRPORT_NAMES_JA
from point_optimizer import PROGRAMS, calc_all_currencies, estimate_cash_and_cpp, normalize_program, tax_to_jpy
from sync_seats_aero import fetch_trip_details

HAWAII_AIRPORTS = {"HNL", "KOA"}
JAPAN_AIRPORTS = {
    "HND", "NRT", "KIX", "ITM", "FUK", "CTS", "NGO", "OKA", "ISG", "MMY", "KOJ",
    "KMI", "KMJ", "NGS", "OIT", "SDJ", "HIJ", "TAK", "TOY", "KMQ",
}
TOKYO_AIRPORTS = {"HND", "NRT"}
WEEKDAY_JA = ["月", "火", "水", "木", "金", "土", "日"]

# Major Japanese holiday targets (exact start/end) for 360d JAL & 355d ANA release countdowns
HOLIDAY_RELEASE_TARGETS = [
    ("春休み (3/20〜4/5)", 3, 20, "春休み初日 3/20出発基準（前後ズラし3/18発も狙い目）"),
    ("ゴールデンウィーク (4/27〜5/6)", 4, 27, "GW前半 4/27出発基準（4/25〜26前倒し発は枠が出やすい）"),
    ("夏休み序盤 (7/25〜8/31)", 7, 25, "夏休み開始 7/25出発基準（お盆より取りやすく狙い目）"),
    ("お盆ピーク (8/8〜8/17)", 8, 8, "お盆最繁忙期 8/8出発基準（355/360日前ジャスト必須）"),
    ("10月ラスト2週 (10/18〜10/31・土日挟み)", 10, 22, "10月ラスト2週 10/22頃出発基準（10月完結・土日挟み日程）"),
    ("年末年始 (12/20〜1/5)", 12, 20, "冬休み開始 12/20出発基準（12/24以前発は圧倒的に有利）"),
]


# Market benchmark average miles (per person, one-way) for Japan <-> Hawaii Business & First.
# Only awards AT OR BELOW the alert ceiling qualify for priority push alerts;
# expensive dynamic awards above the ceiling remain display-only on the website.
HNL_BENCHMARK_OW: dict[str, dict[str, int]] = {
    "Business": {"avg": 90_000, "alert_max": 85_000, "super_max": 65_000},
    "First": {"avg": 120_000, "alert_max": 115_000, "super_max": 95_000},
}


def classify_hnl_deal(
    cabin: str,
    miles_1p: int,
    is_roundtrip: bool = False,
    live_avg_ow: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Classify a Honolulu award as super_deal / good_deal (alert-eligible) vs display_only."""
    cab_key = "First" if "First" in cabin else "Business"
    spec = HNL_BENCHMARK_OW[cab_key]
    mult = 2 if is_roundtrip else 1

    # Anchor consistently to stable market average (90k OW Biz / 120k OW First) so sample swings never drop true Saver deals or promote 200k dynamic fares
    avg_ref = spec["avg"] * mult
    alert_max = spec["alert_max"] * mult
    super_max = spec["super_max"] * mult
    pct_diff = int(round(((miles_1p - avg_ref) / avg_ref) * 100)) if avg_ref > 0 else 0

    if miles_1p <= super_max:
        deal_tier = "super_deal"
        alert_eligible = True
        badge = f"🔥 平均比 {pct_diff:+d}% 超お得（最優先通知）"
    elif miles_1p <= alert_max:
        deal_tier = "good_deal"
        alert_eligible = True
        badge = f"✨ 平均比 {pct_diff:+d}% お得（通知対象）"
    else:
        deal_tier = "display_only"
        alert_eligible = False
        badge = f"📋 平均比 {pct_diff:+d}% 割高・表示のみ（通知外）"

    return {
        "deal_tier": deal_tier,
        "alert_eligible": alert_eligible,
        "benchmark_miles_1p": avg_ref,
        "alert_max_miles_1p": alert_max,
        "pct_vs_avg": pct_diff,
        "deal_badge": badge,
    }


def fmt_date_ja(iso_date: str) -> str:
    d = dt.date.fromisoformat(iso_date)
    return f"{d.strftime('%Y/%m/%d')}({WEEKDAY_JA[d.weekday()]})"


def _parse_clock(raw: str) -> str:
    if not raw:
        return ""
    m = re.search(r"(?:T|\s|^)(\d{1,2}):(\d{2})", str(raw))
    if not m:
        return ""
    hh = int(m.group(1))
    return f"{hh:02d}:{m.group(2)}" if 0 <= hh <= 23 else ""


def holiday_window_plus_minus_3d(d: dt.date) -> str | None:
    """Return holiday label if date falls within +/- 3 days of any target Japanese holiday."""
    m, day = d.month, d.day
    # Spring break 3/20-4/5 (+/-3d => 3/17-4/8)
    if (m == 3 and day >= 17) or (m == 4 and day <= 8):
        return "春休み前後(3/17-4/8)"
    # GW 4/27-5/6 (+/-3d => 4/24-5/9)
    if (m == 4 and day >= 24) or (m == 5 and day <= 9):
        return "GW前後(4/24-5/9)"
    # Obon peak 8/8-8/17 (+/-3d => 8/5-8/20)
    if m == 8 and 5 <= day <= 20:
        return "お盆ピーク前後(8/5-8/20)"
    # Summer break 7/25-8/31 (+/-3d => 7/22-9/3)
    if (m == 7 and day >= 22) or m == 8 or (m == 9 and day <= 3):
        return "夏休み前後(7/22-9/3)"
    # Silver Week 9/17-9/25 (+/-3d => 9/14-9/28)
    if m == 9 and 14 <= day <= 28:
        return "SW前後(9/14-9/28)"
    # Late Oct: strictly last 2 weeks of October (Oct 18-31, no November dates)
    if m == 10 and 18 <= day <= 31:
        return "10月ラスト2週(10/18-10/31)"
    # New Year 12/20-1/5 (+/-3d => 12/17-1/8)
    if (m == 12 and day >= 17) or (m == 1 and day <= 8):
        return "年末年始前後(12/17-1/8)"
    return None


def _detect_hnl_badge(product: str, aircraft: str, flight: str, cabin: str) -> str:
    p = (product or "").upper()
    ac = (aircraft or "").upper()
    fl = (flight or "").upper()
    if "ANA" in p or fl.startswith("NH"):
        if any(k in ac for k in ("380", "388")) or any(k in fl for k in ("NH181", "NH182", "NH183", "NH184")):
            return f"🐢 ANA A380 FLYING HONU {cabin}"
        return f"💙 ANA ホノルル {cabin}"
    if "JAL" in p or fl.startswith("JL"):
        return f"🇯🇵 JAL ホノルル {cabin}"
    if "HAWAIIAN" in p or fl.startswith("HA") or "ATMOS" in p:
        return f"🌺 ハワイアン航空 {cabin}"
    if "UNITED" in p or fl.startswith("UA"):
        return f"🌐 United ホノルル {cabin}"
    return f"🌺 {product} {cabin}"


def _build_oneway_card(
    row: dict[str, Any],
    window_tag: str,
    tier: str,
    live_avg_ow: dict[str, int] | None = None,
) -> dict[str, Any]:
    orig, dest = row["origin"], row["dest"]
    direction = "往路（日本→ハワイ）" if orig in JAPAN_AIRPORTS else "復路（ハワイ→日本）"
    prog = normalize_program(row["program"])
    prod = (row.get("product") or prog).strip()
    cabin = row["cabin"]
    miles_1p = int(round(row["miles"]))
    miles_4p = miles_1p * 4
    seats = int(round(row["seats"]))
    tax_1p = tax_to_jpy(row.get("taxes"), row.get("currency"))
    tax_4p = tax_1p * 4 if tax_1p is not None else None
    pts_4p = calc_all_currencies(prog, miles_4p)
    val = estimate_cash_and_cpp(orig, dest, cabin, miles_1p, tax_1p)
    cash_1p = val.get("cash_ref_jpy") or 0
    cpp = val.get("yen_per_mile")
    prog_info = PROGRAMS.get(prog)
    is_tyo = orig in TOKYO_AIRPORTS or dest in TOKYO_AIRPORTS
    stops = 0 if str(row.get("direct_avail") or "").lower() == "true" else (0 if row.get("flight") and "," not in str(row.get("flight")) else None)
    badge = _detect_hnl_badge(prod, row.get("aircraft") or "", row.get("flight") or "", cabin)
    deal = classify_hnl_deal(cabin, miles_1p, is_roundtrip=False, live_avg_ow=live_avg_ow)

    deal_bonus = 60 if deal["deal_tier"] == "super_deal" else (35 if deal["deal_tier"] == "good_deal" else -40)
    score = (
        deal_bonus
        + (40 if cabin == "First" else 30)
        + (18 if is_tyo else 8)
        + (12 if stops == 0 else 0)
        + min(seats, 9) * 1.2
    )

    return {
        "fingerprint": f"hnl_vip|{tier}|{orig}|{dest}|{row['date']}|{cabin}|{prog}",
        "tier": tier,
        "tier_label": "🔥 片道4席以上（即片道発券チャンス）" if tier == "oneway_4plus" else "🌺 時期問わず4席以上（先の日程）",
        "window_tag": window_tag,
        "direction": direction,
        "origin": orig,
        "dest": dest,
        "origin_ja": AIRPORT_NAMES_JA.get(orig, orig),
        "dest_ja": AIRPORT_NAMES_JA.get(dest, dest),
        "date": row["date"],
        "date_ja": fmt_date_ja(row["date"]),
        "cabin": cabin,
        "product": prod,
        "program": prog,
        "flagship_badge": badge,
        "seats": seats,
        "miles_1p": miles_1p,
        "miles_4p": miles_4p,
        "tax_jpy_4p": tax_4p,
        "amex_4p": pts_4p.get("amex_best"),
        "mb_4p": pts_4p.get("mb_points"),
        "vpt_4p": pts_4p.get("vpoint_best"),
        "est_cash_4p": cash_1p * 4 if cash_1p > 0 else None,
        "cpp_jpy": cpp,
        "flight": row.get("flight") or "",
        "aircraft": row.get("aircraft") or "",
        "dep_time": _parse_clock(row.get("departs_raw") or ""),
        "arr_time": _parse_clock(row.get("arrives_raw") or ""),
        "stops": stops,
        "availability_id": row.get("availability_id") or "",
        "booking_url": prog_info.get("booking_url", "") if isinstance(prog_info, dict) else "",
        "score": round(score, 1),
        "trip_enriched": False,
        **deal,
    }


def _build_roundtrip_card(
    out_row: dict[str, Any],
    ret_row: dict[str, Any],
    window_tag: str,
    live_avg_ow: dict[str, int] | None = None,
) -> dict[str, Any]:
    od = dt.date.fromisoformat(out_row["date"])
    rd = dt.date.fromisoformat(ret_row["date"])
    nights = (rd - od).days
    prog_o = normalize_program(out_row["program"])
    prog_r = normalize_program(ret_row["program"])
    prod_o = (out_row.get("product") or prog_o).strip()
    cabin = out_row["cabin"] if out_row["cabin"] == ret_row["cabin"] else f"{out_row['cabin']}/{ret_row['cabin']}"

    rt_1p = int(round(out_row["miles"])) + int(round(ret_row["miles"]))
    rt_4p = rt_1p * 4
    out_seats = int(round(out_row["seats"]))
    ret_seats = int(round(ret_row["seats"]))

    tax_o = tax_to_jpy(out_row.get("taxes"), out_row.get("currency")) or 0
    tax_r = tax_to_jpy(ret_row.get("taxes"), ret_row.get("currency")) or 0
    tax_4p = (tax_o + tax_r) * 4 if (tax_o + tax_r) > 0 else None

    if prog_o == prog_r:
        pts_4p = calc_all_currencies(prog_o, rt_4p)
    else:
        po = calc_all_currencies(prog_o, int(round(out_row["miles"])) * 4)
        pr = calc_all_currencies(prog_r, int(round(ret_row["miles"])) * 4)
        pts_4p = {
            "amex_best": (po.get("amex_best") + pr.get("amex_best")) if (po.get("amex_best") and pr.get("amex_best")) else None,
            "mb_points": (po.get("mb_points") + pr.get("mb_points")) if (po.get("mb_points") and pr.get("mb_points")) else None,
            "vpoint_best": (po.get("vpoint_best") + pr.get("vpoint_best")) if (po.get("vpoint_best") and pr.get("vpoint_best")) else None,
        }

    vo = estimate_cash_and_cpp(out_row["origin"], out_row["dest"], out_row["cabin"], out_row["miles"], tax_o)
    vr = estimate_cash_and_cpp(ret_row["origin"], ret_row["dest"], ret_row["cabin"], ret_row["miles"], tax_r)
    cash_rt_1p = (vo.get("cash_ref_jpy") or 0) + (vr.get("cash_ref_jpy") or 0)
    cpp = round((cash_rt_1p - (tax_o + tax_r)) / rt_1p, 2) if (cash_rt_1p > (tax_o + tax_r) and rt_1p > 0) else None
    prog_info = PROGRAMS.get(prog_o)
    badge = _detect_hnl_badge(prod_o, out_row.get("aircraft") or "", out_row.get("flight") or "", out_row["cabin"])
    deal = classify_hnl_deal(cabin, rt_1p, is_roundtrip=True, live_avg_ow=live_avg_ow)

    deal_bonus = 85 if deal["deal_tier"] == "super_deal" else (55 if deal["deal_tier"] == "good_deal" else -35)
    score = 100 + deal_bonus + (15 if "First" in cabin else 0) + (15 if out_row["origin"] in TOKYO_AIRPORTS else 5)

    return {
        "fingerprint": f"hnl_vip|rt4|{out_row['origin']}|{out_row['dest']}|{out_row['date']}|{ret_row['date']}|{cabin}|{prog_o}",
        "tier": "roundtrip_4plus",
        "tier_label": "🏆 最優先・往復4席以上（ホノルル神案件）",
        "window_tag": window_tag,
        "origin": out_row["origin"],
        "dest": out_row["dest"],
        "ret_dest": ret_row["dest"],
        "origin_ja": AIRPORT_NAMES_JA.get(out_row["origin"], out_row["origin"]),
        "dest_ja": AIRPORT_NAMES_JA.get(out_row["dest"], out_row["dest"]),
        "out_date": out_row["date"],
        "ret_date": ret_row["date"],
        "out_date_ja": fmt_date_ja(out_row["date"]),
        "ret_date_ja": fmt_date_ja(ret_row["date"]),
        "nights": nights,
        "cabin": cabin,
        "product": prod_o,
        "program": prog_o if prog_o == prog_r else f"{prog_o} / {prog_r}",
        "flagship_badge": badge,
        "out_seats": out_seats,
        "ret_seats": ret_seats,
        "rt_miles_1p": rt_1p,
        "rt_miles_4p": rt_4p,
        "tax_jpy_4p": tax_4p,
        "amex_4p": pts_4p.get("amex_best"),
        "mb_4p": pts_4p.get("mb_points"),
        "vpt_4p": pts_4p.get("vpoint_best"),
        "est_cash_4p": cash_rt_1p * 4 if cash_rt_1p > 0 else None,
        "cpp_jpy": cpp,
        "out_flight": out_row.get("flight") or "",
        "ret_flight": ret_row.get("flight") or "",
        "out_aircraft": out_row.get("aircraft") or "",
        "ret_aircraft": ret_row.get("aircraft") or "",
        "out_dep_time": _parse_clock(out_row.get("departs_raw") or ""),
        "ret_dep_time": _parse_clock(ret_row.get("departs_raw") or ""),
        "out_stops": 0 if str(out_row.get("direct_avail") or "").lower() == "true" else None,
        "ret_stops": 0 if str(ret_row.get("direct_avail") or "").lower() == "true" else None,
        "out_avail_id": out_row.get("availability_id") or "",
        "ret_avail_id": ret_row.get("availability_id") or "",
        "booking_url": prog_info.get("booking_url", "") if isinstance(prog_info, dict) else "",
        "score": round(score, 1),
        "trip_enriched": False,
        **deal,
    }


def compute_hnl_release_calendar(today: dt.date) -> dict[str, Any]:
    """
    Compute exact JAL (360d prior 00:00 JST) & ANA (355d prior 09:00 JST) release dates
    for upcoming Japanese long holidays, plus active 7-day prep / 1-day battle reminders.
    """
    schedule_rows: list[dict[str, Any]] = []
    active_reminders: list[dict[str, Any]] = []

    for y in (today.year, today.year + 1, today.year + 2):
        for name, m, d, note in HOLIDAY_RELEASE_TARGETS:
            travel_d = dt.date(y, m, d)
            if travel_d <= today + dt.timedelta(days=14):
                continue
            jal_open = travel_d - dt.timedelta(days=360)
            ana_open = travel_d - dt.timedelta(days=355)
            jal_days_left = (jal_open - today).days
            ana_days_left = (ana_open - today).days

            # Keep upcoming release battles (from 5 days ago up to 420 days in the future)
            if ana_days_left < -5 or jal_days_left > 420:
                continue

            schedule_rows.append({
                "holiday_name": f"{y}年 {name}",
                "travel_date": travel_d.isoformat(),
                "travel_date_ja": fmt_date_ja(travel_d.isoformat()),
                "jal_open_date": jal_open.isoformat(),
                "jal_open_ja": fmt_date_ja(jal_open.isoformat()) + " 00:00 JST",
                "jal_days_left": jal_days_left,
                "ana_open_date": ana_open.isoformat(),
                "ana_open_ja": fmt_date_ja(ana_open.isoformat()) + " 09:00 JST",
                "ana_days_left": ana_days_left,
                "note": note,
            })

            # Trigger email reminders at 7-8 days before (point transfer prep) and 0-1 days before (battle!)
            for carrier, open_d, left, open_clock, prep_tip in (
                ("JAL (360日前)", jal_open, jal_days_left, "00:00 JST", "Marriott Bonvoy(6万pt→2.5万mi)・Vポイント→WAON→JAL移行は反映に数日〜1週間かかるため今すぐ準備！"),
                ("ANA (355日前)", ana_open, ana_days_left, "09:00 JST", "FLYING HONU A380(ビジネス56席)狙い！片道発券可。事前に『特典利用者登録』とAmex/Vポイント→ANA移行を完了してください！"),
            ):
                if left in (7, 8):
                    active_reminders.append({
                        "id": f"hnl_rel_prep|{carrier}|{y}-{m:02d}-{d:02d}",
                        "urgency": "prep_7d",
                        "tag": f"📅 {carrier} 発売1週間前",
                        "title": f"【ホノルル4席 準備】{y}年 {name} の {carrier} 予約開始まであと{left}日（{fmt_date_ja(open_d.isoformat())} {open_clock}）",
                        "detail": f"対象出発基準: {fmt_date_ja(travel_d.isoformat())}。{prep_tip}",
                        "url": "https://www.ana.co.jp/ja/jp/amc/reference/tukau/award/int/" if "ANA" in carrier else "https://www.jal.co.jp/jp/ja/jalmile/use/jal/inter/",
                    })
                elif left in (0, 1):
                    when_lbl = "本日" if left == 0 else "明日"
                    active_reminders.append({
                        "id": f"hnl_rel_battle|{carrier}|{y}-{m:02d}-{d:02d}",
                        "urgency": "battle_now",
                        "tag": f"🚨 {when_lbl}決戦！{carrier}",
                        "title": f"【本日/明日 ホノルル4席争奪戦】{y}年 {name} — {fmt_date_ja(open_d.isoformat())} {open_clock} 発売開始！",
                        "detail": f"対象出発基準: {fmt_date_ja(travel_d.isoformat())}（前後±2日のズラし日程も狙い目）。発売1分前にログイン＆検索条件入力済みで待機！",
                        "url": "https://www.ana.co.jp/ja/jp/amc/reference/tukau/award/int/" if "ANA" in carrier else "https://www.jal.co.jp/jp/ja/jalmile/use/jal/inter/",
                    })

    schedule_rows.sort(key=lambda x: x["jal_open_date"])
    return {
        "upcoming_releases": schedule_rows[:8],
        "active_reminders": active_reminders,
        "strategy_tips": [
            "【現実解①：2便分割（2席＋2席）】ANA A380 FLYING HONUは平会員の初期開放が1便2席のことも多いため、10月最終週や夏休み序盤（R期：片道42,500mi）を狙い、成田夜2便（NH182/NH184）または羽田便（NH186）へ『親1＋子1』ずつ同日2席＋2席で分けるのが最も現実的です。",
            "【現実解②：片道発券＆アメックス上限対策】ANA国際線は片道発券可能（L期40,000 / R期42,500 / H期67,500mi）。ただし日本アメックス→ANAは年4万mi上限があるため、4人往復（34万〜54万mi）を賄うにはVポイント（三井住友ANA 60%）やMarriott併用＋事前の『特典利用者登録』が必須です。",
            "【現実解③：Seats.aero他社マイル併用】Atmos(JAL/ハワイアン 60,000〜65,000mi)・Aeroplan(ANA 75,000mi)ならアメックス上限なし＆低燃油で4人分を一括移行可能。本アラートは平均よりお得な便（ビジ片道85,000mi以下・F115,000mi以下）だけを最優先メール通知し、割高便はサイト参考表示にとどめます。",
        ],
    }


def build_honolulu_watch(
    positive_hnl_prem_rows: list[dict[str, Any]],
    today: dt.date | None = None,
) -> dict[str, Any]:
    """
    Analyze all positive Japan <-> HNL/KOA Business & First rows (seats >= 2)
    into priority tiers + 360d/355d release calendar.
    """
    today = today or dt.date.today()

    # Compute live observed median miles per cabin (for transparent benchmark display)
    obs_miles_by_cab: dict[str, list[int]] = collections.defaultdict(list)
    for r in positive_hnl_prem_rows:
        if (r.get("miles") or 0) > 0:
            ck = "First" if "First" in (r.get("cabin") or "") else "Business"
            obs_miles_by_cab[ck].append(int(round(r["miles"])))
    live_avg_ow: dict[str, int] = {}
    for ck, vals in obs_miles_by_cab.items():
        if len(vals) >= 4:
            vals.sort()
            live_avg_ow[ck] = vals[len(vals) // 2]

    out_4_hol: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list) # (date, window) -> rows
    ret_4_hol: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)             # date -> rows
    out_2_hol: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list) # (date, window) -> rows (2+ seats)
    ret_2_hol: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list) # (date, window) -> rows (2+ seats)
    anytime_4: list[dict[str, Any]] = []

    for r in positive_hnl_prem_rows:
        orig, dest = r["origin"], r["dest"]
        seats = r.get("seats") or 0
        miles = r.get("miles") or 0
        if seats < 2 or miles <= 0:
            continue
        is_out = (orig in JAPAN_AIRPORTS and dest in HAWAII_AIRPORTS)
        is_ret = (orig in HAWAII_AIRPORTS and dest in JAPAN_AIRPORTS)
        if not (is_out or is_ret):
            continue
        try:
            d_obj = dt.date.fromisoformat(r["date"])
        except ValueError:
            continue
        hol_tag = holiday_window_plus_minus_3d(d_obj)

        if seats >= 4:
            if hol_tag:
                if is_out:
                    out_4_hol[(r["date"], hol_tag)].append(r)
                else:
                    ret_4_hol[r["date"]].append(r)
            else:
                anytime_4.append(_build_oneway_card(r, "通常期・先の日程", "anytime_4plus", live_avg_ow=live_avg_ow))

        if hol_tag:
            if is_out:
                out_2_hol[(r["date"], hol_tag)].append(r)
            else:
                ret_2_hol[(r["date"], hol_tag)].append(r)

    # Also capture returns inside holiday windows for round-trip pairing (even if return is 1-2d outside)
    all_ret_4: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in positive_hnl_prem_rows:
        if (r.get("seats") or 0) >= 4 and r["origin"] in HAWAII_AIRPORTS and r["dest"] in JAPAN_AIRPORTS:
            all_ret_4[r["date"]].append(r)

    # Tier 1: Round-trip 4+ seats during holiday +/- 3d (Late Oct requires Oct-only & Sat+Sun span)
    rt_4_cards: list[dict[str, Any]] = []
    for (od_s, hol_tag), outs in out_4_hol.items():
        od = dt.date.fromisoformat(od_s)
        best_o = min(outs, key=lambda x: (x["miles"], x["origin"] not in TOKYO_AIRPORTS))
        for nights in (4, 5, 6, 3, 7, 8, 9, 10):
            rd = od + dt.timedelta(days=nights)
            if "10月ラスト2週" in hol_tag:
                if rd.month != 10:
                    continue
                wds = {(od + dt.timedelta(days=i)).weekday() for i in range(nights + 1)}
                if not (5 in wds and 6 in wds):
                    continue
            rd_s = rd.isoformat()
            if rd_s in all_ret_4:
                best_r = min(all_ret_4[rd_s], key=lambda x: (x["miles"], x["dest"] not in TOKYO_AIRPORTS))
                rt_4_cards.append(_build_roundtrip_card(best_o, best_r, hol_tag, live_avg_ow=live_avg_ow))
                break

    # Tier 2: One-way 4+ seats during holiday +/- 3d (both outbound and return)
    ow_4_cards: list[dict[str, Any]] = []
    for (od_s, hol_tag), outs in out_4_hol.items():
        best_o = min(outs, key=lambda x: (x["miles"], x["origin"] not in TOKYO_AIRPORTS))
        ow_4_cards.append(_build_oneway_card(best_o, hol_tag, "oneway_4plus", live_avg_ow=live_avg_ow))
    for rd_s, rets in ret_4_hol.items():
        hol_tag = holiday_window_plus_minus_3d(dt.date.fromisoformat(rd_s)) or "長期休暇前後"
        best_r = min(rets, key=lambda x: (x["miles"], x["dest"] not in TOKYO_AIRPORTS))
        ow_4_cards.append(_build_oneway_card(best_r, hol_tag, "oneway_4plus", live_avg_ow=live_avg_ow))

    # Tier 3: Split 2+2 seats on same date during holiday +/- 3d (2 distinct flights/airports/carriers with >=2 seats each)
    split_cards: list[dict[str, Any]] = []
    for direction_lbl, bucket in (("往路（日本→ハワイ）", out_2_hol), ("復路（ハワイ→日本）", ret_2_hol)):
        for (d_s, hol_tag), rows in bucket.items():
            # Deduplicate by (origin, dest, product) so same flight listed in 2 partner programs is NOT double-counted!
            by_flight_bucket: dict[tuple[str, str, str], dict[str, Any]] = {}
            for r in rows:
                fk = (r["origin"], r["dest"], (r.get("product") or normalize_program(r["program"])).strip())
                if fk not in by_flight_bucket or r["miles"] < by_flight_bucket[fk]["miles"]:
                    by_flight_bucket[fk] = r
            distinct = sorted(by_flight_bucket.values(), key=lambda x: (x["miles"], -x["seats"]))
            if len(distinct) >= 2:
                a, b = distinct[0], distinct[1]
                # Only surface as split_2plus2 when neither leg alone already had 4 seats (otherwise Tier 2 covers it)
                if max(a["seats"], b["seats"]) < 4:
                    m4 = int(round(a["miles"])) * 2 + int(round(b["miles"])) * 2
                    m1 = int(round(m4 / 4))
                    cab_comb = f"{a['cabin']} + {b['cabin']}" if a["cabin"] != b["cabin"] else a["cabin"]
                    deal = classify_hnl_deal(cab_comb, m1, is_roundtrip=False, live_avg_ow=live_avg_ow)
                    prog_a = normalize_program(a["program"])
                    prog_b = normalize_program(b["program"])
                    pa = calc_all_currencies(prog_a, int(round(a["miles"])) * 2)
                    pb = calc_all_currencies(prog_b, int(round(b["miles"])) * 2)
                    split_score = 92.0 if deal["deal_tier"] == "super_deal" else (78.0 if deal["deal_tier"] == "good_deal" else 20.0)
                    split_cards.append({
                        "fingerprint": f"hnl_vip|split22|{direction_lbl}|{d_s}|{a['origin']}-{a['dest']}|{b['origin']}-{b['dest']}",
                        "tier": "split_2plus2",
                        "tier_label": "💡 同日2席＋2席（2便分割で4人全員ビジネス以上）",
                        "window_tag": hol_tag,
                        "direction": direction_lbl,
                        "origin": a["origin"],
                        "dest": a["dest"],
                        "origin_ja": f"{AIRPORT_NAMES_JA.get(a['origin'], a['origin'])} / {AIRPORT_NAMES_JA.get(b['origin'], b['origin'])}",
                        "dest_ja": f"{AIRPORT_NAMES_JA.get(a['dest'], a['dest'])} / {AIRPORT_NAMES_JA.get(b['dest'], b['dest'])}",
                        "date": d_s,
                        "date_ja": fmt_date_ja(d_s),
                        "cabin": cab_comb,
                        "product": f"{a.get('product') or prog_a}({int(a['seats'])}席) ＋ {b.get('product') or prog_b}({int(b['seats'])}席)",
                        "program": prog_a if prog_a == prog_b else f"{prog_a} / {prog_b}",
                        "flagship_badge": "💡 同日2+2便分割 4席確保可能",
                        "seats": int(a["seats"]) + int(b["seats"]),
                        "miles_1p": m1,
                        "miles_4p": m4,
                        "tax_jpy_4p": None,
                        "amex_4p": (pa.get("amex_best") + pb.get("amex_best")) if (pa.get("amex_best") and pb.get("amex_best")) else None,
                        "mb_4p": (pa.get("mb_points") + pb.get("mb_points")) if (pa.get("mb_points") and pb.get("mb_points")) else None,
                        "vpt_4p": (pa.get("vpoint_best") + pb.get("vpoint_best")) if (pa.get("vpoint_best") and pb.get("vpoint_best")) else None,
                        "est_cash_4p": None,
                        "cpp_jpy": None,
                        "flight": f"{a.get('flight') or a['origin']+'-'+a['dest']} ＋ {b.get('flight') or b['origin']+'-'+b['dest']}",
                        "aircraft": "",
                        "dep_time": "",
                        "arr_time": "",
                        "stops": None,
                        "availability_id": a.get("availability_id") or "",
                        "booking_url": (PROGRAMS.get(prog_a) or {}).get("booking_url", ""),
                        "score": split_score,
                        "trip_enriched": False,
                        **deal,
                    })

    rt_4_cards.sort(key=lambda x: (not x["alert_eligible"], -x["score"], x["rt_miles_1p"], x["out_date"]))
    ow_4_cards.sort(key=lambda x: (not x["alert_eligible"], -x["score"], x["miles_1p"], x["date"]))
    split_cards.sort(key=lambda x: (not x["alert_eligible"], -x["score"], x["miles_4p"], x["date"]))
    anytime_4.sort(key=lambda x: (not x["alert_eligible"], -x["score"], x["miles_1p"], x["date"]))

    # Deduplicate anytime_4 to distinct (origin, dest, cabin, program, month)
    anytime_curated: list[dict[str, Any]] = []
    seen_any: set[tuple[str, str, str, str, str]] = set()
    for c in anytime_4:
        k = (c["origin"], c["dest"], c["cabin"], c["program"], c["date"][:7])
        if k not in seen_any:
            seen_any.add(k)
            anytime_curated.append(c)
            if len(anytime_curated) >= 12:
                break

    release_cal = compute_hnl_release_calendar(today)
    all_hol = rt_4_cards + ow_4_cards + split_cards
    alert_eligible_hits = sum(1 for x in all_hol if x.get("alert_eligible"))
    display_only_hits = sum(1 for x in all_hol if not x.get("alert_eligible"))

    return {
        "benchmarks": {
            "business_avg_ow": HNL_BENCHMARK_OW["Business"]["avg"],
            "business_alert_max_ow": HNL_BENCHMARK_OW["Business"]["alert_max"],
            "business_super_max_ow": HNL_BENCHMARK_OW["Business"]["super_max"],
            "first_avg_ow": HNL_BENCHMARK_OW["First"]["avg"],
            "first_alert_max_ow": HNL_BENCHMARK_OW["First"]["alert_max"],
            "first_super_max_ow": HNL_BENCHMARK_OW["First"]["super_max"],
            "live_median_ow": live_avg_ow,
        },
        "counts": {
            "roundtrip_4plus": len(rt_4_cards),
            "oneway_4plus": len(ow_4_cards),
            "split_2plus2": len(split_cards),
            "anytime_4plus": len(anytime_4),
            "total_holiday_hits": len(all_hol),
            "alert_eligible_hits": alert_eligible_hits,
            "display_only_hits": display_only_hits,
        },
        "roundtrip_4plus": rt_4_cards[:12],
        "oneway_4plus": ow_4_cards[:16],
        "split_2plus2": split_cards[:12],
        "anytime_4plus": anytime_curated,
        "release_calendar": release_cal,
    }


def enrich_honolulu_with_trips(
    honolulu_watch: dict[str, Any],
    api_key: str,
    max_calls: int = 12,
) -> int:
    """Enrich top Honolulu VIP hits first via `/partnerapi/trips/{id}`."""
    if not api_key or max_calls <= 0:
        return 0
    calls = 0
    cache: dict[str, dict[str, Any] | None] = {}

    def lookup(avail_id: str, cabin: str, min_seats: int) -> dict[str, Any] | None:
        nonlocal calls
        if not avail_id or calls >= max_calls:
            return None
        if avail_id in cache:
            return cache[avail_id]
        try:
            det, _ = fetch_trip_details(api_key, avail_id, cabin.split("/")[0], min_seats=min_seats, prefer_evening=False)
            calls += 1
            cache[avail_id] = det
            time.sleep(0.2)
            return det
        except Exception as exc:
            print(f"WARN: Honolulu /trips lookup failed for {avail_id}: {exc}", file=sys.stderr)
            cache[avail_id] = None
            return None

    for card in (honolulu_watch.get("roundtrip_4plus") or [])[:4]:
        od = lookup(card.get("out_avail_id", ""), card["cabin"], 4)
        rd = lookup(card.get("ret_avail_id", ""), card["cabin"], 4)
        if od:
            card["out_flight"] = od["flight"] or card["out_flight"]
            card["out_aircraft"] = od["aircraft"] or card["out_aircraft"]
            card["out_dep_time"] = od["dep_time"] or card["out_dep_time"]
            card["out_stops"] = od["stops"]
            if od["booking_link"]:
                card["booking_url"] = od["booking_link"]
            card["flagship_badge"] = _detect_hnl_badge(card["product"], card["out_aircraft"], card["out_flight"], card["cabin"].split("/")[0])
            card["trip_enriched"] = True
        if rd:
            card["ret_flight"] = rd["flight"] or card["ret_flight"]
            card["ret_aircraft"] = rd["aircraft"] or card["ret_aircraft"]
            card["ret_dep_time"] = rd["dep_time"] or card["ret_dep_time"]
            card["ret_stops"] = rd["stops"]
            card["trip_enriched"] = True

    for key in ("oneway_4plus", "anytime_4plus"):
        for card in (honolulu_watch.get(key) or [])[:5]:
            det = lookup(card.get("availability_id", ""), card["cabin"], 4)
            if det:
                card["flight"] = det["flight"] or card["flight"]
                card["aircraft"] = det["aircraft"] or card["aircraft"]
                card["dep_time"] = det["dep_time"] or card["dep_time"]
                card["arr_time"] = det["arr_time"] or card["arr_time"]
                card["stops"] = det["stops"]
                if det["booking_link"]:
                    card["booking_url"] = det["booking_link"]
                card["flagship_badge"] = _detect_hnl_badge(card["product"], card["aircraft"], card["flight"], card["cabin"])
                card["trip_enriched"] = True
    return calls
