#!/usr/bin/env python3
"""
Family Calendar & Rare First Class (2+ Seats) Matcher + Seats.aero `/trips` Enricher
+ Daily & Release-Window Sniper Email Push Engine.

Matches verified positive award availability across 4 alert channels:
  1. fri_sun        : 4+ seats round-trip, Friday outbound -> Sunday return (highlights after-work Fri >=17:00 nonstop!)
  2. late_oct       : 4+ seats round-trip in the last 2 weeks of October (Oct 18 - Oct 31, spanning Sat & Sun)
  3. long_holidays  : 4+ seats round-trip during Japanese long holidays (GW, Summer/Obon, SW, New Year, Spring Break, 3-day weekends)
  4. rare_first_duo : 2+ seats verified First Class on iconic flagship cabins (ANA FLYING HONU/THE Suite, JAL A350-1000/B77W, SQ A380 Suites, Etihad A380 Apartment, LH B747-8, Emirates, Cathay, etc.)

When `SEATS_AERO_API_KEY` is provided, calls `GET /partnerapi/trips/{id}` on the top candidates
(budget-capped via `max_trip_calls`) to populate exact departure/arrival times, nonstop status,
flight numbers, aircraft codes, flagship seat badges, and direct booking links.
"""

from __future__ import annotations
import argparse
import base64
import collections
import datetime as dt
import gzip
import html
import json
import os
import re
import smtplib
import ssl
import sys
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from editorial_catalog import AIRPORT_NAMES_JA
from point_optimizer import PROGRAMS, calc_all_currencies, estimate_cash_and_cpp, normalize_program, tax_to_jpy
from solaseed_watch import get_solaseed_comparison
from sync_seats_aero import fetch_trip_details

METRO_MAP: dict[str, str] = {
    "HND": "TYO", "NRT": "TYO",
    "KIX": "OSA", "ITM": "OSA",
    "NGO": "NGO",
    "FUK": "FUK",
    "CTS": "CTS",
    "OKA": "OKA", "ISG": "ISG", "MMY": "MMY", "KOJ": "KOJ",
}
METRO_LABELS: dict[str, str] = {
    "TYO": "東京(羽田/成田)",
    "OSA": "大阪(関空/伊丹)",
    "NGO": "中部(セントレア)",
    "FUK": "福岡",
    "CTS": "札幌(新千歳)",
    "OKA": "沖縄(那覇)",
    "ISG": "石垣",
    "MMY": "宮古",
    "KOJ": "鹿児島",
}
JAPAN_AIRPORTS = set(METRO_MAP.keys()) | {
    "SDJ", "HIJ", "KMJ", "MYJ", "TAK", "KMI", "OIT", "NGS", "KMQ", "TOY",
}
TOKYO_AIRPORTS = {"HND", "NRT"}
NEAR_ASIA = {"ICN", "GMP", "PUS", "TPE", "TSA", "KHH", "HKG", "MFM", "PVG", "SHA", "PEK", "PKX", "GUM", "MNL"}
SE_ASIA = {"SIN", "BKK", "KUL", "DPS", "SGN", "HAN", "DAD"}
MID_PACIFIC = {"HNL", "KOA", "SYD", "MEL", "BNE", "AKL"}

WEEKDAY_JA = ["月", "火", "水", "木", "金", "土", "日"]

# Verified Japanese Monday national holidays (2026-2028) for 3-day weekend matching
JAPAN_MONDAY_HOLIDAYS: dict[str, str] = {
    "2026-01-12": "成人の日3連休",
    "2026-02-23": "天皇誕生日3連休",
    "2026-07-20": "海の日3連休",
    "2026-09-21": "敬老の日連休",
    "2026-10-12": "スポーツの日3連休",
    "2026-11-23": "勤労感謝の日3連休",
    "2027-01-11": "成人の日3連休",
    "2027-03-22": "春分の日振替3連休",
    "2027-07-19": "海の日3連休",
    "2027-09-20": "敬老の日連休",
    "2027-10-11": "スポーツの日3連休",
    "2028-01-10": "成人の日3連休",
    "2028-07-17": "海の日3連休",
    "2028-09-18": "敬老の日連休",
    "2028-10-09": "スポーツの日3連休",
}


def metro_of(airport: str) -> str:
    return METRO_MAP.get(airport, airport)


def dest_region(dest: str) -> str:
    if dest in JAPAN_AIRPORTS:
        return "domestic"
    if dest in NEAR_ASIA:
        return "near_asia"
    if dest in SE_ASIA:
        return "se_asia"
    if dest in MID_PACIFIC:
        return "mid_pacific"
    return "long_haul"


def parse_clock_hour(raw: str) -> tuple[str, int | None]:
    """Parse HH:MM and hour int from ISO or raw departure timestamp strings."""
    if not raw:
        return "", None
    m = re.search(r"(?:T|\s|^)(\d{1,2}):(\d{2})", str(raw))
    if not m:
        return "", None
    hh = int(m.group(1))
    mm = m.group(2)
    if 0 <= hh <= 23:
        return f"{hh:02d}:{mm}", hh
    return "", None


def detect_flagship_badge(
    product: str,
    aircraft: str,
    flight: str,
    origin: str,
    dest: str,
    cabin: str,
) -> str:
    """Identify iconic First/Business products from carrier, aircraft, flight number, and route."""
    prod_u = (product or "").upper()
    ac_u = (aircraft or "").upper()
    fl_u = (flight or "").upper()
    pair = {origin.upper(), dest.upper()}
    cab = (cabin or "").strip()

    is_a380 = any(k in ac_u for k in ("380", "388", "A38"))
    is_35k = any(k in ac_u for k in ("35K", "350-1000", "A35K", "351"))
    is_77w = any(k in ac_u for k in ("77W", "777-300", "B77W", "773"))
    is_748 = any(k in ac_u for k in ("748", "74H", "747-8", "B748"))
    is_a350 = "350" in ac_u or "359" in ac_u or is_35k

    # ANA
    if "ANA" in prod_u or fl_u.startswith("NH"):
        if is_a380 or ("HNL" in pair and ("NH182" in fl_u or "NH184" in fl_u or "NH181" in fl_u or "NH183" in fl_u or cab == "First")):
            return "🐢 ANA A380 FLYING HONU"
        if is_77w and cab == "First":
            return "✨ ANA THE Suite"
        if is_77w and cab == "Business":
            return "✨ ANA THE Room"
        if cab == "First":
            return "✨ ANA First Class"

    # JAL
    if "JAL" in prod_u or fl_u.startswith("JL"):
        if is_35k:
            return f"🇯🇵 JAL A350-1000 新旗艦{cab}"
        if is_77w and cab == "First":
            return "🇯🇵 JAL B77W First"
        if cab == "First" and pair & {"JFK", "DFW", "LHR", "CDG", "LAX"}:
            return "🇯🇵 JAL 長距離ファースト"
        if cab == "First":
            return "🇯🇵 JAL First Class"

    # Singapore Airlines
    if "SINGAPORE" in prod_u or fl_u.startswith("SQ"):
        if is_a380 and cab == "First":
            return "👑 SQ A380 Suites"
        if cab == "First" and pair & {"SYD", "AKL", "LHR", "FRA", "ZRH", "HKG", "DEL", "BOM", "PVG"}:
            return "👑 SQ A380 Suites / First"
        if is_a380 and cab == "Business":
            return "🇸🇬 SQ A380 Business"
        if cab == "First":
            return "👑 SQ First Class"

    # Etihad
    if "ETIHAD" in prod_u or fl_u.startswith("EY"):
        if is_a380 and cab == "First":
            return "🕌 Etihad A380 Apartment"
        if cab == "First" and pair & {"LHR", "CDG", "JFK", "SIN"}:
            return "🕌 Etihad First Apartment候補"
        if cab == "First":
            return "🕌 Etihad First"

    # Lufthansa
    if "LUFTHANSA" in prod_u or fl_u.startswith("LH"):
        if is_748 and cab == "First":
            return "✈️ LH B747-8 機首First"
        if is_a350 and cab == "First":
            return "✈️ LH Allegris First候補"
        if cab == "First":
            return "✈️ Lufthansa First"

    # Emirates
    if "EMIRATES" in prod_u or fl_u.startswith("EK"):
        if is_a380 and cab == "First":
            return "🚿 Emirates A380 Shower First"
        if is_77w and cab == "First":
            return "💎 Emirates B77W First"
        if cab == "First":
            return "🚿 Emirates First"

    # Cathay Pacific
    if "CATHAY" in prod_u or fl_u.startswith("CX"):
        if cab == "First":
            return "💎 Cathay Pacific First"
        if is_77w and cab == "Business":
            return "💎 Cathay Aria/B77W Business"

    # Qatar Airways
    if "QATAR" in prod_u or fl_u.startswith("QR"):
        if cab == "First":
            return "🏆 Qatar Airways First"
        if cab == "Business" and (is_35k or is_77w or pair & {"HND", "NRT", "MLE", "SEZ", "LHR", "CDG"}):
            return "🏆 Qatar Qsuite 候補"

    # Other rare First
    if cab == "First":
        if "SWISS" in prod_u or fl_u.startswith("LX"):
            return "🇨🇭 SWISS First"
        if "QANTAS" in prod_u or fl_u.startswith("QF"):
            return "🦘 Qantas A380 First"
        if "THAI" in prod_u or fl_u.startswith("TG"):
            return "🇹🇭 Thai Royal First"
        if "AIR FRANCE" in prod_u or fl_u.startswith("AF"):
            return "🇫🇷 Air France La Première"
        if "BRITISH" in prod_u or fl_u.startswith("BA"):
            return "🇬🇧 British Airways First"
        return f"🥂 {product} First"

    return ""


def max_recommended_rt_miles(dest: str, cabin: str) -> int:
    reg = dest_region(dest)
    if reg == "domestic":
        # Domestic Japan: Economy ONLY, judged strictly by minimum miles (e.g., UA 12k RT / AA・Atmos 15k RT)
        return 20_000 if cabin == "Economy" else 0
    if cabin == "First":
        return 450_000
    if cabin == "Business":
        return {
            "near_asia": 120_000,
            "se_asia": 210_000,
            "mid_pacific": 240_000,
            "long_haul": 320_000,
        }[reg]
    if cabin == "Premium Economy":
        return {
            "near_asia": 75_000,
            "se_asia": 120_000,
            "mid_pacific": 150_000,
            "long_haul": 190_000,
        }[reg]
    return {
        "near_asia": 45_000,
        "se_asia": 65_000,
        "mid_pacific": 95_000,
        "long_haul": 115_000,
    }[reg]


