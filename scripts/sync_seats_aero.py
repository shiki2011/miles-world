#!/usr/bin/env python3
"""
Seats.aero Pro Partner API Daily & On-Demand Sync Client.
Uses `Partner-Authorization: pro_...` header (Pro membership includes 1,000 calls/day).

Usage:
  SEATS_AERO_API_KEY=pro_xxx python3 scripts/sync_seats_aero.py --mode daily --out data/live_awards.csv
  SEATS_AERO_API_KEY=pro_xxx python3 scripts/sync_seats_aero.py --mode custom --origins HND,NRT --destinations HNL,SIN --out data/live_awards.csv
"""

from __future__ import annotations
import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from point_optimizer import normalize_program, calc_all_currencies

API_BASE = "https://seats.aero/partnerapi/search"
API_TRIPS_BASE = "https://seats.aero/partnerapi/trips"

# Curated route bundles for daily Japan-centric + global flagship First/Business refresh.
# Each bundle uses comma-delimited airports so one API call covers an entire corridor.
# Total calls per daily run: ~22–44 calls (< 5% of the 1,000 calls/day Pro API quota).
DAILY_ROUTE_BUNDLES: list[dict[str, Any]] = [
    # 0. Japan Domestic (HND/NRT Economy ONLY — covers Hokkaido, Okinawa, and all Solaseed Kyushu destinations)
    {"name": "JP_Domestic_Out", "origins": "HND,NRT", "destinations": "CTS,OKA,ISG,MMY,FUK,KOJ,KMI,KMJ,NGS,OIT", "cabins": "economy"},
    {"name": "JP_Domestic_Back", "origins": "CTS,OKA,ISG,MMY,FUK,KOJ,KMI,KMJ,NGS,OIT", "destinations": "HND,NRT", "cabins": "economy"},
    # 1. Japan <-> Near Asia (Seoul, Taipei, Hong Kong, Shanghai, Guam)
    {"name": "JP_to_NearAsia", "origins": "HND,NRT,KIX,FUK,NGO", "destinations": "ICN,GMP,TPE,HKG,PVG,GUM", "cabins": "economy,business,first"},
    {"name": "NearAsia_to_JP", "origins": "ICN,GMP,TPE,HKG,PVG,GUM", "destinations": "HND,NRT,KIX,FUK,NGO", "cabins": "economy,business,first"},
    # 2. Japan <-> Southeast Asia (Singapore, Bangkok, Kuala Lumpur, Bali, Vietnam)
    {"name": "JP_to_SEAsia", "origins": "HND,NRT,KIX,FUK,NGO", "destinations": "SIN,BKK,KUL,DPS,SGN,HAN", "cabins": "economy,business,first"},
    {"name": "SEAsia_to_JP", "origins": "SIN,BKK,KUL,DPS,SGN,HAN", "destinations": "HND,NRT,KIX,FUK,NGO", "cabins": "economy,business,first"},
    # 3. Japan <-> Hawaii
    {"name": "JP_to_Hawaii", "origins": "HND,NRT,KIX,FUK", "destinations": "HNL,KOA", "cabins": "economy,business,first"},
    {"name": "Hawaii_to_JP", "origins": "HNL,KOA", "destinations": "HND,NRT,KIX,FUK", "cabins": "economy,business,first"},
    # 4. Japan <-> Oceania (Sydney, Melbourne, Brisbane, Auckland)
    {"name": "JP_to_Oceania", "origins": "HND,NRT,KIX", "destinations": "SYD,MEL,BNE,AKL", "cabins": "economy,business,first"},
    {"name": "Oceania_to_JP", "origins": "SYD,MEL,BNE,AKL", "destinations": "HND,NRT,KIX", "cabins": "economy,business,first"},
    # 5. Japan <-> North America (LAX, SFO, JFK, ORD, DFW, SEA)
    {"name": "JP_to_US", "origins": "HND,NRT,KIX", "destinations": "LAX,SFO,JFK,ORD,DFW,SEA", "cabins": "economy,business,first"},
    {"name": "US_to_JP", "origins": "LAX,SFO,JFK,ORD,DFW,SEA", "destinations": "HND,NRT,KIX", "cabins": "economy,business,first"},
    # 6. Japan <-> Europe (LHR, CDG, FRA, MUC, ZRH, HEL, FCO)
    {"name": "JP_to_Europe", "origins": "HND,NRT,KIX", "destinations": "LHR,CDG,FRA,MUC,ZRH,HEL,FCO", "cabins": "economy,business,first"},
    {"name": "Europe_to_JP", "origins": "LHR,CDG,FRA,MUC,ZRH,HEL,FCO", "destinations": "HND,NRT,KIX", "cabins": "economy,business,first"},
    # 7. Japan <-> Middle East (DOH, AUH, DXB)
    {"name": "JP_to_MiddleEast", "origins": "HND,NRT,KIX", "destinations": "DOH,AUH,DXB", "cabins": "business,first"},
    {"name": "MiddleEast_to_JP", "origins": "DOH,AUH,DXB", "destinations": "HND,NRT,KIX", "cabins": "business,first"},
    # 8. Flagship Global Corridors (SQ A380 Suites, Etihad Apartment, Qsuite Maldives/Seychelles, Fifth Freedom)
    {"name": "SIN_to_Flagship", "origins": "SIN", "destinations": "SYD,AKL,DPS,MLE,LHR,FRA,ZRH", "cabins": "business,first"},
    {"name": "Flagship_to_SIN", "origins": "SYD,AKL,DPS,MLE,LHR,FRA,ZRH", "destinations": "SIN", "cabins": "business,first"},
    {"name": "DOH_to_Resorts_EU", "origins": "DOH", "destinations": "MLE,SEZ,DXB,LHR,CDG", "cabins": "business,first"},
    {"name": "AUH_to_EU_US", "origins": "AUH", "destinations": "LHR,CDG,JFK,FRA", "cabins": "business,first"},
    {"name": "EU_to_AUH", "origins": "LHR,CDG,JFK,FRA", "destinations": "AUH", "cabins": "business,first"},
    {"name": "FifthFreedom_Global", "origins": "FRA,JFK,HKG", "destinations": "JFK,FRA,LAX,LHR,BKK", "cabins": "business,first"},
]
WEEKLY_ROUTE_BUNDLES = DAILY_ROUTE_BUNDLES