HOLIDAY_PERIOD_SPECS: list[tuple[str, str]] = [
    ("spring", "🌸 春休み (3/20〜4/5)"),
    ("gw", "🎏 ゴールデンウィーク (4/27〜5/6)"),
    ("summer", "🌻 夏休み (7/25〜8/31・お盆除く)"),
    ("obon", "🏮 お盆ピーク (8/8〜8/17)"),
    ("sw", "🍁 シルバーウィーク (9/17〜9/25)"),
    ("newyear", "🎍 年末年始 (12/20〜1/5)"),
    ("three_day", "🗓 3連休 (月曜祝日)"),
]
HOLIDAY_PERIOD_LABELS: dict[str, str] = dict(HOLIDAY_PERIOD_SPECS)


def holiday_period_key(window_tag: str) -> str:
    if "春休み" in window_tag:
        return "spring"
    if "ゴールデンウィーク" in window_tag or window_tag == "GW":
        return "gw"
    if "お盆" in window_tag:
        return "obon"
    if "夏休み" in window_tag:
        return "summer"
    if "シルバーウィーク" in window_tag or window_tag == "SW":
        return "sw"
    if "年末年始" in window_tag:
        return "newyear"
    return "three_day"


def long_holiday_label(out_d: dt.date, ret_d: dt.date) -> str | None:
    m, day = out_d.month, out_d.day
    if (m == 4 and day >= 27) or (m == 5 and day <= 6):
        return "ゴールデンウィーク"
    if m == 8 and 8 <= day <= 17:
        return "お盆ピーク"
    if (m == 7 and day >= 25) or (m == 8 and day <= 31):
        return "夏休み(7/25-8/31)"
    if m == 9 and 17 <= day <= 25:
        return "シルバーウィーク"
    if (m == 12 and day >= 20) or (m == 1 and day <= 5):
        return "年末年始(12/20-1/5)"
    if (m == 3 and day >= 20) or (m == 4 and day <= 5):
        return "春休み(3/20-4/5)"
    ret_iso = ret_d.isoformat()
    if ret_iso in JAPAN_MONDAY_HOLIDAYS and (ret_d - out_d).days in (2, 3):
        return JAPAN_MONDAY_HOLIDAYS[ret_iso]
    return None


def spans_sat_and_sun(out_d: dt.date, ret_d: dt.date) -> bool:
    """True if the inclusive travel window [out_d, ret_d] covers both Saturday(5) and Sunday(6)."""
    days = (ret_d - out_d).days
    if days < 1:
        return False
    wds = {(out_d + dt.timedelta(days=i)).weekday() for i in range(days + 1)}
    return 5 in wds and 6 in wds


def is_late_oct_window(out_d: dt.date, ret_d: dt.date) -> bool:
    """Strictly the last 2 weeks of October (Oct 18 - Oct 31, no November dates) AND must span Sat & Sun."""
    if out_d.month != 10 or ret_d.month != 10:
        return False
    if not (18 <= out_d.day <= 31 and 18 <= ret_d.day <= 31):
        return False
    if not (2 <= (ret_d - out_d).days <= 10):
        return False
    return spans_sat_and_sun(out_d, ret_d)


def fmt_date_ja(iso_date: str) -> str:
    d = dt.date.fromisoformat(iso_date)
    return f"{d.strftime('%Y/%m/%d')}({WEEKDAY_JA[d.weekday()]})"


def build_pair_record(
    category: str,
    window_tag: str,
    metro: str,
    dest: str,
    out_row: dict[str, Any],
    ret_row: dict[str, Any],
) -> dict[str, Any]:
    out_d = dt.date.fromisoformat(out_row["date"])
    ret_d = dt.date.fromisoformat(ret_row["date"])
    nights = (ret_d - out_d).days
    cabin = out_row["cabin"]
    prog = normalize_program(out_row["program"])
    prog_ret = normalize_program(ret_row["program"])

    out_miles = int(round(out_row["miles"]))
    ret_miles = int(round(ret_row["miles"]))
    rt_miles_1p = out_miles + ret_miles
    rt_miles_4p = rt_miles_1p * 4

    out_seats = int(round(out_row["seats"]))
    ret_seats = int(round(ret_row["seats"]))
    min_seats = min(out_seats, ret_seats)

    out_tax_jpy = tax_to_jpy(out_row.get("taxes"), out_row.get("currency")) or 0
    ret_tax_jpy = tax_to_jpy(ret_row.get("taxes"), ret_row.get("currency")) or 0
    rt_tax_jpy_1p = out_tax_jpy + ret_tax_jpy
    rt_tax_jpy_4p = rt_tax_jpy_1p * 4

    if prog == prog_ret:
        pts_1p = calc_all_currencies(prog, rt_miles_1p)
        pts_4p = calc_all_currencies(prog, rt_miles_4p)
    else:
        p_o1 = calc_all_currencies(prog, out_miles)
        p_r1 = calc_all_currencies(prog_ret, ret_miles)
        p_o4 = calc_all_currencies(prog, out_miles * 4)
        p_r4 = calc_all_currencies(prog_ret, ret_miles * 4)
        pts_1p = {
            "amex_best": (p_o1.get("amex_best") + p_r1.get("amex_best")) if (p_o1.get("amex_best") and p_r1.get("amex_best")) else None,
            "mb_points": (p_o1.get("mb_points") + p_r1.get("mb_points")) if (p_o1.get("mb_points") and p_r1.get("mb_points")) else None,
            "vpoint_best": (p_o1.get("vpoint_best") + p_r1.get("vpoint_best")) if (p_o1.get("vpoint_best") and p_r1.get("vpoint_best")) else None,
            "transfer_tier": p_o1.get("transfer_tier", ""),
        }
        pts_4p = {
            "amex_best": (p_o4.get("amex_best") + p_r4.get("amex_best")) if (p_o4.get("amex_best") and p_r4.get("amex_best")) else None,
            "mb_points": (p_o4.get("mb_points") + p_r4.get("mb_points")) if (p_o4.get("mb_points") and p_r4.get("mb_points")) else None,
            "vpoint_best": (p_o4.get("vpoint_best") + p_r4.get("vpoint_best")) if (p_o4.get("vpoint_best") and p_r4.get("vpoint_best")) else None,
        }

    v_out = estimate_cash_and_cpp(out_row["origin"], dest, cabin, out_miles, out_tax_jpy)
    v_ret = estimate_cash_and_cpp(dest, ret_row["dest"], cabin, ret_miles, ret_tax_jpy)
    est_cash_rt_1p = (v_out.get("cash_ref_jpy") or 0) + (v_ret.get("cash_ref_jpy") or 0)
    cpp = round((est_cash_rt_1p - rt_tax_jpy_1p) / rt_miles_1p, 2) if (est_cash_rt_1p > rt_tax_jpy_1p and rt_miles_1p > 0) else None

    out_dep_time, out_dep_h = parse_clock_hour(out_row.get("departs_raw") or "")
    out_arr_time, _ = parse_clock_hour(out_row.get("arrives_raw") or "")
    ret_dep_time, _ = parse_clock_hour(ret_row.get("departs_raw") or "")
    ret_arr_time, _ = parse_clock_hour(ret_row.get("arrives_raw") or "")

    out_stops = 0 if str(out_row.get("direct_avail") or "").lower() == "true" else None
    ret_stops = 0 if str(ret_row.get("direct_avail") or "").lower() == "true" else None
    if out_stops is None and out_row.get("flight") and "," not in str(out_row.get("flight")):
        out_stops = 0
    if ret_stops is None and ret_row.get("flight") and "," not in str(ret_row.get("flight")):
        ret_stops = 0

    is_domestic_rt = (out_row["origin"] in JAPAN_AIRPORTS and dest in JAPAN_AIRPORTS)
    after_work_fri = bool(category == "fri_sun" and out_dep_h is not None and out_dep_h >= 17 and (out_stops in (0, None)))
    flagship = (
        f"💴 国内最小マイル({rt_miles_1p:,}mi往復)"
        if (is_domestic_rt and rt_miles_1p <= 15_000)
        else detect_flagship_badge(
            out_row.get("product") or prog,
            out_row.get("aircraft") or ret_row.get("aircraft") or "",
            out_row.get("flight") or ret_row.get("flight") or "",
            out_row["origin"],
            dest,
            cabin,
        )
    )

    if is_domestic_rt:
        # Domestic Japan: judge strictly by minimum miles (Economy only)
        min_mile_bonus = (
            48 if rt_miles_1p <= 12_000
            else (40 if rt_miles_1p <= 15_000 else (30 if rt_miles_1p <= 18_000 else 20))
        )
        # Continuous tie-breaker so lower miles ALWAYS rank higher among domestic options
        min_mile_bonus += max(0.0, (20_000 - rt_miles_1p) / 800.0)
        cabin_bonus = min_mile_bonus
        affordability_bonus = 14
    else:
        cabin_bonus = {"First": 45, "Business": 32, "Premium Economy": 16, "Economy": 10}.get(cabin, 5)
        affordability_bonus = 14 if rt_miles_1p <= 130_000 else (8 if rt_miles_1p <= 170_000 else 0)
    tax_bonus = 14 if (rt_tax_jpy_1p <= 20_000) else (6 if rt_tax_jpy_1p <= 45_000 else 0)
    seat_bonus = min(min_seats, 9) * 1.2
    cpp_bonus = min((cpp or 2.0) * 3.0, 22)
    metro_bonus = 5 if metro in ("TYO", "OSA") else 0
    window_bonus = 10 if window_tag in ("お盆ピーク", "ゴールデンウィーク", "年末年始(12/20-1/5)", "春休み(3/20-4/5)", "夏休み(7/25-8/31)", "10月ラスト2週(土日挟み)", "金曜発→日曜戻") else 4
    same_prog_bonus = 5 if prog == prog_ret else 0
    after_work_bonus = 18 if after_work_fri else 0
    direct_bonus = 6 if (out_stops == 0 and ret_stops == 0) else 0
    flagship_bonus = 8 if flagship else 0
    score = round(
        cabin_bonus + tax_bonus + seat_bonus + cpp_bonus + affordability_bonus
        + metro_bonus + window_bonus + same_prog_bonus + after_work_bonus + direct_bonus + flagship_bonus,
        1,
    )

    prog_info = PROGRAMS.get(prog)
    dest_ja = AIRPORT_NAMES_JA.get(dest, dest)
    metro_ja = METRO_LABELS.get(metro, metro)
    fingerprint = f"{category}|{metro}|{dest}|{out_row['date']}|{ret_row['date']}|{cabin}|{prog}"

    return {
        "fingerprint": fingerprint,
        "category": category,
        "window_tag": window_tag,
        "metro": metro,
        "metro_ja": metro_ja,
        "out_origin": out_row["origin"],
        "ret_dest": ret_row["dest"],
        "dest": dest,
        "dest_ja": dest_ja,
        "is_domestic": dest in JAPAN_AIRPORTS,
        "out_date": out_row["date"],
        "ret_date": ret_row["date"],
        "out_date_ja": fmt_date_ja(out_row["date"]),
        "ret_date_ja": fmt_date_ja(ret_row["date"]),
        "nights": nights,
        "cabin": cabin,
        "product": out_row.get("product") or prog,
        "program": prog if prog == prog_ret else f"{prog} / {prog_ret}",
        "out_miles": out_miles,
        "ret_miles": ret_miles,
        "rt_miles_1p": rt_miles_1p,
        "rt_miles_4p": rt_miles_4p,
        "out_seats": out_seats,
        "ret_seats": ret_seats,
        "min_seats": min_seats,
        "rt_tax_jpy_1p": rt_tax_jpy_1p if rt_tax_jpy_1p > 0 else None,
        "rt_tax_jpy_4p": rt_tax_jpy_4p if rt_tax_jpy_4p > 0 else None,
        "amex_1p": pts_1p.get("amex_best"),
        "amex_4p": pts_4p.get("amex_best"),
        "mb_1p": pts_1p.get("mb_points"),
        "mb_4p": pts_4p.get("mb_points"),
        "vpt_1p": pts_1p.get("vpoint_best"),
        "vpt_4p": pts_4p.get("vpoint_best"),
        "transfer_category": pts_1p.get("transfer_tier", ""),
        "est_cash_rt_1p": est_cash_rt_1p if est_cash_rt_1p > 0 else None,
        "cpp_jpy": cpp,
        "score": score,
        "booking_url": prog_info.get("booking_url", "") if isinstance(prog_info, dict) else getattr(prog_info, "booking_url", ""),
        "out_flight": out_row.get("flight") or "",
        "ret_flight": ret_row.get("flight") or "",
        "out_aircraft": out_row.get("aircraft") or "",
        "ret_aircraft": ret_row.get("aircraft") or "",
        "out_dep_time": out_dep_time,
        "out_arr_time": out_arr_time,
        "ret_dep_time": ret_dep_time,
        "ret_arr_time": ret_arr_time,
        "out_stops": out_stops,
        "ret_stops": ret_stops,
        "after_work_fri": after_work_fri,
        "flagship_badge": flagship,
        "out_avail_id": out_row.get("availability_id") or "",
        "ret_avail_id": ret_row.get("availability_id") or "",
        "trip_enriched": False,
        "solaseed_ref": get_solaseed_comparison(dest, out_row["date"], rt_miles_1p) if is_domestic_rt else None,
    }