CSV_COLUMNS = [
    "date", "origin", "dest", "age_hours", "miles", "seats", "taxes", "currency",
    "carriers", "direct_carriers", "direct_miles", "status", "program", "product",
    "cabin", "source", "seating", "flight", "aircraft", "award_type", "hours",
    "Departs_raw", "Arrives_raw", "days", "future", "weekday", "month", "lead",
    "mr_direct", "mb_points", "mr_indirect_marriott", "mr_indirect_avios", "mb_path", "mr_best",
    "availability_id", "direct_avail",
]


def _next_holiday_window(today: dt.date) -> tuple[str, str, str]:
    """Return the next upcoming major Japanese family break window (name, start, end)."""
    candidates: list[tuple[str, dt.date, dt.date]] = []
    for y in (today.year, today.year + 1):
        candidates.extend([
            ("SpringBreak", dt.date(y, 3, 20), dt.date(y, 4, 5)),
            ("GW", dt.date(y, 4, 27), dt.date(y, 5, 6)),
            ("SummerBreak", dt.date(y, 7, 25), dt.date(y, 8, 31)),
            ("LateOct", dt.date(y, 10, 18), dt.date(y, 10, 31)),
            ("NewYear", dt.date(y, 12, 20), dt.date(y + 1, 1, 5)),
        ])
    future = [c for c in candidates if c[2] >= today + dt.timedelta(days=7)]
    future.sort(key=lambda c: c[1])
    name, s, e = future[0]
    return name, max(today, s).isoformat(), e.isoformat()


def build_sniper_bundles(today: dt.date) -> list[dict[str, Any]]:
    """
    Build targeted low-call (~24-35 calls) sniper bundles for JAL 360d / ANA 355d
    release-window hunting (00:15 JST & 09:15 JST), last-minute 16d drops, Late Oct,
    and the next upcoming Japanese family break (3/20-4/5, GW, 7/25-8/31, 12/20-1/5).
    """
    far_start = (today + dt.timedelta(days=325)).isoformat()
    far_end = (today + dt.timedelta(days=365)).isoformat()
    lm_start = today.isoformat()
    lm_end = (today + dt.timedelta(days=16)).isoformat()

    oct_year = today.year if (today.month, today.day) <= (10, 29) else today.year + 1
    oct_start = max(today, dt.date(oct_year, 10, 18)).isoformat()
    oct_end = dt.date(oct_year, 10, 31).isoformat()
    next_name, next_start, next_end = _next_holiday_window(today)

    sniper_corridors = [
        # Priority 0: Dedicated Japan <-> Honolulu Business/First (never crowded out by Oceania pagination)
        ("JP_Hawaii_Out", "HND,NRT,KIX,FUK", "HNL,KOA", "business,first"),
        ("JP_Hawaii_Back", "HNL,KOA", "HND,NRT,KIX,FUK", "business,first"),
        ("JP_Domestic_Out", "HND,NRT", "CTS,OKA,ISG,MMY,FUK,KOJ,KMI,KMJ,NGS,OIT", "economy"),
        ("JP_Domestic_Back", "CTS,OKA,ISG,MMY,FUK,KOJ,KMI,KMJ,NGS,OIT", "HND,NRT", "economy"),
        ("JP_Asia_Out", "HND,NRT,KIX,FUK,NGO", "SIN,BKK,HKG,TPE,ICN,GUM,DPS", "economy,business,first"),
        ("JP_Asia_Back", "SIN,BKK,HKG,TPE,ICN,GUM,DPS", "HND,NRT,KIX,FUK,NGO", "economy,business,first"),
        ("JP_Oceania_Out", "HND,NRT,KIX", "SYD,MEL,AKL", "economy,business,first"),
        ("JP_Oceania_Back", "SYD,MEL,AKL", "HND,NRT,KIX", "economy,business,first"),
        ("JP_Long_Out", "HND,NRT,KIX", "JFK,LAX,SFO,ORD,DFW,LHR,CDG,FRA,MUC,ZRH,DOH,AUH,DXB", "business,first"),
        ("JP_Long_Back", "JFK,LAX,SFO,ORD,DFW,LHR,CDG,FRA,MUC,ZRH,DOH,AUH,DXB", "HND,NRT,KIX", "business,first"),
        ("Global_RareFirst", "SIN,AUH,FRA,MUC,HKG,DXB", "SYD,AKL,LHR,CDG,JFK,LAX,HND,NRT,SIN", "first"),
    ]

    bundles: list[dict[str, Any]] = []
    # 1. Newly opened 325-365d window (JAL 360d / ANA 355d / Atmos 330d)
    for tag, orig, dest, cab in sniper_corridors:
        bundles.append({
            "name": f"Sniper360d_{tag}",
            "origins": orig, "destinations": dest, "cabins": cab,
            "start_date": far_start, "end_date": far_end, "max_pages": 1,
        })
    # 2. Next upcoming family holiday window (Spring 3/20-4/5, GW, Summer 7/25-8/31, LateOct, NewYear 12/20-1/5)
    for tag, orig, dest, cab in sniper_corridors[:6]:
        bundles.append({
            "name": f"Sniper{next_name}_{tag}",
            "origins": orig, "destinations": dest, "cabins": cab,
            "start_date": next_start, "end_date": next_end, "max_pages": 1,
        })
    # 3. Dedicated Late October watch (if next holiday wasn't already LateOct)
    if next_name != "LateOct":
        for tag, orig, dest, cab in sniper_corridors[:4]:
            bundles.append({
                "name": f"SniperLateOct_{tag}",
                "origins": orig, "destinations": dest, "cabins": cab,
                "start_date": oct_start, "end_date": oct_end, "max_pages": 1,
            })
    # 4. Last-minute 0-16d release radar (LH First, ANA THE Suite, JAL First, weekend Fri-Sun)
    for tag, orig, dest, cab in sniper_corridors:
        bundles.append({
            "name": f"Sniper16d_{tag}",
            "origins": orig, "destinations": dest, "cabins": cab,
            "start_date": lm_start, "end_date": lm_end, "max_pages": 1,
        })
    return bundles