def extract_family_calendar_deals(
    positive_jp_rows: list[dict[str, Any]],
    min_seats: int = 4,
) -> dict[str, Any]:
    out_idx: dict[tuple[str, str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    ret_idx: dict[tuple[str, str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)

    for r in positive_jp_rows:
        seats = r.get("seats") or 0
        miles = r.get("miles") or 0
        if seats < min_seats or miles <= 0:
            continue
        orig = r["origin"]
        dest = r["dest"]
        cab = r["cabin"]
        d_s = r["date"]
        if not d_s:
            continue
        orig_jp = orig in JAPAN_AIRPORTS
        dest_jp = dest in JAPAN_AIRPORTS
        if orig_jp and not dest_jp:
            out_idx[(metro_of(orig), dest, cab, d_s)].append(r)
        elif dest_jp and not orig_jp:
            ret_idx[(metro_of(dest), orig, cab, d_s)].append(r)
        elif orig_jp and dest_jp and metro_of(orig) != metro_of(dest):
            # Domestic Japan: Economy ONLY AND strictly HND/NRT outbound -> domestic dest -> HND/NRT return
            if cab != "Economy":
                continue
            if orig in TOKYO_AIRPORTS and dest not in TOKYO_AIRPORTS:
                out_idx[("TYO", dest, cab, d_s)].append(r)
            elif dest in TOKYO_AIRPORTS and orig not in TOKYO_AIRPORTS:
                ret_idx[("TYO", orig, cab, d_s)].append(r)

    def pick_best_pair(outs: list[dict[str, Any]], rets: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        by_prog_out: dict[str, dict[str, Any]] = {}
        for o in outs:
            p = normalize_program(o["program"])
            if p not in by_prog_out or o["miles"] < by_prog_out[p]["miles"]:
                by_prog_out[p] = o
        by_prog_ret: dict[str, dict[str, Any]] = {}
        for r in rets:
            p = normalize_program(r["program"])
            if p not in by_prog_ret or r["miles"] < by_prog_ret[p]["miles"]:
                by_prog_ret[p] = r
        common = set(by_prog_out.keys()) & set(by_prog_ret.keys())
        if common:
            best_p = min(common, key=lambda p: by_prog_out[p]["miles"] + by_prog_ret[p]["miles"])
            return by_prog_out[best_p], by_prog_ret[best_p]
        return min(outs, key=lambda x: x["miles"]), min(rets, key=lambda x: x["miles"])

    fri_sun_raw: list[dict[str, Any]] = []
    late_oct_raw: list[dict[str, Any]] = []
    long_hol_raw: list[dict[str, Any]] = []

    for (metro, dest, cab, od_s), outs in out_idx.items():
        try:
            od = dt.date.fromisoformat(od_s)
        except ValueError:
            continue
        max_rt = max_recommended_rt_miles(dest, cab)

        if od.weekday() == 4:
            rd_s = (od + dt.timedelta(days=2)).isoformat()
            rets = ret_idx.get((metro, dest, cab, rd_s))
            if rets:
                bo, br = pick_best_pair(outs, rets)
                if bo["miles"] + br["miles"] <= max_rt:
                    fri_sun_raw.append(build_pair_record("fri_sun", "金曜発→日曜戻", metro, dest, bo, br))

        if od.month == 10 and 18 <= od.day <= 29:
            for nights in (4, 5, 3, 2, 6, 7, 8, 9, 10):
                rd = od + dt.timedelta(days=nights)
                if not is_late_oct_window(od, rd):
                    continue
                rets = ret_idx.get((metro, dest, cab, rd.isoformat()))
                if rets:
                    bo, br = pick_best_pair(outs, rets)
                    if bo["miles"] + br["miles"] <= max_rt:
                        late_oct_raw.append(build_pair_record("late_oct", "10月ラスト2週(土日挟み)", metro, dest, bo, br))
                        break

        for nights in (4, 5, 6, 3, 2, 7, 8, 9):
            rd = od + dt.timedelta(days=nights)
            h_lbl = long_holiday_label(od, rd)
            if not h_lbl:
                continue
            if nights == 2 and "3連休" not in h_lbl and od.weekday() != 4:
                continue
            rets = ret_idx.get((metro, dest, cab, rd.isoformat()))
            if rets:
                bo, br = pick_best_pair(outs, rets)
                if bo["miles"] + br["miles"] <= max_rt:
                    long_hol_raw.append(build_pair_record("long_holidays", h_lbl, metro, dest, bo, br))
                    break

    def curate_top(items: list[dict[str, Any]], max_per_route: int = 3, limit: int = 24) -> list[dict[str, Any]]:
        ranked = sorted(items, key=lambda x: (-x["score"], x["rt_miles_1p"], x["out_date"]))
        buckets: dict[tuple[str, str, str, str], list[dict[str, Any]]] = collections.OrderedDict()
        for it in ranked:
            rk = (it["window_tag"], it["metro"], it["dest"], it["cabin"])
            if rk not in buckets:
                buckets[rk] = []
            if len(buckets[rk]) < max_per_route:
                if all(abs((dt.date.fromisoformat(it["out_date"]) - dt.date.fromisoformat(x["out_date"])).days) >= 3 for x in buckets[rk]):
                    buckets[rk].append(it)
        out: list[dict[str, Any]] = []
        for slot in range(max_per_route):
            for grp in buckets.values():
                if slot < len(grp):
                    out.append(grp[slot])
                    if len(out) >= limit:
                        return out
        return out

    fri_sun = curate_top(fri_sun_raw, max_per_route=3, limit=20)
    late_oct = curate_top(late_oct_raw, max_per_route=4, limit=20)

    # Split long holidays into 7 distinct curated buckets so no single period crowds out the others
    hol_raw_by_key: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for item in long_hol_raw:
        pk = holiday_period_key(item["window_tag"])
        item["holiday_key"] = pk
        hol_raw_by_key[pk].append(item)

    long_holidays_by_period: list[dict[str, Any]] = []
    for pk, label in HOLIDAY_PERIOD_SPECS:
        raw_list = hol_raw_by_key.get(pk, [])
        curated = curate_top(raw_list, max_per_route=3, limit=12)
        long_holidays_by_period.append({
            "key": pk,
            "label": label,
            "total": len(raw_list),
            "items": curated,
        })

    # Balanced round-robin flat list across all 7 periods (backwards-compatible & fair)
    long_hol: list[dict[str, Any]] = []
    for slot in range(6):
        for bucket in long_holidays_by_period:
            if slot < len(bucket["items"]):
                long_hol.append(bucket["items"][slot])
                if len(long_hol) >= 35:
                    break
        if len(long_hol) >= 35:
            break

    holiday_breakdown = collections.Counter(x["window_tag"] for x in long_hol_raw)

    return {
        "counts": {
            "fri_sun_total": len(fri_sun_raw),
            "late_oct_total": len(late_oct_raw),
            "long_holidays_total": len(long_hol_raw),
            "holiday_breakdown": dict(holiday_breakdown),
            "by_period": {b["key"]: b["total"] for b in long_holidays_by_period},
        },
        "fri_sun": fri_sun,
        "late_oct": late_oct,
        "long_holidays": long_hol,
        "long_holidays_by_period": long_holidays_by_period,
    }


def extract_rare_first_duo(
    positive_first_rows: list[dict[str, Any]],
    min_seats: int = 2,
    limit: int = 24,
) -> dict[str, Any]:
    """
    Extract verified 2+ seat First Class flagship opportunities for 2 friends / couples.
    Prioritizes Japan-touching First Class and iconic global First (A380 Suites, FLYING HONU,
    JAL A350-1000, Etihad Apartment, Lufthansa B747-8, Emirates, Cathay).
    """
    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for r in positive_first_rows:
        if (r.get("seats") or 0) < min_seats or (r.get("miles") or 0) <= 0:
            continue
        # Exclude Japan domestic First Class from international flagship Rare First alerts
        if r["origin"] in JAPAN_AIRPORTS and r["dest"] in JAPAN_AIRPORTS:
            continue
        prog = normalize_program(r["program"])
        prod = (r.get("product") or prog).strip()
        key = (r["origin"], r["dest"], prod, prog)
        grouped[key].append(r)

    candidates: list[dict[str, Any]] = []
    for (orig, dest, prod, prog), rows in grouped.items():
        # Pick best representative date (prefer >=4 seats or lowest miles, then earliest future date)
        best = min(rows, key=lambda x: (x["miles"], -(x["seats"] or 0), x["date"]))
        miles_1p = int(round(best["miles"]))
        miles_2p = miles_1p * 2
        seats = int(round(best["seats"]))
        max_seats = max(int(round(x["seats"])) for x in rows)
        days_avail = len({x["date"] for x in rows})

        tax_jpy_1p = tax_to_jpy(best.get("taxes"), best.get("currency"))
        tax_jpy_2p = tax_jpy_1p * 2 if tax_jpy_1p is not None else None
        pts_1p = calc_all_currencies(prog, miles_1p)
        pts_2p = calc_all_currencies(prog, miles_2p)
        val = estimate_cash_and_cpp(orig, dest, "First", miles_1p, tax_jpy_1p)
        cash_1p = val.get("cash_ref_jpy") or 0
        cpp = val.get("yen_per_mile")

        flagship = detect_flagship_badge(prod, best.get("aircraft") or "", best.get("flight") or "", orig, dest, "First")
        is_jp = orig in JAPAN_AIRPORTS or dest in JAPAN_AIRPORTS
        dep_time, _ = parse_clock_hour(best.get("departs_raw") or "")
        arr_time, _ = parse_clock_hour(best.get("arrives_raw") or "")

        # Iconic tier score
        iconic_bonus = 28 if any(k in flagship for k in ("FLYING HONU", "A350-1000", "Suites", "Apartment", "B747-8", "THE Suite", "Shower", "Cathay")) else 14
        jp_bonus = 24 if is_jp else 0
        seat_bonus = 14 if max_seats >= 4 else (6 if max_seats >= 3 else 0)
        price_bonus = 20 if miles_1p <= 95_000 else (12 if miles_1p <= 150_000 else 4)
        tax_bonus = 10 if (tax_jpy_1p is not None and tax_jpy_1p <= 20_000) else 0
        score = round(iconic_bonus + jp_bonus + seat_bonus + price_bonus + tax_bonus + min((cpp or 3.0) * 1.8, 18), 1)

        prog_info = PROGRAMS.get(prog)
        fingerprint = f"rare_first_duo|{orig}|{dest}|{best['date']}|{prod}|{prog}"

        candidates.append({
            "fingerprint": fingerprint,
            "category": "rare_first_duo",
            "origin": orig,
            "dest": dest,
            "origin_ja": AIRPORT_NAMES_JA.get(orig, orig),
            "dest_ja": AIRPORT_NAMES_JA.get(dest, dest),
            "is_japan": is_jp,
            "date": best["date"],
            "date_ja": fmt_date_ja(best["date"]),
            "days_avail": days_avail,
            "cabin": "First",
            "product": prod,
            "program": prog,
            "flagship_badge": flagship,
            "miles_1p": miles_1p,
            "miles_2p": miles_2p,
            "seats": seats,
            "max_seats": max_seats,
            "tax_jpy_1p": tax_jpy_1p,
            "tax_jpy_2p": tax_jpy_2p,
            "amex_1p": pts_1p.get("amex_best"),
            "amex_2p": pts_2p.get("amex_best"),
            "mb_1p": pts_1p.get("mb_points"),
            "mb_2p": pts_2p.get("mb_points"),
            "vpt_1p": pts_1p.get("vpoint_best"),
            "vpt_2p": pts_2p.get("vpoint_best"),
            "transfer_category": pts_1p.get("transfer_tier", ""),
            "est_cash_1p": cash_1p if cash_1p > 0 else None,
            "cpp_jpy": cpp,
            "score": score,
            "flight": best.get("flight") or "",
            "aircraft": best.get("aircraft") or "",
            "dep_time": dep_time,
            "arr_time": arr_time,
            "stops": 0 if str(best.get("direct_avail") or "").lower() == "true" else (0 if best.get("flight") and "," not in str(best.get("flight")) else None),
            "availability_id": best.get("availability_id") or "",
            "booking_url": prog_info.get("booking_url", "") if isinstance(prog_info, dict) else getattr(prog_info, "booking_url", ""),
            "trip_enriched": False,
        })

    ranked = sorted(candidates, key=lambda x: (-x["score"], x["miles_1p"], x["date"]))
    return {
        "total_routes": len(candidates),
        "japan_routes": sum(1 for c in candidates if c["is_japan"]),
        "items": ranked[:limit],
    }


def enrich_with_seats_aero_trips(
    family_cal: dict[str, Any],
    rare_first_duo: dict[str, Any],
    api_key: str,
    max_calls: int = 35,
) -> dict[str, Any]:
    """
    Use `GET /partnerapi/trips/{id}` to enrich top family round-trip & Rare First duo deals
    with exact flight numbers, aircraft, departure/arrival clock times, nonstop status,
    after-work Friday night detection (>=17:00 nonstop), and direct booking links.
    """
    if not api_key or max_calls <= 0:
        return {"calls_made": 0, "enriched_items": 0}

    cache: dict[tuple[str, str, bool], dict[str, Any] | None] = {}
    calls_made = 0
    enriched_items = 0

    def lookup(avail_id: str, cabin: str, min_seats: int, prefer_evening: bool = False) -> dict[str, Any] | None:
        nonlocal calls_made
        if not avail_id or calls_made >= max_calls:
            return None
        ckey = (avail_id, cabin.lower(), prefer_evening)
        if ckey in cache:
            return cache[ckey]
        try:
            detail, _ = fetch_trip_details(api_key, avail_id, cabin, min_seats=min_seats, prefer_evening=prefer_evening)
            calls_made += 1
            cache[ckey] = detail
            time.sleep(0.2)
            return detail
        except Exception as exc:
            print(f"WARN: /trips lookup failed for {avail_id}: {exc}", file=sys.stderr)
            cache[ckey] = None
            return None

    # 1. Enrich top Rare First 2+ seat items first (highest impact per call: 1 call per item!)
    for rf in (rare_first_duo.get("items") or [])[:10]:
        if calls_made >= max_calls:
            break
        det = lookup(rf.get("availability_id", ""), "First", min_seats=2, prefer_evening=False)
        if det:
            rf["flight"] = det["flight"] or rf["flight"]
            rf["aircraft"] = det["aircraft"] or rf["aircraft"]
            rf["dep_time"] = det["dep_time"] or rf["dep_time"]
            rf["arr_time"] = det["arr_time"] or rf["arr_time"]
            rf["stops"] = det["stops"]
            if det["booking_link"]:
                rf["booking_url"] = det["booking_link"]
            rf["flagship_badge"] = detect_flagship_badge(
                rf["product"], rf["aircraft"], rf["flight"], rf["origin"], rf["dest"], "First"
            )
            if rf["stops"] == 0:
                rf["score"] = round(rf["score"] + 6, 1)
            rf["trip_enriched"] = True
            enriched_items += 1

    # 2. Enrich top Family Calendar round-trips (prioritize fri_sun evening check, late_oct, long_holidays)
    for cat, cap in (("fri_sun", 5), ("late_oct", 5), ("long_holidays", 5)):
        for d in (family_cal.get(cat) or [])[:cap]:
            if calls_made >= max_calls:
                break
            prefer_eve = (cat == "fri_sun")
            o_det = lookup(d.get("out_avail_id", ""), d["cabin"], min_seats=4, prefer_evening=prefer_eve)
            r_det = lookup(d.get("ret_avail_id", ""), d["cabin"], min_seats=4, prefer_evening=False)
            changed = False
            if o_det:
                d["out_flight"] = o_det["flight"] or d["out_flight"]
                d["out_aircraft"] = o_det["aircraft"] or d["out_aircraft"]
                d["out_dep_time"] = o_det["dep_time"] or d["out_dep_time"]
                d["out_arr_time"] = o_det["arr_time"] or d["out_arr_time"]
                d["out_stops"] = o_det["stops"]
                if o_det["booking_link"]:
                    d["booking_url"] = o_det["booking_link"]
                changed = True
            if r_det:
                d["ret_flight"] = r_det["flight"] or d["ret_flight"]
                d["ret_aircraft"] = r_det["aircraft"] or d["ret_aircraft"]
                d["ret_dep_time"] = r_det["dep_time"] or d["ret_dep_time"]
                d["ret_arr_time"] = r_det["arr_time"] or d["ret_arr_time"]
                d["ret_stops"] = r_det["stops"]
                changed = True
            if changed:
                _, dep_h = parse_clock_hour(d.get("out_dep_time") or "")
                d["after_work_fri"] = bool(cat == "fri_sun" and dep_h is not None and dep_h >= 17 and d.get("out_stops") == 0)
                d["flagship_badge"] = (
                    f"💴 国内最小マイル({d['rt_miles_1p']:,}mi往復)"
                    if (d.get("is_domestic") and d["rt_miles_1p"] <= 15_000)
                    else detect_flagship_badge(
                        d["product"], d["out_aircraft"] or d["ret_aircraft"], d["out_flight"] or d["ret_flight"],
                        d["out_origin"], d["dest"], d["cabin"],
                    )
                )
                if d["after_work_fri"]:
                    d["score"] = round(d["score"] + 18, 1)
                if d.get("out_stops") == 0 and d.get("ret_stops") == 0:
                    d["score"] = round(d["score"] + 6, 1)
                d["trip_enriched"] = True
                enriched_items += 1
        # Re-sort after enrichment so after-work Fri nonstop & confirmed flagship jets float to top!
        if family_cal.get(cat):
            family_cal[cat] = sorted(family_cal[cat], key=lambda x: (-x["score"], x["rt_miles_1p"], x["out_date"]))

    if rare_first_duo.get("items"):
        rare_first_duo["items"] = sorted(rare_first_duo["items"], key=lambda x: (-x["score"], x["miles_1p"], x["date"]))

    print(f"Enriched {enriched_items} top itineraries via /partnerapi/trips ({calls_made} API calls).")
    return {"calls_made": calls_made, "enriched_items": enriched_items}


def select_new_deals_for_email(
    calendar_data: dict[str, Any],
    rare_first_data: dict[str, Any],
    state: dict[str, Any],
    today_iso: str,
    force_send: bool = False,
    solaseed_watch: dict[str, Any] | None = None,
    honolulu_watch: dict[str, Any] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Filter out recently notified deals (14-day cooldown, 3-day for Honolulu VIP, unless miles dropped >=15%)."""
    notified: dict[str, dict[str, Any]] = dict(state.get("notified") or {})
    today = dt.date.fromisoformat(today_iso)

    pruned: dict[str, dict[str, Any]] = {}
    for fp, info in notified.items():
        try:
            seen_d = dt.date.fromisoformat(info.get("date", "2000-01-01"))
            if (today - seen_d).days <= 45:
                pruned[fp] = info
        except ValueError:
            pass
    notified = pruned

    picked: dict[str, list[dict[str, Any]]] = {
        "honolulu_vip": [],
        "honolulu_reminders": [],
        "fri_sun": [],
        "late_oct": [],
        "long_holidays": [],
        "rare_first_duo": [],
        "solaseed_alerts": [],
    }
    caps = {"fri_sun": 4, "late_oct": 4, "long_holidays": 10, "rare_first_duo": 5}

    # Priority 0: Honolulu Family-of-4 Business/First around long holidays (+/-3d) + 360d/355d release reminders
    if honolulu_watch:
        hnl_candidates = (
            list(honolulu_watch.get("roundtrip_4plus") or [])
            + list(honolulu_watch.get("oneway_4plus") or [])
            + list(honolulu_watch.get("split_2plus2") or [])
        )
        for deal in hnl_candidates:
            # Only push-alert genuinely discounted / below-average Honolulu awards; expensive dynamic fares stay display-only!
            if not deal.get("alert_eligible"):
                continue
            fp = deal["fingerprint"]
            miles_metric = deal.get("rt_miles_1p") or deal.get("miles_1p") or 0
            prev = notified.get(fp)
            is_new = True
            if prev and not force_send:
                prev_d = dt.date.fromisoformat(prev.get("date", "2000-01-01"))
                prev_miles = prev.get("miles_1p", 10**9)
                age_days = (today - prev_d).days
                price_drop = miles_metric > 0 and miles_metric <= prev_miles * 0.85
                if age_days < 3 and not price_drop:
                    is_new = False
            if is_new:
                if len(picked["honolulu_vip"]) < 6:
                    picked["honolulu_vip"].append(deal)
                notified[fp] = {"date": today_iso, "miles_1p": miles_metric}

        for rem in ((honolulu_watch.get("release_calendar") or {}).get("active_reminders") or []):
            fp = rem["id"]
            prev = notified.get(fp)
            age = (today - dt.date.fromisoformat(prev["date"])).days if prev else 999
            if force_send or age >= 30:
                picked["honolulu_reminders"].append(rem)
                notified[fp] = {"date": today_iso, "miles_1p": 0}

    by_period = calendar_data.get("long_holidays_by_period") or []
    long_hol_interleaved: list[dict[str, Any]] = []
    if by_period:
        for slot in range(3):
            for b in by_period:
                if slot < len(b.get("items") or []):
                    long_hol_interleaved.append(b["items"][slot])
    else:
        long_hol_interleaved = calendar_data.get("long_holidays") or []

    sources = {
        "fri_sun": calendar_data.get("fri_sun") or [],
        "late_oct": calendar_data.get("late_oct") or [],
        "long_holidays": long_hol_interleaved,
        "rare_first_duo": rare_first_data.get("items") or [],
    }

    for cat, items in sources.items():
        for deal in items:
            fp = deal["fingerprint"]
            miles_metric = deal.get("rt_miles_1p") or deal.get("miles_1p") or 0
            prev = notified.get(fp)
            is_new = True
            if prev and not force_send:
                prev_d = dt.date.fromisoformat(prev.get("date", "2000-01-01"))
                prev_miles = prev.get("miles_1p", 10**9)
                age_days = (today - prev_d).days
                price_drop = miles_metric > 0 and miles_metric <= prev_miles * 0.85
                if age_days < 14 and not price_drop:
                    is_new = False
            if is_new:
                if len(picked[cat]) < caps[cat]:
                    picked[cat].append(deal)
                notified[fp] = {
                    "date": today_iso,
                    "miles_1p": miles_metric,
                }

    # Solaseed Air: semi-annual release reminders (7-day cooldown) & public news/campaigns (30-day cooldown)
    if solaseed_watch:
        for rem in (solaseed_watch.get("reminders") or {}).get("active") or []:
            fp = rem["id"]
            prev = notified.get(fp)
            age = (today - dt.date.fromisoformat(prev["date"])).days if prev else 999
            if force_send or age >= 7:
                picked["solaseed_alerts"].append({
                    "kind": "reminder",
                    "tag": "⏰ 一斉発売リマインダー",
                    "title": rem["title"],
                    "detail": f"{rem['period_note']} {rem['action_tip']}",
                    "url": rem.get("url", ""),
                })
                notified[fp] = {"date": today_iso, "miles_1p": 0}

        for item in (solaseed_watch.get("news") or {}).get("items") or []:
            fp = item["id"]
            prev = notified.get(fp)
            age = (today - dt.date.fromisoformat(prev["date"])).days if prev else 999
            if force_send or age >= 30:
                if len(picked["solaseed_alerts"]) < 5:
                    picked["solaseed_alerts"].append({
                        "kind": "news",
                        "tag": item.get("tag", "🟢 ソラシド公式お知らせ"),
                        "title": item["title"],
                        "detail": item.get("date", ""),
                        "url": item.get("url", ""),
                    })
                notified[fp] = {"date": today_iso, "miles_1p": 0}

    new_state = {
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "notified": notified,
    }
    return picked, new_state


def _flight_meta_text(flight: str, aircraft: str, dep: str, arr: str, stops: int | None) -> str:
    bits = []
    if stops == 0:
        bits.append("直行便")
    elif stops is not None and stops > 0:
        bits.append(f"乗継{stops}回")
    if dep:
        bits.append(f"{dep}発" + (f"→{arr}着" if arr else ""))
    if flight:
        bits.append(flight)
    if aircraft:
        bits.append(aircraft)
    return " · ".join(bits)


def render_email_digest(
    picked: dict[str, list[dict[str, Any]]],
    snapshot_label: str,
    site_url: str,
    is_test: bool = False,
    run_mode: str = "daily",
) -> tuple[str, str, str]:
    total = sum(len(v) for v in picked.values())
    tags = []
    if picked.get("honolulu_vip"):
        tags.append(f"🌺ホノルル4席J/F {len(picked['honolulu_vip'])}件")
    if picked.get("honolulu_reminders"):
        tags.append(f"🌺ホノルル発売通知 {len(picked['honolulu_reminders'])}件")
    if picked.get("solaseed_alerts"):
        tags.append(f"ソラシド {len(picked['solaseed_alerts'])}件")
    if picked["rare_first_duo"]:
        tags.append(f"希少F2席 {len(picked['rare_first_duo'])}件")
    if picked["fri_sun"]:
        tags.append(f"金→日 {len(picked['fri_sun'])}件")
    if picked["late_oct"]:
        tags.append(f"10月ラスト2週 {len(picked['late_oct'])}件")
    if picked["long_holidays"]:
        tags.append(f"長期休暇 {len(picked['long_holidays'])}件")

    if picked.get("honolulu_vip"):
        prefix = "[テスト] 🌺【最優先・ホノルル4席ビジネス以上】" if is_test else "🌺【最優先・ホノルル4席ビジネス以上】"
    elif picked.get("honolulu_reminders"):
        prefix = "[テスト] 🌺【ホノルル発売開始アラート】" if is_test else "🌺【ホノルル発売開始アラート】"
    elif is_test:
        prefix = "[テスト通知] "
    elif run_mode == "sniper":
        prefix = "[開放直後スナイパー速報] "
    else:
        prefix = ""
    subject = f"{prefix}✈️ マイル空席アラート（{' / '.join(tags)}）｜The Miles Almanac"

    family_sections = [
        ("fri_sun", "🗓 4人家族｜金曜往路 → 日曜復路（週末2泊3日・4席以上）"),
        ("late_oct", "🎃 4人家族｜10月ラスト2週・土日挟み（10/18〜10/31完結・4席以上）"),
        ("long_holidays", "🏖 4人家族｜日本の長期休暇・3連休（7期間別・4席以上）"),
    ]

    # Plain-text body
    txt_lines = [
        "ポイントとマイルで広がる世界｜4人家族 ＆ 希少ファースト2席 空席アラート",
        f"実行モード: {run_mode} / データ基準: {snapshot_label}",
        f"今回の新着おすすめ: 計 {total} 件",
        "",
    ]
    if picked.get("honolulu_vip"):
        txt_lines.append("=== 🌺【最優先】長期休暇前後 ホノルル 家族4人ビジネス以上 ===")
        for h in picked["honolulu_vip"]:
            if h["tier"] == "roundtrip_4plus":
                txt_lines.append(
                    f"・[{h['tier_label']} / {h['window_tag']}] {h['origin_ja']}⇄{h['dest_ja']} {h['out_date_ja']}→{h['ret_date_ja']} ({h['nights']}泊)\n"
                    f"  {h['flagship_badge']} | 往{h['out_seats']}席/復{h['ret_seats']}席 | 4人往復 {h['rt_miles_4p']:,}mi ({h['program']}) {h.get('booking_url', '')}"
                )
            else:
                txt_lines.append(
                    f"・[{h['tier_label']} / {h['window_tag']}] {h['direction']} {h['origin_ja']}→{h['dest_ja']} {h['date_ja']}\n"
                    f"  {h['flagship_badge']} | {h['seats']}席 | 4人片道 {h['miles_4p']:,}mi ({h['program']}) {h.get('booking_url', '')}"
                )
        txt_lines.append("")
    if picked.get("honolulu_reminders"):
        txt_lines.append("=== 🌺 ホノルル 360日前(JAL)/355日前(ANA) 予約開始リマインダー ===")
        for r in picked["honolulu_reminders"]:
            txt_lines.append(f"・[{r['tag']}] {r['title']}\n  {r['detail']} {r.get('url', '')}")
        txt_lines.append("")
    if picked["rare_first_duo"]:
        txt_lines.append("=== 🥂 友人2人・夫婦向け｜超希少ファーストクラス2席以上速報 ===")
        for rf in picked["rare_first_duo"]:
            meta_f = _flight_meta_text(rf.get("flight", ""), rf.get("aircraft", ""), rf.get("dep_time", ""), rf.get("arr_time", ""), rf.get("stops"))
            pts = []
            if rf.get("amex_2p"):
                pts.append(f"Amex2人 {rf['amex_2p']:,}pt")
            if rf.get("mb_2p"):
                pts.append(f"Marriott2人 {rf['mb_2p']:,}pt")
            if rf.get("vpt_2p"):
                pts.append(f"Vpt2人 {rf['vpt_2p']:,}pt")
            txt_lines.append(
                f"・[{rf['flagship_badge']}] {rf['origin_ja']}({rf['origin']}) → {rf['dest_ja']}({rf['dest']}) | {rf['date_ja']} (計{rf['days_avail']}日確認)\n"
                f"  空席: {rf['seats']}席(最大{rf['max_seats']}席) | {rf['program']} | 2人片道 {rf['miles_2p']:,}mi (1人 {rf['miles_1p']:,}mi)\n"
                f"  {' / '.join(pts) or '直接移行外'}" + (f" | {meta_f}" if meta_f else "")
            )
            if rf.get("booking_url"):
                txt_lines.append(f"  予約: {rf['booking_url']}")
        txt_lines.append("")

    for cat, heading in family_sections:
        items = picked.get(cat) or []
        if not items:
            continue
        txt_lines.append(f"=== {heading} ===")
        for d in items:
            pts_bits = []
            if d.get("amex_4p"):
                pts_bits.append(f"Amex {d['amex_4p']:,}pt")
            if d.get("mb_4p"):
                pts_bits.append(f"Marriott {d['mb_4p']:,}pt")
            if d.get("vpt_4p"):
                pts_bits.append(f"Vpt {d['vpt_4p']:,}pt")
            out_meta = _flight_meta_text(d.get("out_flight", ""), d.get("out_aircraft", ""), d.get("out_dep_time", ""), d.get("out_arr_time", ""), d.get("out_stops"))
            tag_extra = " [🌙金曜夜発・直行便]" if d.get("after_work_fri") else ""
            flag_extra = f" [{d['flagship_badge']}]" if d.get("flagship_badge") else ""
            txt_lines.append(
                f"・[{d['window_tag']}]{tag_extra}{flag_extra} {d['metro_ja']} ⇄ {d['dest_ja']}({d['dest']}) | {d['cabin']} ({d['product']} / {d['program']})\n"
                f"  日程: {d['out_date_ja']} → {d['ret_date_ja']} ({d['nights']}泊) | 空席: 往{d['out_seats']}席 / 復{d['ret_seats']}席\n"
                f"  4人合計: {d['rt_miles_4p']:,}mi (1人 {d['rt_miles_1p']:,}mi) | {' / '.join(pts_bits) or '直接移行外'}"
                + (f"\n  便詳細: {out_meta}" if out_meta else "")
            )
            if d.get("solaseed_ref"):
                sr = d["solaseed_ref"]
                txt_lines.append(f"  🟢 ソラシド比較: {sr['verdict']} ({sr['range_label']}) {sr['booking_url']}")
            if d.get("booking_url"):
                txt_lines.append(f"  予約: {d['booking_url']}")
        txt_lines.append("")
    if picked.get("solaseed_alerts"):
        txt_lines.append("=== 🟢 ソラシドエア 公式速報・一斉発売リマインダー ===")
        for sa in picked["solaseed_alerts"]:
            txt_lines.append(f"・[{sa['tag']}] {sa['title']}\n  {sa.get('detail', '')} {sa.get('url', '')}")
        txt_lines.append("")
    if site_url:
        txt_lines.append(f"詳細・全件検索はこちら: {site_url}#family-calendar")
    plain_body = "\n".join(txt_lines)

    # Rich HTML body
    html_sections: list[str] = []

    # TOP PRIORITY VIP SECTION: Honolulu Family-of-4 Business/First + 360d/355d Reminders
    if picked.get("honolulu_vip") or picked.get("honolulu_reminders"):
        hnl_cards = []
        for h in picked.get("honolulu_vip") or []:
            pts_b = []
            if h.get("amex_4p"):
                pts_b.append(f"<span style='display:inline-block;background:#EFF6FF;color:#1D4ED8;padding:2px 8px;border-radius:999px;font-size:12px;margin-right:6px;'>Amex 4人: {h['amex_4p']:,}pt</span>")
            if h.get("mb_4p"):
                pts_b.append(f"<span style='display:inline-block;background:#FEF3C7;color:#92400E;padding:2px 8px;border-radius:999px;font-size:12px;margin-right:6px;'>Marriott 4人: {h['mb_4p']:,}pt</span>")
            if h.get("vpt_4p"):
                pts_b.append(f"<span style='display:inline-block;background:#ECFDF5;color:#047857;padding:2px 8px;border-radius:999px;font-size:12px;margin-right:6px;'>Vポイント 4人: {h['vpt_4p']:,}pt</span>")
            book_a = f"<a href='{html.escape(h['booking_url'])}' style='display:inline-block;background:#9A3412;color:#FFFFFF;padding:6px 14px;border-radius:6px;font-size:12px;font-weight:700;text-decoration:none;'>今すぐ予約・空席確認 ↗</a>" if h.get("booking_url") else ""
            if h["tier"] == "roundtrip_4plus":
                route_title = f"{html.escape(h['origin_ja'])} ⇄ {html.escape(h['dest_ja'])}"
                date_line = f"📅 <strong>{html.escape(h['out_date_ja'])} → {html.escape(h['ret_date_ja'])}</strong>（{h['nights']}泊） ・ 往路{h['out_seats']}席 / 復路{h['ret_seats']}席"
                miles_line = f"<strong>4人往復合計：{h['rt_miles_4p']:,} マイル</strong> <span style='font-size:12px;color:#64748B;'>（1人往復 {h['rt_miles_1p']:,}mi / {html.escape(h['program'])}）</span>"
            else:
                route_title = f"{html.escape(h['direction'])}：{html.escape(h['origin_ja'])} → {html.escape(h['dest_ja'])}"
                date_line = f"📅 <strong>{html.escape(h['date_ja'])}</strong> ・ {h['seats']}席確認 ・ {html.escape(h['product'])}（{html.escape(h['program'])}）"
                miles_line = f"<strong>4人片道合計：{h['miles_4p']:,} マイル</strong> <span style='font-size:12px;color:#64748B;'>（1人片道 {h['miles_1p']:,}mi）</span>"
            deal_badge_html = f"<span style='display:inline-block;background:#DC2626;color:#FFFFFF;font-size:11px;font-weight:700;padding:2px 8px;border-radius:4px;margin-right:6px;'>{html.escape(h['deal_badge'])}</span>" if h.get("deal_badge") else ""
            bench_note = f"（基準平均 {h['benchmark_miles_1p']:,}mi比 {h['pct_vs_avg']:+d}%）" if h.get("benchmark_miles_1p") else ""
            hnl_cards.append(f"""
            <div style="background:#FFF7ED;border:2px solid #EA580C;border-radius:10px;padding:15px 17px;margin-bottom:12px;">
              <div style="margin-bottom:6px;">
                {deal_badge_html}
                <span style="display:inline-block;background:#C2410C;color:#FFFFFF;font-size:11px;font-weight:700;padding:2px 8px;border-radius:4px;margin-right:6px;">{html.escape(h['tier_label'])}</span>
                <span style="display:inline-block;background:#0D1B2A;color:#F8F6F1;font-size:11px;font-weight:600;padding:2px 8px;border-radius:4px;margin-right:6px;">{html.escape(h['window_tag'])}</span>
                <span style="display:inline-block;background:#B3873B;color:#FFFFFF;font-size:11px;font-weight:700;padding:2px 8px;border-radius:4px;">{html.escape(h['flagship_badge'])}</span>
              </div>
              <div style="font-size:16px;font-weight:700;color:#7C2D12;margin-bottom:4px;">{route_title}</div>
              <div style="font-size:13px;color:#334155;margin-bottom:6px;">{date_line}</div>
              <div style="font-size:14px;color:#0D1B2A;margin-bottom:8px;">{miles_line} <span style="font-size:12px;color:#B91C1C;font-weight:700;">{html.escape(bench_note)}</span></div>
              <div style="margin-bottom:10px;">{''.join(pts_b)}</div>
              <div>{book_a}</div>
            </div>
            """)
        for r in picked.get("honolulu_reminders") or []:
            r_btn = f"<a href='{html.escape(r['url'])}' style='color:#9A3412;font-size:12px;font-weight:700;text-decoration:underline;'>航空会社公式の特典予約画面へ ↗</a>" if r.get("url") else ""
            hnl_cards.append(f"""
            <div style="background:#FEFCE8;border:1px solid #FACC15;border-left:4px solid #CA8A04;border-radius:10px;padding:13px 16px;margin-bottom:10px;">
              <div style="margin-bottom:4px;"><span style="display:inline-block;background:#CA8A04;color:#FFFFFF;font-size:11px;font-weight:700;padding:2px 8px;border-radius:4px;">{html.escape(r['tag'])}</span></div>
              <div style="font-size:15px;font-weight:700;color:#713F12;margin-bottom:4px;">{html.escape(r['title'])}</div>
              <div style="font-size:12px;color:#334155;margin-bottom:6px;line-height:1.55;">{html.escape(r['detail'])}</div>
              <div>{r_btn}</div>
            </div>
            """)
        html_sections.append(f"""
        <h2 style="font-size:17px;color:#C2410C;border-bottom:3px solid #EA580C;padding-bottom:6px;margin:14px 0 12px 0;">
          🌺【最優先】長期休暇前後 ホノルル 家族4人ビジネス以上 速報＆発売アラート
        </h2>
        {''.join(hnl_cards)}
        """)

    # Emerald Section: Solaseed Air Release Reminders & Public News/Campaigns
    if picked.get("solaseed_alerts"):
        sa_cards = []
        for sa in picked["solaseed_alerts"]:
            sa_link = f"<a href='{html.escape(sa['url'])}' style='color:#047857;font-size:12px;font-weight:700;text-decoration:underline;'>ソラシド公式で確認 ↗</a>" if sa.get("url") else ""
            sa_cards.append(f"""
            <div style="background:#F0FDF4;border:1px solid #BBF7D0;border-left:4px solid #10B981;border-radius:10px;padding:12px 15px;margin-bottom:10px;">
              <div style="margin-bottom:4px;"><span style="display:inline-block;background:#047857;color:#FFFFFF;font-size:11px;font-weight:700;padding:2px 8px;border-radius:4px;">{html.escape(sa['tag'])}</span></div>
              <div style="font-size:15px;font-weight:700;color:#064E3B;margin-bottom:4px;">{html.escape(sa['title'])}</div>
              {f"<div style='font-size:12px;color:#1E293B;margin-bottom:6px;line-height:1.55;'>{html.escape(sa['detail'])}</div>" if sa.get('detail') else ''}
              <div>{sa_link}</div>
            </div>
            """)
        html_sections.append(f"""
        <h2 style="font-size:16px;color:#047857;border-bottom:2px solid #10B981;padding-bottom:6px;margin:18px 0 12px 0;">
          🟢 ソラシドエア 公式速報 ＆ 一斉発売リマインダー
        </h2>
        {''.join(sa_cards)}
        """)

    # Champagne-Gold Section: Rare First 2+ Seats Duo Alert
    if picked["rare_first_duo"]:
        rf_cards = []
        for rf in picked["rare_first_duo"]:
            pts_badges = []
            if rf.get("amex_2p"):
                pts_badges.append(f"<span style='display:inline-block;background:#EFF6FF;color:#1D4ED8;padding:2px 8px;border-radius:999px;font-size:12px;margin-right:6px;'>Amex 2人: {rf['amex_2p']:,}pt</span>")
            if rf.get("mb_2p"):
                pts_badges.append(f"<span style='display:inline-block;background:#FEF3C7;color:#92400E;padding:2px 8px;border-radius:999px;font-size:12px;margin-right:6px;'>Marriott 2人: {rf['mb_2p']:,}pt</span>")
            if rf.get("vpt_2p"):
                pts_badges.append(f"<span style='display:inline-block;background:#ECFDF5;color:#047857;padding:2px 8px;border-radius:999px;font-size:12px;margin-right:6px;'>Vポイント 2人: {rf['vpt_2p']:,}pt</span>")
            meta_f = _flight_meta_text(rf.get("flight", ""), rf.get("aircraft", ""), rf.get("dep_time", ""), rf.get("arr_time", ""), rf.get("stops"))
            tax_html = "燃油0円" if rf["program"] == "KrisFlyer" else (f"諸税目安(2人): 約¥{rf['tax_jpy_2p']:,}" if rf.get("tax_jpy_2p") else "諸税: 予約画面で確認")
            rf_cpp_html = f" / 約{rf['cpp_jpy']}円/mi" if rf.get("cpp_jpy") else ""
            book_btn = f"<a href='{html.escape(rf['booking_url'])}' style='color:#8F6722;font-size:12px;font-weight:700;text-decoration:underline;'>公式予約・検索リンク ↗</a>" if rf.get("booking_url") else ""
            rf_cards.append(f"""
            <div style="background:#FFFDF7;border:1px solid #DFC793;border-left:4px solid #B3873B;border-radius:10px;padding:14px 16px;margin-bottom:12px;">
              <div style="margin-bottom:6px;">
                <span style="display:inline-block;background:#B3873B;color:#FFFFFF;font-size:11px;font-weight:700;padding:2px 8px;border-radius:4px;margin-right:6px;">{html.escape(rf['flagship_badge'])}</span>
                <span style="font-size:12px;color:#047857;font-weight:700;">{rf['seats']}席確認（最大{rf['max_seats']}席・計{rf['days_avail']}日）</span>
              </div>
              <div style="font-size:16px;font-weight:700;color:#0D1B2A;margin-bottom:4px;">
                {html.escape(rf['origin_ja'])}（{html.escape(rf['origin'])}） → {html.escape(rf['dest_ja'])}（{html.escape(rf['dest'])}）
              </div>
              <div style="font-size:13px;color:#334155;margin-bottom:6px;">
                📅 <strong>{html.escape(rf['date_ja'])}</strong> ・ {html.escape(rf['program'])}{(' ・ ' + html.escape(meta_f)) if meta_f else ''}
              </div>
              <div style="font-size:14px;color:#0D1B2A;margin-bottom:6px;">
                <strong>2人片道合計：{rf['miles_2p']:,} マイル</strong> <span style="font-size:12px;color:#64748B;">（1人 {rf['miles_1p']:,}mi / {tax_html}{rf_cpp_html}）</span>
              </div>
              <div style="margin-bottom:8px;">{''.join(pts_badges)}</div>
              <div>{book_btn}</div>
            </div>
            """)
        html_sections.append(f"""
        <h2 style="font-size:16px;color:#8F6722;border-bottom:2px solid #B3873B;padding-bottom:6px;margin:18px 0 12px 0;">
          🥂 友人2人・夫婦向け｜超希少ファーストクラス2席以上速報
        </h2>
        {''.join(rf_cards)}
        """)

    # Family Calendar Sections (with Long Holidays grouped cleanly by each of the 7 periods!)
    for cat, heading in family_sections:
        items = picked.get(cat) or []
        if not items:
            continue

        def _render_family_card_html(d: dict[str, Any]) -> str:
            pts_badges = []
            if d.get("amex_4p"):
                pts_badges.append(f"<span style='display:inline-block;background:#EFF6FF;color:#1D4ED8;padding:2px 8px;border-radius:999px;font-size:12px;margin-right:6px;'>Amex 4人: {d['amex_4p']:,}pt</span>")
            if d.get("mb_4p"):
                pts_badges.append(f"<span style='display:inline-block;background:#FEF3C7;color:#92400E;padding:2px 8px;border-radius:999px;font-size:12px;margin-right:6px;'>Marriott 4人: {d['mb_4p']:,}pt</span>")
            if d.get("vpt_4p"):
                pts_badges.append(f"<span style='display:inline-block;background:#ECFDF5;color:#047857;padding:2px 8px;border-radius:999px;font-size:12px;margin-right:6px;'>Vポイント 4人: {d['vpt_4p']:,}pt</span>")
            extra_badges = []
            if d.get("after_work_fri"):
                extra_badges.append("<span style='display:inline-block;background:#7C3AED;color:#FFFFFF;font-size:11px;font-weight:700;padding:2px 8px;border-radius:4px;margin-right:6px;'>🌙 金曜夜発・直行便</span>")
            if d.get("flagship_badge"):
                extra_badges.append(f"<span style='display:inline-block;background:#B3873B;color:#FFFFFF;font-size:11px;font-weight:700;padding:2px 8px;border-radius:4px;margin-right:6px;'>{html.escape(d['flagship_badge'])}</span>")
            out_meta = _flight_meta_text(d.get("out_flight", ""), d.get("out_aircraft", ""), d.get("out_dep_time", ""), d.get("out_arr_time", ""), d.get("out_stops"))
            ret_meta = _flight_meta_text(d.get("ret_flight", ""), d.get("ret_aircraft", ""), d.get("ret_dep_time", ""), d.get("ret_arr_time", ""), d.get("ret_stops"))
            flight_line = ""
            if out_meta or ret_meta:
                flight_line = f"<div style='font-size:12px;color:#475569;background:#F8F6F1;padding:6px 10px;border-radius:6px;margin-bottom:8px;'>✈ 往路: {html.escape(out_meta or '詳細未取得')}{(' ／ 復路: ' + html.escape(ret_meta)) if ret_meta else ''}</div>"
            sol_line = ""
            if d.get("solaseed_ref"):
                sr = d["solaseed_ref"]
                sol_line = f"<div style='font-size:12px;color:#065F46;background:#ECFDF5;border:1px solid #A7F3D0;padding:6px 10px;border-radius:6px;margin-bottom:8px;'>🟢 <strong>ソラシド比較：</strong>{html.escape(sr['verdict'])}（{html.escape(sr['range_label'])}） <a href='{html.escape(sr['booking_url'])}' style='color:#047857;font-weight:700;'>公式照会 ↗</a></div>"
            tax_html = "燃油0円" if "KrisFlyer" in d["program"] else (f"諸税目安(4人): 約¥{d['rt_tax_jpy_4p']:,}" if d.get("rt_tax_jpy_4p") else "諸税: 予約画面で確認")
            cpp_html = f" ・ 推定価値 {d['cpp_jpy']}円/mi" if d.get("cpp_jpy") else ""
            book_btn = f"<a href='{html.escape(d['booking_url'])}' style='color:#0D1B2A;font-size:12px;font-weight:600;text-decoration:underline;'>公式サイトで確認 ↗</a>" if d.get("booking_url") else ""
            cab_color = "#B3873B" if d["cabin"] == "First" else ("#0D1B2A" if d["cabin"] == "Business" else "#334155")
            return f"""
            <div style="background:#FFFFFF;border:1px solid #E5DFD3;border-radius:10px;padding:14px 16px;margin-bottom:12px;">
              <div style="margin-bottom:6px;">
                <span style="display:inline-block;background:#0D1B2A;color:#F8F6F1;font-size:11px;font-weight:600;padding:2px 8px;border-radius:4px;margin-right:6px;">{html.escape(d['window_tag'])}</span>
                <span style="display:inline-block;background:{cab_color};color:#FFFFFF;font-size:11px;font-weight:600;padding:2px 8px;border-radius:4px;margin-right:6px;">{html.escape(d['cabin'])}</span>
                {''.join(extra_badges)}
                <span style="font-size:12px;color:#047857;font-weight:700;">往路 {d['out_seats']}席 / 復路 {d['ret_seats']}席</span>
              </div>
              <div style="font-size:16px;font-weight:700;color:#0D1B2A;margin-bottom:4px;">
                {html.escape(d['metro_ja'])} ⇄ {html.escape(d['dest_ja'])}（{html.escape(d['dest'])}）
              </div>
              <div style="font-size:13px;color:#334155;margin-bottom:6px;">
                📅 <strong>{html.escape(d['out_date_ja'])} → {html.escape(d['ret_date_ja'])}</strong>（{d['nights']}泊） ・ {html.escape(d['product'])}（{html.escape(d['program'])}）
              </div>
              {flight_line}
              {sol_line}
              <div style="font-size:14px;color:#0D1B2A;margin-bottom:6px;">
                <strong>4人往復合計：{d['rt_miles_4p']:,} マイル</strong> <span style="font-size:12px;color:#64748B;">（1人往復 {d['rt_miles_1p']:,}mi / {tax_html}{cpp_html}）</span>
              </div>
              <div style="margin-bottom:8px;">{''.join(pts_badges)}</div>
              <div>{book_btn}</div>
            </div>
            """

        if cat == "long_holidays":
            sub_groups: list[str] = []
            for pk, plabel in HOLIDAY_PERIOD_SPECS:
                grp = [x for x in items if (x.get("holiday_key") or holiday_period_key(x["window_tag"])) == pk]
                if not grp:
                    continue
                sub_groups.append(
                    f"<h3 style='font-size:14px;color:#0D1B2A;background:#EDE8DC;padding:6px 10px;border-left:4px solid #B3873B;border-radius:4px;margin:14px 0 8px 0;'>{html.escape(plabel)}（{len(grp)}件）</h3>"
                    + "".join(_render_family_card_html(d) for d in grp)
                )
            body_html = "".join(sub_groups)
        else:
            body_html = "".join(_render_family_card_html(d) for d in items)

        html_sections.append(f"""
        <h2 style="font-size:16px;color:#0D1B2A;border-bottom:2px solid #B3873B;padding-bottom:6px;margin:22px 0 12px 0;">
          {html.escape(heading)}
        </h2>
        {body_html}
        """)

    cta_html = (
        f"<div style='text-align:center;margin:24px 0;'><a href='{html.escape(site_url)}#family-calendar' "
        f"style='display:inline-block;background:#0D1B2A;color:#F8F6F1;padding:12px 24px;border-radius:8px;text-decoration:none;font-weight:700;font-size:14px;'>"
        f"サイトで4人家族カレンダー ＆ 希少F速報を見る ↗</a></div>"
        if site_url else ""
    )

    banner_sub = "RELEASE SNIPER ALERT · JAL 360d / ANA 355d" if run_mode == "sniper" else "DAILY FAMILY & RARE FIRST ALERT"
    html_body = f"""<!doctype html>
<html lang="ja">
<body style="margin:0;padding:0;background:#F8F6F1;font-family:-apple-system,BlinkMacSystemFont,'Hiragino Sans','Noto Sans JP',sans-serif;color:#1E293B;">
  <div style="max-width:640px;margin:0 auto;padding:20px 14px;">
    <div style="background:#0D1B2A;color:#F8F6F1;padding:20px 22px;border-radius:12px 12px 0 0;">
      <div style="font-size:11px;letter-spacing:0.12em;color:#D4AF6A;text-transform:uppercase;">THE MILES ALMANAC · {banner_sub}</div>
      <h1 style="font-size:20px;margin:6px 0 4px 0;font-weight:700;">4人家族 ＆ 希少ファースト2席 空席アラート</h1>
      <div style="font-size:12px;color:#CBD5E1;">{html.escape(snapshot_label)} ・ 新着おすすめ {total} 件</div>
    </div>
    <div style="background:#F8F6F1;padding:16px 4px;">
      {''.join(html_sections)}
      {cta_html}
      <div style="font-size:11px;color:#64748B;border-top:1px solid #E5DFD3;padding-top:12px;margin-top:16px;line-height:1.6;">
        ※ 毎日 00:15 JST(JAL開放直後)・06:00 JST(全路線フル更新)・09:15 JST(ANA開放直後) の1日3回監視で自動検知しています。<br/>
        ※ 同一案件の重複通知を防ぐため、一度通知した日程・路線は14日間（15%以上の必要マイル値下がりを除く）再送しません。
      </div>
    </div>
  </div>
</body>
</html>"""
    return subject, plain_body, html_body


def send_smtp_email(
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_pass: str,
    to_addrs: list[str],
    subject: str,
    plain_body: str,
    html_body: str,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"Miles Almanac Alert <{smtp_user}>"
    msg["To"] = ", ".join(to_addrs)
    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")

    ctx = ssl.create_default_context()
    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, context=ctx, timeout=30) as srv:
            srv.login(smtp_user, smtp_pass)
            srv.send_message(msg)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as srv:
            srv.starttls(context=ctx)
            srv.login(smtp_user, smtp_pass)
            srv.send_message(msg)


def load_report_or_vault(report_path: Path, vault_path: Path | None) -> dict[str, Any] | None:
    if report_path.exists():
        return json.loads(report_path.read_text(encoding="utf-8"))
    if vault_path and vault_path.exists():
        password = os.environ.get("SITE_PASSWORD", "").strip()
        if not password:
            print("INFO: Neither report_data.json nor SITE_PASSWORD available to read baseline vault.")
            return None
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

        v = json.loads(vault_path.read_text(encoding="utf-8"))
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=base64.b64decode(v["salt"]),
            iterations=int(v["iter"]),
        )
        key = kdf.derive(password.encode("utf-8"))
        pt = AESGCM(key).decrypt(base64.b64decode(v["iv"]), base64.b64decode(v["ct"]), None)
        if v.get("gzip"):
            pt = gzip.decompress(pt)
        return json.loads(pt.decode("utf-8"))
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Send daily/sniper family & rare First alert emails")
    parser.add_argument("--report", default="data/report_data.json", help="Path to analyzed report_data.json")
    parser.add_argument("--vault", default="data/baseline_vault.enc.json", help="Fallback encrypted vault if report JSON absent")
    parser.add_argument("--state", default="data/alert_state.json", help="Path to dedup alert state JSON")
    parser.add_argument("--site-url", default="", help="Published GitHub Pages URL")
    parser.add_argument("--run-mode", default="daily", help="daily | sniper | rebuild_only")
    parser.add_argument("--force-send", action="store_true", help="Ignore 14-day dedup and send test email")
    parser.add_argument("--dry-run", action="store_true", help="Render alert summary without sending SMTP")
    args = parser.parse_args()

    report = load_report_or_vault(Path(args.report), Path(args.vault) if args.vault else None)
    if not report:
        print(f"INFO: report JSON not found ({args.report}); skipping email alerts.")
        return 0

    spotlights = report.get("spotlights") or {}
    cal = spotlights.get("family_calendar") or {}
    rf_duo = spotlights.get("rare_first_duo") or {}
    sol_watch = spotlights.get("solaseed_watch") or {}
    hnl_watch = spotlights.get("honolulu_watch") or {}
    if not cal and not rf_duo and not sol_watch and not hnl_watch:
        print("INFO: No alert datasets in report JSON; skipping.")
        return 0

    state_path = Path(args.state)
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    today_iso = dt.date.today().isoformat()
    picked, new_state = select_new_deals_for_email(
        cal, rf_duo, state, today_iso, force_send=args.force_send, solaseed_watch=sol_watch, honolulu_watch=hnl_watch
    )
    total_new = sum(len(v) for v in picked.values())

    print(
        f"Alert scan ({args.run_mode}): hnl_vip={len(picked['honolulu_vip'])}, "
        f"hnl_rem={len(picked['honolulu_reminders'])}, solaseed={len(picked['solaseed_alerts'])}, "
        f"rare_first_duo={len(picked['rare_first_duo'])}, "
        f"fri_sun={len(picked['fri_sun'])}, late_oct={len(picked['late_oct'])}, "
        f"long_holidays={len(picked['long_holidays'])} (total new={total_new}, force={args.force_send})"
    )
    if total_new == 0:
        print("No new matching family or Rare First deals in this run; skipping email.")
        return 0

    snapshot_label = (report.get("meta") or {}).get("snapshot_label", "Daily Update")
    site_url = args.site_url.rstrip("/") + "/" if args.site_url else ""
    subject, plain_body, html_body = render_email_digest(
        picked, snapshot_label, site_url, is_test=args.force_send, run_mode=args.run_mode
    )

    if args.dry_run:
        print("DRY RUN SUBJECT:", subject)
        print(plain_body[:1600])
        return 0

    to_raw = os.environ.get("ALERT_EMAIL_TO", "").strip()
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pass = os.environ.get("SMTP_PASS", "").strip()
    smtp_host = os.environ.get("SMTP_HOST", "").strip() or "smtp.gmail.com"
    smtp_port = int(os.environ.get("SMTP_PORT", "").strip() or "465")

    if not (to_raw and smtp_user and smtp_pass):
        print(
            "INFO: Email secrets (ALERT_EMAIL_TO / SMTP_USER / SMTP_PASS) are not configured yet. "
            "Skipping SMTP send (site deploy continues normally)."
        )
        return 0

    to_addrs = [a.strip() for a in to_raw.split(",") if a.strip()]
    send_smtp_email(smtp_host, smtp_port, smtp_user, smtp_pass, to_addrs, subject, plain_body, html_body)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(new_state, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Sent alert email ({total_new} deals) to {len(to_addrs)} recipient(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