def fetch_trip_details(
    api_key: str,
    availability_id: str,
    cabin: str,
    min_seats: int = 1,
    prefer_evening: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """
    Call `GET /partnerapi/trips/{id}` to extract exact flight numbers, aircraft,
    departure/arrival times, nonstop status, duration, and direct booking link.
    """
    if not api_key or not availability_id:
        return None, {}
    url = f"{API_TRIPS_BASE}/{urllib.parse.quote(availability_id, safe='')}?include_filtered=false"
    req = urllib.request.Request(
        url,
        headers={
            "Partner-Authorization": api_key,
            "Accept": "application/json",
            "User-Agent": "MilesWorldDailyAnalyzer/2.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            headers = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RuntimeError("Seats.aero rate limit exceeded (HTTP 429) on /trips") from e
        return None, {}
    except Exception:
        return None, {}

    trips = body.get("data") or []
    booking_links = body.get("booking_links") or []
    primary_link = ""
    for bl in booking_links:
        if isinstance(bl, dict) and bl.get("link"):
            if bl.get("primary") or not primary_link:
                primary_link = bl["link"]

    cab_norm = cabin.strip().lower()
    cab_aliases = {
        "first": {"first", "f"},
        "business": {"business", "j"},
        "premium economy": {"premium", "premium economy", "w"},
        "economy": {"economy", "y"},
    }.get(cab_norm, {cab_norm})

    candidates: list[dict[str, Any]] = []
    for t in trips:
        tcab = str(t.get("Cabin") or "").strip().lower()
        if tcab and tcab not in cab_aliases:
            continue
        rem = int(t.get("RemainingSeats") or 0)
        if min_seats > 1 and rem > 0 and rem < min_seats:
            continue
        candidates.append(t)

    if not candidates:
        candidates = [t for t in trips if str(t.get("Cabin") or "").strip().lower() in cab_aliases] or trips
    if not candidates:
        return None, headers

    def parse_hhmm(iso_str: str) -> tuple[str, int | None]:
        if not iso_str:
            return "", None
        # Keep local clock HH:MM directly from ISO timestamp (e.g. 2027-10-26T18:30:00Z -> 18:30)
        m_idx = iso_str.find("T")
        if m_idx != -1 and len(iso_str) >= m_idx + 6:
            hhmm = iso_str[m_idx + 1:m_idx + 6]
            try:
                return hhmm, int(hhmm[:2])
            except ValueError:
                return hhmm, None
        return "", None

    def rank_trip(t: dict[str, Any]) -> tuple[Any, ...]:
        stops = int(t.get("Stops") if t.get("Stops") is not None else 9)
        _, dep_h = parse_hhmm(str(t.get("DepartsAt") or ""))
        evening_rank = 0 if (prefer_evening and dep_h is not None and dep_h >= 17) else 1
        miles = int(t.get("MileageCost") or 10**9)
        dur = int(t.get("TotalDuration") or 10**6)
        return (stops > 0, evening_rank, stops, miles, dur)

    best = min(candidates, key=rank_trip)
    segs = best.get("AvailabilitySegments") or []
    aircraft_parts: list[str] = []
    flight_parts: list[str] = []
    for s in segs:
        fn = (s.get("FlightNumber") or "").strip()
        if fn and fn not in flight_parts:
            flight_parts.append(fn)
        ac = (s.get("AircraftName") or s.get("AircraftCode") or "").strip()
        if ac and ac not in aircraft_parts:
            aircraft_parts.append(ac)

    flights = (best.get("FlightNumbers") or ", ".join(flight_parts)).strip()
    if not aircraft_parts and best.get("Aircraft"):
        ac_raw = best.get("Aircraft")
        if isinstance(ac_raw, list):
            aircraft_parts = [str(x).strip() for x in ac_raw if str(x).strip()]
        elif isinstance(ac_raw, str):
            aircraft_parts = [ac_raw.strip()]

    dep_hhmm, dep_hour = parse_hhmm(str(best.get("DepartsAt") or (segs[0].get("DepartsAt") if segs else "") or ""))
    arr_hhmm, _ = parse_hhmm(str(best.get("ArrivesAt") or (segs[-1].get("ArrivesAt") if segs else "") or ""))
    stops_val = int(best.get("Stops")) if best.get("Stops") is not None else max(0, len(segs) - 1)
    dur_min = int(best.get("TotalDuration") or 0) or None

    return {
        "flight": flights,
        "aircraft": " / ".join(dict.fromkeys(aircraft_parts)),
        "stops": stops_val,
        "duration_min": dur_min,
        "dep_time": dep_hhmm,
        "arr_time": arr_hhmm,
        "dep_hour": dep_hour,
        "booking_link": primary_link,
    }, headers


def fetch_page(api_key: str, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    url = f"{API_BASE}?{query}"
    req = urllib.request.Request(
        url,
        headers={
            "Partner-Authorization": api_key,
            "Accept": "application/json",
            "User-Agent": "MilesWorldWeeklyAnalyzer/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return body, headers
    except urllib.error.HTTPError as e:
        if e.code == 429:
            retry = e.headers.get("Retry-After", "60")
            raise RuntimeError(f"Seats.aero rate limit exceeded (HTTP 429). Retry-After={retry}s") from e
        err_text = e.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Seats.aero HTTP {e.code}: {err_text}") from e


def expand_availability_item(item: dict[str, Any], today: dt.date) -> list[dict[str, Any]]:
    """Expand one Seats.aero Availability JSON object into per-cabin normalized rows."""
    route = item.get("Route") or {}
    origin = route.get("OriginAirport") or item.get("OriginAirport") or ""
    dest = route.get("DestinationAirport") or item.get("DestinationAirport") or ""
    source_raw = item.get("Source") or route.get("Source") or ""
    program = normalize_program(source_raw)
    date_str = (item.get("Date") or "")[:10]
    if not origin or not dest or not date_str:
        return []

    try:
        dep_date = dt.date.fromisoformat(date_str)
        days_ahead = (dep_date - today).days
        weekday = dep_date.strftime("%A")
        month = dep_date.strftime("%Y-%m")
    except ValueError:
        days_ahead = 0
        weekday = ""
        month = date_str[:7]

    if days_ahead <= 3:
        lead = "0-3"
    elif days_ahead <= 14:
        lead = "4-14"
    elif days_ahead <= 30:
        lead = "15-30"
    elif days_ahead <= 90:
        lead = "31-90"
    elif days_ahead <= 180:
        lead = "91-180"
    else:
        lead = "181+"

    updated_at = item.get("UpdatedAt") or ""
    age_hours = ""
    if updated_at:
        try:
            u_dt = dt.datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            age_hours = str(round((dt.datetime.now(dt.timezone.utc) - u_dt).total_seconds() / 3600, 1))
        except ValueError:
            pass

    cabin_specs = [
        ("Y", "Economy"),
        ("W", "Premium Economy"),
        ("J", "Business"),
        ("F", "First"),
    ]
    rows: list[dict[str, Any]] = []
    for code, cabin_name in cabin_specs:
        avail = item.get(f"{code}Available")
        miles_raw = item.get(f"{code}MileageCostRaw") or item.get(f"{code}MileageCost")
        try:
            miles = float(miles_raw) if miles_raw not in (None, "", 0, "0") else 0.0
        except (TypeError, ValueError):
            miles = 0.0

        seats_raw = item.get(f"{code}RemainingSeats")
        seats = float(seats_raw) if seats_raw not in (None, "") else 0.0
        taxes_raw = item.get(f"{code}TotalTaxes")
        # Seats.aero reports taxes in minor currency units (cents) on newer endpoints; normalize if > 50000 for non-JPY
        currency = item.get("TaxesCurrency") or ""
        taxes_val: Any = ""
        if taxes_raw not in (None, "", 0):
            try:
                t_num = float(taxes_raw)
                if currency and currency.upper() != "JPY" and t_num > 2000:
                    t_num = round(t_num / 100.0, 2)
                taxes_val = t_num
            except (TypeError, ValueError):
                taxes_val = ""

        carriers = item.get(f"{code}Airlines") or item.get(f"{code}DirectAirlines") or ""
        direct_carriers = item.get(f"{code}DirectAirlines") or ""
        direct_miles = item.get(f"{code}DirectMileageCostRaw") or item.get(f"{code}DirectMileageCost") or ""

        if not avail and miles <= 0:
            continue
        if avail and miles > 0 and seats > 0:
            status = "positive"
        elif avail and miles > 0 and seats == 0:
            status = "unknown"
        elif miles > 0:
            status = "zero"
        else:
            status = "not_listed"

        pts = calc_all_currencies(program, miles) if miles > 0 else {}
        product = carriers.split(",")[0].strip() if carriers else program
        avail_id = str(item.get("ID") or "").strip()
        direct_avail = "True" if item.get(f"{code}Direct") else ("False" if f"{code}Direct" in item else "")

        rows.append({
            "date": date_str,
            "origin": origin,
            "dest": dest,
            "age_hours": age_hours,
            "miles": miles if miles > 0 else "",
            "seats": seats if seats > 0 else "",
            "taxes": taxes_val,
            "currency": currency,
            "carriers": carriers,
            "direct_carriers": direct_carriers,
            "direct_miles": direct_miles,
            "status": status,
            "program": program,
            "product": product,
            "cabin": cabin_name,
            "source": f"seats.aero API ({source_raw})",
            "seating": "",
            "flight": "",
            "aircraft": "",
            "award_type": "Seats.aero Cached Search",
            "hours": "",
            "Departs_raw": "",
            "Arrives_raw": "",
            "days": days_ahead,
            "future": "True" if days_ahead >= 0 else "False",
            "weekday": weekday,
            "month": month,
            "lead": lead,
            "mr_direct": pts.get("amex_direct") or "",
            "mb_points": pts.get("mb_points") or "",
            "mr_indirect_marriott": pts.get("amex_via_marriott") or "",
            "mr_indirect_avios": pts.get("amex_avios_hub") or "",
            "mb_path": pts.get("mb_path") or "",
            "mr_best": pts.get("amex_best") or "",
            "availability_id": avail_id,
            "direct_avail": direct_avail,
        })
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync award availability via Seats.aero Pro API")
    parser.add_argument("--mode", choices=["daily", "weekly", "sniper", "custom"], default="daily")
    parser.add_argument("--origins", default="", help="Comma-separated origins for custom mode")
    parser.add_argument("--destinations", default="", help="Comma-separated destinations for custom mode")
    parser.add_argument("--cabins", default="economy,business,first", help="Cabins filter")
    parser.add_argument("--sources", default="", help="Optional comma-separated seats.aero sources")
    parser.add_argument("--days-ahead", type=int, default=360, help="Search window in days (covers JAL 360d / ANA 355d)")
    parser.add_argument("--max-calls", type=int, default=80, help="Safety cap on API calls per run")
    parser.add_argument("--max-pages-per-bundle", type=int, default=2, help="Max pagination pages per bundle")
    parser.add_argument("--only-direct", action="store_true", help="Request direct flights only")
    parser.add_argument("--out", default="data/live_awards.csv", help="Output CSV path")
    parser.add_argument("--meta", default="data/sync_meta.json", help="Sync metadata JSON path")
    args = parser.parse_args()

    api_key = os.environ.get("SEATS_AERO_API_KEY", "").strip()
    if not api_key:
        print("SEATS_AERO_API_KEY is not set. Skipping live API fetch (baseline snapshot mode).", file=sys.stderr)
        return 2

    today = dt.date.today()
    start_date = today.isoformat()
    end_date = (today + dt.timedelta(days=args.days_ahead)).isoformat()

    if args.mode == "custom":
        if not args.origins or not args.destinations:
            print("Custom mode requires --origins and --destinations", file=sys.stderr)
            return 1
        bundles = [{
            "name": f"Custom_{args.origins}_to_{args.destinations}",
            "origins": args.origins,
            "destinations": args.destinations,
            "cabins": args.cabins,
        }]
    elif args.mode == "sniper":
        bundles = build_sniper_bundles(today)
    else:
        bundles = DAILY_ROUTE_BUNDLES

    all_rows: list[dict[str, Any]] = []
    calls_made = 0
    remaining_quota: str | None = None
    errors: list[str] = []

    for bundle in bundles:
        if calls_made >= args.max_calls:
            break
        cursor = None
        bundle_pages = int(bundle.get("max_pages", args.max_pages_per_bundle))
        for page in range(bundle_pages):
            if calls_made >= args.max_calls:
                break
            params: dict[str, Any] = {
                "origin_airport": bundle["origins"],
                "destination_airport": bundle["destinations"],
                "start_date": bundle.get("start_date", start_date),
                "end_date": bundle.get("end_date", end_date),
                "take": 1000,
                "cabins": bundle.get("cabins", args.cabins),
            }
            if args.sources:
                params["sources"] = args.sources
            if args.only_direct:
                params["only_direct_flights"] = "true"
            if cursor:
                params["cursor"] = cursor

            try:
                body, headers = fetch_page(api_key, params)
                calls_made += 1
                remaining_quota = headers.get("x-ratelimit-remaining", remaining_quota)
                items = body.get("data") or []
                for it in items:
                    all_rows.extend(expand_availability_item(it, today))
                print(
                    f"[{bundle['name']} p{page+1}] items={len(items)} total_rows={len(all_rows)} "
                    f"calls={calls_made} remaining={remaining_quota}"
                )
                if not body.get("hasMore") or not body.get("cursor"):
                    break
                cursor = body.get("cursor")
                time.sleep(0.35)
            except Exception as exc:
                msg = f"{bundle['name']} p{page+1}: {exc}"
                print(f"WARN: {msg}", file=sys.stderr)
                errors.append(msg)
                break

    if not all_rows:
        print(
            f"ERROR: 0 award rows fetched ({calls_made} calls, errors={errors[:3]}). "
            "Refusing to overwrite live data with an empty snapshot.",
            file=sys.stderr,
        )
        return 1

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        w.writerows(all_rows)

    meta = {
        "mode": args.mode,
        "synced_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "calls_made": calls_made,
        "rate_limit_remaining": remaining_quota,
        "rows_fetched": len(all_rows),
        "window": {"start": start_date, "end": end_date},
        "errors": errors,
    }
    meta_path = Path(args.meta)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {len(all_rows):,} rows to {out_path} ({calls_made} API calls).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
