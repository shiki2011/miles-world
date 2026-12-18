#!/usr/bin/env python3
"""
Full Award Ticket Analysis Engine.
Processes either the baseline 430k+ row CSV archive OR a freshly synced
Seats.aero Pro API CSV (`data/live_awards.csv`) and outputs `data/report_data.json`.

Design guarantees (from prompt Section 8 & 10):
  - Strictly separates normal award tickets from upgrade-only inventory.
  - Strictly distinguishes `positive` (seats > 0), `unknown` (miles listed, seat count omitted),
    `zero` (explicit 0 seats), and `not_listed` (no price).
  - Never double-counts identical flight inventory across multiple programs (computes non-additive
    route-date-cabin deduplicated stats).
  - Never fabricates dates, seat counts, aircraft, or mile costs; every displayed record carries
    its true availability status (`スナップショット空席確認済` / `空席数未公表` / `制度チャート参照`).
"""

from __future__ import annotations
import argparse
import collections
import csv
import datetime as dt
import json
import math
import os
import statistics
import sys
from pathlib import Path
from typing import Any

from point_optimizer import (
    PROGRAMS,
    build_program_transfer_matrix,
    calc_all_currencies,
    estimate_cash_and_cpp,
    normalize_program,
    tax_to_jpy,
)
from editorial_catalog import (
    AIRPORT_NAMES_JA,
    DESTINATIONS_CATALOG,
    DOMESTIC_SWEET_SPOTS,
    DREAM_PLAN_TEMPLATES,
    FLAGSHIP_CABINS,
    PHOTOS,
    POINT_BUDGET_TIERS,
    PROGRAM_CONVENIENCE_RANKING,
)
from family_alerts import (
    enrich_with_seats_aero_trips,
    extract_family_calendar_deals,
    extract_rare_first_duo,
)
from honolulu_watch import HAWAII_AIRPORTS, build_honolulu_watch, enrich_honolulu_with_trips
from solaseed_watch import build_solaseed_watch_payload

JAPAN_AIRPORTS = {
    "HND", "NRT", "KIX", "ITM", "FUK", "CTS", "NGO", "OKA", "ISG", "MMY", "KOJ",
    "SDJ", "HIJ", "KMJ", "MYJ", "TAK", "KMI", "OIT", "NGS", "KMQ", "TOY",
}
NEAR_ASIA_AIRPORTS = {
    "ICN", "GMP", "PUS", "TPE", "TSA", "KHH", "HKG", "MFM", "PVG", "SHA",
    "PEK", "PKX", "SIN", "BKK", "KUL", "SGN", "HAN", "DAD", "DPS", "GUM", "MNL",
}
CARRIER_HUBS = {
    "Singapore": {"SIN"},
    "Qatar": {"DOH"},
    "Etihad": {"AUH"},
    "Cathay export": {"HKG"},
    "JAL": JAPAN_AIRPORTS,
    "ANA": JAPAN_AIRPORTS,
    "Lufthansa": {"FRA", "MUC"},
}


def safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def city_ja(code: str) -> str:
    return AIRPORT_NAMES_JA.get(code, code)


def format_record(row: dict[str, Any]) -> dict[str, Any]:
    """Build a compact enriched award record with all 3 point currencies & cash value."""
    prog = normalize_program(row["program"])
    miles = safe_float(row["miles"]) or 0.0
    seats = safe_float(row["seats"])
    taxes = safe_float(row["taxes"])
    currency = (row.get("currency") or "").strip().upper()
    taxes_jpy = tax_to_jpy(taxes, currency)
    pts = calc_all_currencies(prog, miles)
    val = estimate_cash_and_cpp(row["origin"], row["dest"], row["cabin"], miles, taxes_jpy)
    status = row["status"]
    badge = (
        "スナップショット空席確認済" if status == "positive"
        else ("空席数未公表（マイル表示）" if status == "unknown" else status)
    )
    hours = safe_float(row.get("hours"))
    return {
        "date": row["date"],
        "origin": row["origin"],
        "dest": row["dest"],
        "origin_ja": city_ja(row["origin"]),
        "dest_ja": city_ja(row["dest"]),
        "product": row.get("product") or prog,
        "program": prog,
        "cabin": row["cabin"],
        "miles": int(round(miles)),
        "seats": int(round(seats)) if seats is not None and seats > 0 else None,
        "status": status,
        "status_badge": badge,
        "taxes": round(taxes, 2) if taxes is not None else None,
        "currency": currency or None,
        "taxes_jpy": taxes_jpy,
        "flight": row.get("flight") or "",
        "aircraft": row.get("aircraft") or "",
        "hours": round(hours, 1) if hours is not None and 0.5 <= hours <= 24 else None,
        "amex_direct": pts["amex_direct"],
        "amex_best": pts["amex_best"],
        "amex_path": pts["amex_path"],
        "mb_points": pts["mb_points"],
        "mb_path": pts["mb_path"],
        "vpoint_best": pts["vpoint_best"],
        "vpoint_alt": pts["vpoint_alt"],
        "vpoint_path": pts["vpoint_path"],
        "transfer_tier": pts["transfer_tier"],
        "tier_code": pts["tier_code"],
        "cash_ref_jpy": val["cash_ref_jpy"],
        "yen_per_mile": val["yen_per_mile"],
        "booking_url": PROGRAMS.get(prog, {}).get("booking_url", ""),
        "is_japan": (row["origin"] in JAPAN_AIRPORTS or row["dest"] in JAPAN_AIRPORTS),
    }


def analyze(
    award_csv: Path,
    upgrade_csv: Path | None,
    files_csv: Path | None,
    sync_meta: dict[str, Any] | None,
    enrich_trips: bool = False,
    max_trip_calls: int = 35,
    check_solaseed_news: bool = False,
) -> dict[str, Any]:
    total_rows = 0
    status_counts = collections.Counter()
    cabin_counts = collections.Counter()
    program_counts = collections.Counter()
    product_counts = collections.Counter()
    date_min, date_max = "9999-99-99", "0000-00-00"

    # Non-additive route-date deduplication: (product, date, origin, dest, cabin) -> list of (prog, miles, seats, status, row)
    route_date_map: dict[tuple[str, str, str, str, str], list[tuple[str, float, float, str, dict[str, Any]]]] = collections.defaultdict(list)
    # First vs Business within same (product, date, origin, dest, program)
    fb_map: dict[tuple[str, str, str, str, str], dict[str, tuple[float, float, str, dict[str, Any]]]] = collections.defaultdict(dict)
    # Program-cabin-status miles lists for distributions; per-route miles for IQR outliers
    prog_cab_status: dict[tuple[str, str, str], list[float]] = collections.defaultdict(list)
    route_iqr_rows: dict[tuple[str, str, str, str, str], list[tuple[float, str, dict[str, Any]]]] = collections.defaultdict(list)
    # Direction counts (product, prog, cabin, origin, dest) -> set of dates
    dir_dates: dict[tuple[str, str, str, str, str], set[str]] = collections.defaultdict(set)
    # Weekday / Month / Lead stats (SQ flight-level AND all-positive-zero)
    sq_weekday: dict[tuple[str, str], list[int]] = collections.defaultdict(lambda: [0, 0])  # [positive, zero]
    sq_month: dict[tuple[str, str], list[int]] = collections.defaultdict(lambda: [0, 0])
    sq_lead: dict[tuple[str, str], list[int]] = collections.defaultdict(lambda: [0, 0])
    all_weekday: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    all_month: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    all_lead: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])

    # Tax distributions by program (in JPY)
    prog_taxes_jpy: dict[str, list[int]] = collections.defaultdict(list)

    # Collections for rankings & spotlights
    best_by_key: dict[tuple[str, str, str, str, str, str], tuple[float, float, dict[str, Any]]] = {}
    jp_group_4: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    jp_group_2: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    positive_jp_4_rows: list[dict[str, Any]] = []
    positive_first_2_rows: list[dict[str, Any]] = []
    positive_hnl_prem_rows: list[dict[str, Any]] = []
    first_2plus_routes: dict[tuple[str, str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    first_3plus_count = 0
    first_4plus_count = 0
    first_2plus_count = 0
    first_4plus_samples: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    fifth_freedom_routes: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    long_per_hour: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}
    low_tax_candidates: dict[tuple[str, str, str, str, str], tuple[float, float, dict[str, Any]]] = {}
    dest_avail_counts: dict[str, dict[str, int]] = collections.defaultdict(lambda: {"rows": 0, "biz_pos": 0, "first_pos": 0, "group4_pos": 0})

    # Matcher index for Dream Plans & Flagship Cabins: (product, origin, dest, cabin, program) -> list of compact tuples
    plan_index: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    cabin_index: dict[tuple[str, str], dict[str, Any]] = collections.defaultdict(lambda: {"pos": 0, "unknown": 0, "seats2": 0, "seats4": 0, "min_miles": None, "sample": None})

    print(f"Reading award rows from {award_csv} ...")
    with award_csv.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total_rows += 1
            d = row.get("date") or ""
            if d:
                if d < date_min:
                    date_min = d
                if d > date_max:
                    date_max = d
            st = (row.get("status") or "").strip()
            cab = (row.get("cabin") or "").strip()
            prog = normalize_program(row.get("program") or "")
            prod = (row.get("product") or prog).strip()
            orig = (row.get("origin") or "").strip().upper()
            dest = (row.get("dest") or "").strip().upper()
            miles = safe_float(row.get("miles"))
            seats = safe_float(row.get("seats")) or 0.0
            taxes = safe_float(row.get("taxes"))
            curr = (row.get("currency") or "").strip().upper()
            hours = safe_float(row.get("hours"))
            wk = row.get("weekday") or ""
            mo = row.get("month") or (d[:7] if d else "")
            days_f = safe_float(row.get("days"))
            if days_f is not None:
                if days_f <= 3:
                    ld = "0-3"
                elif days_f <= 14:
                    ld = "4-14"
                elif days_f <= 30:
                    ld = "15-30"
                elif days_f <= 60:
                    ld = "31-60"
                elif days_f <= 120:
                    ld = "61-120"
                elif days_f <= 240:
                    ld = "121-240"
                else:
                    ld = "241+"
            else:
                ld = row.get("lead") or ""

            status_counts[st] += 1
            cabin_counts[cab] += 1
            program_counts[prog] += 1
            product_counts[prod] += 1

            # Weekday / Month / Lead stats (positive vs zero only)
            if st in ("positive", "zero"):
                idx = 0 if st == "positive" else 1
                if wk:
                    all_weekday[wk][idx] += 1
                if mo:
                    all_month[mo][idx] += 1
                if ld:
                    all_lead[ld][idx] += 1
                if prod == "Singapore":
                    if wk:
                        sq_weekday[(wk, cab)][idx] += 1
                    if mo:
                        sq_month[(mo, cab)][idx] += 1
                    if ld:
                        sq_lead[(ld, cab)][idx] += 1

            if st not in ("positive", "unknown") or not miles or miles <= 0:
                continue

            # Valid priced availability (positive or unknown seats)
            prog_cab_status[(prog, cab, st)].append(miles)
            dir_dates[(prod, prog, cab, orig, dest)].add(d)

            # Destination counters
            for ap in (orig, dest):
                dest_avail_counts[ap]["rows"] += 1
                if st == "positive":
                    if cab == "Business":
                        dest_avail_counts[ap]["biz_pos"] += 1
                    elif cab == "First":
                        dest_avail_counts[ap]["first_pos"] += 1
                    if seats >= 4:
                        dest_avail_counts[ap]["group4_pos"] += 1

            # Taxes by program
            tjpy = tax_to_jpy(taxes, curr)
            if tjpy is not None and tjpy >= 0:
                prog_taxes_jpy[prog].append(tjpy)

            # Keep compact row snapshot for downstream queries
            slim = {
                "date": d, "origin": orig, "dest": dest, "product": prod, "program": prog,
                "cabin": cab, "miles": miles, "seats": seats, "status": st,
                "taxes": taxes, "currency": curr, "flight": row.get("flight") or "",
                "aircraft": row.get("aircraft") or "", "hours": hours,
                "departs_raw": row.get("Departs_raw") or "",
                "arrives_raw": row.get("Arrives_raw") or "",
                "availability_id": row.get("availability_id") or "",
                "direct_avail": row.get("direct_avail") or "",
            }
            is_domestic_jp = (orig in JAPAN_AIRPORTS and dest in JAPAN_AIRPORTS)
            if st == "positive" and seats >= 4 and (orig in JAPAN_AIRPORTS or dest in JAPAN_AIRPORTS):
                if not (is_domestic_jp and cab in ("Business", "First")):
                    positive_jp_4_rows.append(slim)
            if st == "positive" and cab == "First" and seats >= 2 and not is_domestic_jp:
                positive_first_2_rows.append(slim)
            if st == "positive" and cab in ("Business", "First") and seats >= 2 and (
                (orig in JAPAN_AIRPORTS and dest in HAWAII_AIRPORTS)
                or (dest in JAPAN_AIRPORTS and orig in HAWAII_AIRPORTS)
            ):
                positive_hnl_prem_rows.append(slim)

            # Route-date non-additive map
            route_date_map[(prod, d, orig, dest, cab)].append((prog, miles, seats, st, slim))

            # First vs Business map (positive only preferred, else keep lowest)
            if cab in ("Business", "First"):
                fb_key = (prod, d, orig, dest, prog)
                prev = fb_map[fb_key].get(cab)
                if prev is None or (st == "positive" and prev[2] != "positive") or (st == prev[2] and miles < prev[0]):
                    fb_map[fb_key][cab] = (miles, seats, st, slim)

            # Cabin index for Section 4
            for ckey in ((prod, cab), (prod, f"{cab}:{slim['aircraft']}")):
                ci = cabin_index[ckey]
                if st == "positive":
                    ci["pos"] += 1
                    if seats >= 2:
                        ci["seats2"] += 1
                    if seats >= 4:
                        ci["seats4"] += 1
                else:
                    ci["unknown"] += 1
                if ci["min_miles"] is None or miles < ci["min_miles"]:
                    ci["min_miles"] = miles
                    ci["sample"] = slim

            # Plan index (keep up to best 6 rows per key: lowest miles & highest seats)
            pkey = (prod, orig, dest, cab, prog)
            plist = plan_index[pkey]
            if len(plist) < 6:
                plist.append(slim)
            else:
                # Keep best mix of min miles and max seats
                worst_i = max(range(len(plist)), key=lambda i: (plist[i]["miles"], -plist[i]["seats"]))
                if (miles, -seats) < (plist[worst_i]["miles"], -plist[worst_i]["seats"]) or seats > max(x["seats"] for x in plist):
                    plist[worst_i] = slim

            # Best row per (origin, dest, cabin, program, product, status) for Rankings & Explorer
            bkey = (orig, dest, cab, prog, prod, st)
            cur = best_by_key.get(bkey)
            if cur is None or (miles, -seats, d) < (cur[0], -cur[1], cur[2]["date"]):
                best_by_key[bkey] = (miles, seats, slim)

            # Per-route rows for IQR outlier detection (includes priced positive & unknown so Flexi baseline is captured)
            route_iqr_rows[(prod, prog, cab, orig, dest)].append((miles, st, slim))

            if st == "positive":

                # Japan 4+ & 2+ seats spotlights (domestic: Economy only)
                if orig in JAPAN_AIRPORTS or dest in JAPAN_AIRPORTS:
                    if not (is_domestic_jp and cab in ("Business", "First")):
                        if seats >= 4:
                            jp_group_4[(orig, dest, cab, prog, prod)].append(slim)
                        if seats >= 2:
                            jp_group_2[(orig, dest, cab, prog, prod)].append(slim)

                # Rare First Class group seats (international First only)
                if cab == "First" and not is_domestic_jp:
                    if seats >= 2:
                        first_2plus_count += 1
                        first_2plus_routes[(orig, dest, prog, prod)].append(slim)
                    if seats >= 3:
                        first_3plus_count += 1
                    if seats >= 4:
                        first_4plus_count += 1
                        f4k = (orig, dest, prog, prod)
                        if f4k not in first_4plus_samples or (miles, -seats) < (first_4plus_samples[f4k]["miles"], -first_4plus_samples[f4k]["seats"]):
                            first_4plus_samples[f4k] = slim

                # Long-haul miles per hour efficiency
                if hours is not None and hours >= 6.0 and cab in ("Business", "First"):
                    mph = miles / hours
                    lk = (orig, dest, cab, prog)
                    if lk not in long_per_hour or mph < long_per_hour[lk][0]:
                        long_per_hour[lk] = (mph, slim)

                # Low miles + low tax
                if tjpy is not None and tjpy <= 20000 and miles <= 95000:
                    ltk = (orig, dest, cab, prog, curr)
                    if ltk not in low_tax_candidates or (miles, tjpy) < (low_tax_candidates[ltk][0], low_tax_candidates[ltk][1]):
                        low_tax_candidates[ltk] = (miles, tjpy, slim)

            # Fifth freedom detection
            hubs = CARRIER_HUBS.get(prod, set())
            if hubs and orig not in hubs and dest not in hubs:
                fifth_freedom_routes[(orig, dest, cab, prog, prod)].append(slim)

    print(f"Processed {total_rows:,} award rows ({len(route_date_map):,} unique non-additive route-date-cabin combos).")

    # --- Upgrade rows (strictly separated!) ---
    upgrade_summary: dict[str, Any] = {"total_rows": 0, "by_source": [], "japan_top": []}
    if upgrade_csv and upgrade_csv.exists():
        u_src = collections.Counter()
        u_jp = collections.Counter()
        with upgrade_csv.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                upgrade_summary["total_rows"] += 1
                s = r.get("source") or "unknown"
                u_src[s] += 1
                o, dst = (r.get("origin") or "").upper(), (r.get("dest") or "").upper()
                if o in JAPAN_AIRPORTS or dst in JAPAN_AIRPORTS:
                    u_jp[(s, o, dst, r.get("aircraft") or "", r.get("upgrade_to_cabin") or "")] += 1
        upgrade_summary["by_source"] = [{"source": k, "rows": v} for k, v in u_src.most_common()]
        upgrade_summary["japan_top"] = [
            {"source": k[0], "origin": k[1], "dest": k[2], "route_ja": f"{city_ja(k[1])} → {city_ja(k[2])}", "aircraft": k[3], "cabin": k[4] or "Upgrade", "rows": v}
            for k, v in u_jp.most_common(15)
        ]

    # --- Source files audit ---
    source_files: list[dict[str, Any]] = []
    if files_csv and files_csv.exists():
        with files_csv.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                source_files.append({
                    "file": r.get("file", ""),
                    "type": r.get("type", ""),
                    "raw_rows": int(r.get("raw_rows") or 0),
                    "unique_rows": int(r.get("unique_rows") or 0),
                    "note": r.get("note", ""),
                })

    # --- Japan Family of 4 (4+ seats) & Duo (2+ seats) Spotlights ---
    def summarize_group_routes(bucket: dict, min_pax: int, limit: int = 18) -> list[dict[str, Any]]:
        out = []
        for (o, dst, cab, prog, prod), rows in bucket.items():
            rows.sort(key=lambda x: (x["miles"], -x["seats"], x["date"]))
            best = format_record(rows[0])
            max_seats = int(max(x["seats"] for x in rows))
            days_avail = len({x["date"] for x in rows})
            # Compute group totals
            best["days_avail"] = days_avail
            best["max_seats"] = max_seats
            best["group_pax"] = min_pax
            best["group_miles_ow"] = best["miles"] * min_pax
            best["group_amex_ow"] = best["amex_best"] * min_pax if best["amex_best"] else None
            best["group_mb_ow"] = best["mb_points"] * min_pax if best["mb_points"] else None
            best["group_vpoint_ow"] = best["vpoint_best"] * min_pax if best["vpoint_best"] else None
            best["group_tax_jpy_ow"] = best["taxes_jpy"] * min_pax if best["taxes_jpy"] is not None else None
            best["group_cash_ref_ow"] = best["cash_ref_jpy"] * min_pax
            out.append(best)
        # Prioritize First & Business with strong availability & low miles
        cab_order = {"First": 0, "Business": 1, "Premium Economy": 2, "Economy": 3}
        out.sort(key=lambda x: (cab_order.get(x["cabin"], 9), x["miles"], -x["days_avail"]))
        # Diversify: pick best First, best Business, and top Economy
        firsts = [x for x in out if x["cabin"] == "First"][:6]
        bizs = [x for x in out if x["cabin"] == "Business"][:10]
        econs = [x for x in out if x["cabin"] == "Economy"][:4]
        return (firsts + bizs + econs)[:limit]

    japan_family4_picks = summarize_group_routes(jp_group_4, 4, 20)
    japan_duo2_picks = summarize_group_routes(jp_group_2, 2, 20)

    # --- Section 5: Sweet Spots from Full Data ---
    # 5a. Program Price Gaps >= 2x (positive only preferred)
    price_gaps_all: list[dict[str, Any]] = []
    seen_gap_route: set[tuple[str, str, str, str]] = set()
    for (prod, d, o, dst, cab), entries in route_date_map.items():
        pos_entries = [e for e in entries if e[3] == "positive"]
        use_entries = pos_entries if len({e[0] for e in pos_entries}) >= 2 else entries
        by_prog: dict[str, tuple[str, float, float, str, dict[str, Any]]] = {}
        for e in use_entries:
            if e[0] not in by_prog or e[1] < by_prog[e[0]][1]:
                by_prog[e[0]] = e
        if len(by_prog) < 2:
            continue
        vals = sorted(by_prog.values(), key=lambda x: x[1])
        lo, hi = vals[0], vals[-1]
        ratio = hi[1] / lo[1] if lo[1] > 0 else 1.0
        if ratio >= 2.0:
            price_gaps_all.append({
                "product": prod, "date": d, "origin": o, "dest": dst,
                "route_ja": f"{city_ja(o)} → {city_ja(dst)}",
                "cabin": cab, "ratio": round(ratio, 2),
                "low_program": lo[0], "low_miles": int(lo[1]), "low_seats": int(lo[2]) if lo[2] else None,
                "low_status": lo[3], "low_pts": calc_all_currencies(lo[0], lo[1]),
                "high_program": hi[0], "high_miles": int(hi[1]),
                "saving_miles": int(hi[1] - lo[1]),
                "is_japan": (o in JAPAN_AIRPORTS or dst in JAPAN_AIRPORTS),
            })
    price_gaps_all.sort(key=lambda x: (x["low_status"] != "positive", not x["is_japan"], -x["ratio"]))
    price_gaps_top: list[dict[str, Any]] = []
    for g in price_gaps_all:
        rk = (g["origin"], g["dest"], g["cabin"], g["low_program"])
        if rk in seen_gap_route:
            continue
        seen_gap_route.add(rk)
        price_gaps_top.append(g)
        if len(price_gaps_top) >= 30:
            break

    # 5b. First Cheaper Than Business
    first_cheaper_all: list[dict[str, Any]] = []
    for (prod, d, o, dst, prog), cdict in fb_map.items():
        if "First" in cdict and "Business" in cdict:
            f_m, f_s, f_st, f_row = cdict["First"]
            b_m, b_s, b_st, b_row = cdict["Business"]
            if f_m < b_m:
                first_cheaper_all.append({
                    "product": prod, "date": d, "origin": o, "dest": dst,
                    "route_ja": f"{city_ja(o)} → {city_ja(dst)}",
                    "program": prog, "first_miles": int(f_m), "biz_miles": int(b_m),
                    "saving": int(b_m - f_m), "first_seats": int(f_s) if f_s else None,
                    "status": f_st, "pts": calc_all_currencies(prog, f_m),
                    "is_japan": (o in JAPAN_AIRPORTS or dst in JAPAN_AIRPORTS),
                })
    first_cheaper_all.sort(key=lambda x: (x["status"] != "positive", not x["is_japan"], -x["saving"]))
    first_cheaper_top: list[dict[str, Any]] = []
    seen_fc: set[tuple[str, str, str]] = set()
    for x in first_cheaper_all:
        k = (x["origin"], x["dest"], x["program"])
        if k in seen_fc:
            continue
        seen_fc.add(k)
        first_cheaper_top.append(x)
        if len(first_cheaper_top) >= 25:
            break

    # 5c. Statistical IQR Outliers (per route/program/cabin — catches dynamic Saver dips vs Flexi baseline!)
    iqr_outliers: list[dict[str, Any]] = []
    seen_iqr: set[tuple[str, str, str, str]] = set()
    for (prod, prog, cab, o, dst), mrows in route_iqr_rows.items():
        if len(mrows) < 8:
            continue
        ms = sorted(x[0] for x in mrows)
        q1 = ms[len(ms) // 4]
        q3 = ms[(3 * len(ms)) // 4]
        iqr = q3 - q1
        thresh = (q1 - 1.5 * iqr) if iqr > 0 else (q1 * 0.75)
        below = [x for x in mrows if x[1] == "positive" and x[0] < thresh and x[0] <= q1 * 0.85]
        if not below:
            continue
        below.sort(key=lambda x: (x[0], -x[2]["seats"]))
        m, _st, sl = below[0]
        k = (o, dst, cab, prog)
        if k in seen_iqr:
            continue
        seen_iqr.add(k)
        rec = format_record(sl)
        rec["n_route_obs"] = len(mrows)
        rec["q1"] = int(q1)
        rec["q3"] = int(q3)
        rec["discount_vs_q1_pct"] = round((1.0 - m / q1) * 100, 1)
        iqr_outliers.append(rec)
    iqr_outliers.sort(key=lambda x: (not x["is_japan"], -x["discount_vs_q1_pct"]))

    # 5d. Low miles + Low taxes
    low_tax_list = [format_record(v[2]) for v in low_tax_candidates.values()]
    low_tax_list.sort(key=lambda x: (not x["is_japan"], x["miles"], x["taxes_jpy"] or 999999))

    # 5e. Rare First Class 2+/3+/4+ seats
    first_4plus_list = [format_record(v) for v in first_4plus_samples.values()]
    first_4plus_list.sort(key=lambda x: (not x["is_japan"], x["miles"]))

    first_2plus_summary = []
    for (o, dst, prog, prod), rows in first_2plus_routes.items():
        rows.sort(key=lambda x: (x["miles"], -x["seats"]))
        rec = format_record(rows[0])
        rec["days_2plus"] = len({x["date"] for x in rows})
        rec["max_seats"] = int(max(x["seats"] for x in rows))
        rec["days_4plus"] = len({x["date"] for x in rows if x["seats"] >= 4})
        first_2plus_summary.append(rec)
    first_2plus_summary.sort(key=lambda x: (not x["is_japan"], x["miles"], -x["days_2plus"]))

    # 5f. Direction Asymmetry
    asym_list: list[dict[str, Any]] = []
    for (prod, prog, cab, o, dst), dset in dir_dates.items():
        if len(dset) < 5:
            continue
        rev = len(dir_dates.get((prod, prog, cab, dst, o), set()))
        ratio = round(len(dset) / max(1, rev), 1)
        if ratio >= 2.0:
            asym_list.append({
                "product": prod, "program": prog, "cabin": cab,
                "origin": o, "dest": dst,
                "route_ja": f"{city_ja(o)} → {city_ja(dst)}",
                "outbound_days": len(dset), "inbound_days": rev, "ratio": ratio,
                "is_japan": (o in JAPAN_AIRPORTS or dst in JAPAN_AIRPORTS),
            })
    asym_list.sort(key=lambda x: (not x["is_japan"], -x["ratio"], -x["outbound_days"]))

    # 5g. Fifth Freedom summary
    fifth_freedom_list: list[dict[str, Any]] = []
    for (o, dst, cab, prog, prod), rows in fifth_freedom_routes.items():
        rows.sort(key=lambda x: (x["miles"], -x["seats"]))
        rec = format_record(rows[0])
        rec["days_avail"] = len({x["date"] for x in rows})
        rec["max_seats"] = int(max(x["seats"] for x in rows))
        fifth_freedom_list.append(rec)
    fifth_freedom_list.sort(key=lambda x: (not x["is_japan"], x["cabin"] == "Economy", x["miles"]))

    # --- Section 8: Statistical Breakdowns ---
    prog_dist: list[dict[str, Any]] = []
    for (prog, cab, st), vals in sorted(prog_cab_status.items()):
        prog_dist.append({
            "program": prog, "cabin": cab, "status": st,
            "count": len(vals),
            "min": int(min(vals)),
            "median": int(round(statistics.median(vals))),
            "max": int(max(vals)),
        })

    weekday_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    weekday_ja = {"Monday": "月", "Tuesday": "火", "Wednesday": "水", "Thursday": "木", "Friday": "金", "Saturday": "土", "Sunday": "日"}
    weekday_stats = []
    for wk in weekday_order:
        p, z = all_weekday.get(wk, [0, 0])
        sq_j = sq_weekday.get((wk, "Business"), [0, 0])
        sq_f = sq_weekday.get((wk, "First"), [0, 0])
        weekday_stats.append({
            "weekday": wk, "label_ja": weekday_ja[wk],
            "positive": p, "zero": z,
            "rate_pct": round(p * 100 / max(1, p + z), 1),
            "sq_biz_rate": round(sq_j[0] * 100 / max(1, sq_j[0] + sq_j[1]), 1),
            "sq_first_rate": round(sq_f[0] * 100 / max(1, sq_f[0] + sq_f[1]), 1),
        })

    month_stats = []
    for mo in sorted(all_month.keys()):
        if not mo or len(mo) != 7:
            continue
        p, z = all_month[mo]
        sq_j = sq_month.get((mo, "Business"), [0, 0])
        sq_f = sq_month.get((mo, "First"), [0, 0])
        month_stats.append({
            "month": mo, "positive": p, "zero": z,
            "rate_pct": round(p * 100 / max(1, p + z), 1),
            "sq_biz_rate": round(sq_j[0] * 100 / max(1, sq_j[0] + sq_j[1]), 1),
            "sq_first_rate": round(sq_f[0] * 100 / max(1, sq_f[0] + sq_f[1]), 1),
        })

    lead_order = ["0-3", "4-14", "15-30", "31-60", "61-120", "121-240", "241+"]
    lead_ja = {"0-3": "0〜3日前(超直前)", "4-14": "4〜14日前(直前)", "15-30": "15〜30日前", "31-60": "1〜2ヶ月前", "61-120": "2〜4ヶ月前", "121-240": "4〜8ヶ月前", "241+": "8ヶ月〜1年先"}
    lead_stats = []
    for ld in lead_order:
        p, z = all_lead.get(ld, [0, 0])
        sq_j = sq_lead.get((ld, "Business"), [0, 0])
        sq_f = sq_lead.get((ld, "First"), [0, 0])
        lead_stats.append({
            "lead": ld, "label_ja": lead_ja.get(ld, ld),
            "positive": p, "zero": z,
            "rate_pct": round(p * 100 / max(1, p + z), 1),
            "sq_biz_rate": round(sq_j[0] * 100 / max(1, sq_j[0] + sq_j[1]), 1),
            "sq_first_rate": round(sq_f[0] * 100 / max(1, sq_f[0] + sq_f[1]), 1),
        })

    tax_comparison = []
    for prog, vals in sorted(prog_taxes_jpy.items(), key=lambda kv: statistics.median(kv[1])):
        tax_comparison.append({
            "program": prog,
            "count": len(vals),
            "min_jpy": int(min(vals)),
            "median_jpy": int(round(statistics.median(vals))),
            "max_jpy": int(max(vals)),
            "note": PROGRAMS.get(prog, {}).get("fuel_surcharge", ""),
        })
    # Explicitly add KrisFlyer (taxes blank in SQ export, official policy 0 fuel surcharge)
    if not any(x["program"] == "KrisFlyer" for x in tax_comparison):
        tax_comparison.insert(0, {
            "program": "KrisFlyer", "count": program_counts.get("KrisFlyer", 0),
            "min_jpy": 0, "median_jpy": 0, "max_jpy": 0,
            "note": "自社便は燃油サーチャージ完全0円（空港諸税のみ別途発生・SQ CSVでは諸税列未収録）",
        })

    # Flight-time efficiency TOP20
    long_eff_top20 = []
    for mph, sl in sorted(long_per_hour.values(), key=lambda x: x[0])[:20]:
        rec = format_record(sl)
        rec["miles_per_hour"] = int(round(mph))
        rec["amex_per_hour"] = int(round(rec["amex_best"] / rec["hours"])) if rec["amex_best"] and rec["hours"] else None
        long_eff_top20.append(rec)

    # --- Section 9: Purpose-Based Rankings (TOP20 / TOP30) ---
    all_unique_best = [format_record(v[2]) for v in best_by_key.values()]

    japan_top30 = sorted(
        [x for x in all_unique_best if x["is_japan"]],
        key=lambda x: (x["miles"], x["status"] != "positive")
    )[:30]

    near_asia_top20 = sorted(
        [x for x in all_unique_best if (x["origin"] in JAPAN_AIRPORTS and x["dest"] in NEAR_ASIA_AIRPORTS) or (x["dest"] in JAPAN_AIRPORTS and x["origin"] in NEAR_ASIA_AIRPORTS)],
        key=lambda x: (x["miles"], x["status"] != "positive")
    )[:20]

    biz_top30 = sorted(
        [x for x in all_unique_best if x["cabin"] == "Business" and x["status"] == "positive" and not (x["origin"] in JAPAN_AIRPORTS and x["dest"] in JAPAN_AIRPORTS)],
        key=lambda x: (not x["is_japan"], x["miles"])
    )[:30]

    first_top30 = sorted(
        [x for x in all_unique_best if x["cabin"] == "First" and x["status"] == "positive" and not (x["origin"] in JAPAN_AIRPORTS and x["dest"] in JAPAN_AIRPORTS)],
        key=lambda x: (not x["is_japan"], x["miles"])
    )[:30]

    group_premium_top20 = sorted(
        [x for x in japan_family4_picks if x["cabin"] in ("First", "Business")]
        + [x for x in first_2plus_summary if x["is_japan"]][:10],
        key=lambda x: (x["cabin"] != "First", x["miles"])
    )[:20]

    bucket_list_top20 = sorted(
        [x for x in all_unique_best if x["cabin"] == "First" and x["status"] == "positive" and not (x["origin"] in JAPAN_AIRPORTS and x["dest"] in JAPAN_AIRPORTS) and (
            x["product"] in ("ANA", "JAL", "Singapore", "Etihad", "Lufthansa", "Qatar")
        )],
        key=lambda x: (x["product"] not in ("ANA", "JAL"), not x["is_japan"], x["miles"])
    )[:20]

    # --- Enrich Destinations (Section 2) with live dataset stats ---
    enriched_destinations = []
    for d in DESTINATIONS_CATALOG:
        item = dict(d)
        rows_cnt = sum(dest_avail_counts[a]["rows"] for a in d["airports"])
        biz_cnt = sum(dest_avail_counts[a]["biz_pos"] for a in d["airports"])
        first_cnt = sum(dest_avail_counts[a]["first_pos"] for a in d["airports"])
        g4_cnt = sum(dest_avail_counts[a]["group4_pos"] for a in d["airports"])
        item["live_stats"] = {
            "total_priced_rows": rows_cnt,
            "business_positive": biz_cnt,
            "first_positive": first_cnt,
            "group4_positive": g4_cnt,
        }
        enriched_destinations.append(item)

    # --- Enrich Flagship Cabins (Section 4) with live dataset counts ---
    enriched_cabins = []
    for cab in FLAGSHIP_CABINS:
        item = dict(cab)
        mr = cab.get("match_rule") or {}
        prod = mr.get("product")
        c_name = mr.get("cabin")
        ac = mr.get("aircraft")
        key = (prod, f"{c_name}:{ac}") if ac else (prod, c_name)
        ci = cabin_index.get(key) or cabin_index.get((prod, c_name))
        if ci and (ci["pos"] > 0 or ci["unknown"] > 0):
            sample_fmt = format_record(ci["sample"]) if ci["sample"] else None
            item["live_match"] = {
                "positive_rows": ci["pos"],
                "unknown_rows": ci["unknown"],
                "seats2_rows": ci["seats2"],
                "seats4_rows": ci["seats4"],
                "min_miles": int(ci["min_miles"]) if ci["min_miles"] else None,
                "sample": sample_fmt,
                "badge": "スナップショット空席確認済" if ci["pos"] > 0 else "空席数未公表（マイル表示）",
            }
        else:
            item["live_match"] = {
                "positive_rows": 0, "unknown_rows": 0, "seats2_rows": 0, "seats4_rows": 0,
                "min_miles": None, "sample": None,
                "badge": "制度チャート参照（空席未確認）",
            }
        enriched_cabins.append(item)

    # --- Enrich 26 Dream Plans (Section 7) with real matched legs ---
    enriched_plans = []
    for tpl in DREAM_PLAN_TEMPLATES:
        plan = dict(tpl)
        matched_legs = []
        total_miles_1p = 0
        total_amex_1p = 0
        total_mb_1p = 0
        total_vpt_1p = 0
        all_amex_ok = True
        all_mb_ok = True
        all_vpt_ok = True
        min_confirmed_seats = 99
        has_positive = False
        has_unknown = False

        for leg in tpl.get("legs", []):
            key = (leg["product"], leg["origin"], leg["dest"], leg["cabin"], leg["program"])
            cands = plan_index.get(key, [])
            req_seats = leg.get("min_seats", 0)
            req_ac = leg.get("aircraft")
            filtered = [
                c for c in cands
                if (c["seats"] >= req_seats or req_seats == 0)
                and (not req_ac or c["aircraft"] == req_ac)
            ] or cands

            if filtered:
                filtered.sort(key=lambda x: (x["status"] != "positive", x["miles"], -x["seats"]))
                rec = format_record(filtered[0])
                rec["leg_label"] = leg["label"]
                matched_legs.append(rec)
                total_miles_1p += rec["miles"]
                if rec["amex_best"]:
                    total_amex_1p += rec["amex_best"]
                else:
                    all_amex_ok = False
                if rec["mb_points"]:
                    total_mb_1p += rec["mb_points"]
                else:
                    all_mb_ok = False
                if rec["vpoint_best"]:
                    total_vpt_1p += rec["vpoint_best"]
                else:
                    all_vpt_ok = False
                if rec["status"] == "positive":
                    has_positive = True
                    if rec["seats"]:
                        min_confirmed_seats = min(min_confirmed_seats, rec["seats"])
                else:
                    has_unknown = True

        plan["matched_legs"] = matched_legs
        if matched_legs:
            plan["summary_miles_1p"] = total_miles_1p
            plan["summary_amex_1p"] = total_amex_1p if all_amex_ok else None
            plan["summary_mb_1p"] = total_mb_1p if all_mb_ok else None
            plan["summary_vpt_1p"] = total_vpt_1p if all_vpt_ok else None
            plan["min_confirmed_seats"] = min_confirmed_seats if min_confirmed_seats < 99 else None
            plan["availability_badge"] = (
                "スナップショット空席確認済" if has_positive and not has_unknown
                else ("一部空席確認済＋空席数未公表" if has_positive else "空席数未公表（マイル表示）")
            )
        else:
            cs = tpl.get("chart_summary") or {}
            plan["summary_miles_1p"] = cs.get("miles_1p", 0)
            plan["summary_amex_1p"] = None
            plan["summary_mb_1p"] = None
            plan["summary_vpt_1p"] = cs.get("miles_1p") if "Solaseed" in cs.get("program", "") else None
            plan["min_confirmed_seats"] = None
            plan["availability_badge"] = cs.get("status_tag", "制度チャート参照（空席未確認）")

        enriched_plans.append(plan)

    # --- Live Explorer Pool (Curated ~1,600 highest-signal unique records for instant client-side filtering) ---
    explorer_pool: list[dict[str, Any]] = []
    # 1. All unique best rows (already deduplicated by origin,dest,cabin,prog,prod,status)
    sorted_best = sorted(
        all_unique_best,
        key=lambda x: (
            not x["is_japan"],
            x["status"] != "positive",
            x["cabin"] not in ("First", "Business"),
            -(x["seats"] or 0),
            x["miles"],
        ),
    )
    explorer_pool.extend(sorted_best[:1600])

    family_calendar = extract_family_calendar_deals(positive_jp_4_rows, min_seats=4)
    rare_first_duo = extract_rare_first_duo(positive_first_2_rows, min_seats=2, limit=24)
    honolulu_watch = build_honolulu_watch(positive_hnl_prem_rows)
    solaseed_watch = build_solaseed_watch_payload(fetch_live_news=check_solaseed_news)
    trip_enrich_meta: dict[str, Any] = {"calls_made": 0, "enriched_items": 0}
    if enrich_trips:
        api_key = os.environ.get("SEATS_AERO_API_KEY", "").strip()
        if api_key:
            hnl_calls = enrich_honolulu_with_trips(honolulu_watch, api_key, max_calls=min(12, max_trip_calls))
            rem_calls = max(0, max_trip_calls - hnl_calls)
            trip_enrich_meta = enrich_with_seats_aero_trips(
                family_calendar, rare_first_duo, api_key, max_calls=rem_calls
            )
            trip_enrich_meta["calls_made"] = trip_enrich_meta.get("calls_made", 0) + hnl_calls
            trip_enrich_meta["honolulu_calls"] = hnl_calls

    # Build final report JSON
    report = {
        "meta": {
            "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "data_mode": "seats_aero_live" if sync_meta else "baseline_snapshot",
            "snapshot_label": (
                f"Seats.aero Live API ({sync_meta['synced_at_utc'][:10]})"
                if sync_meta else "2026-12-10 ベースラインCSVスナップショット（12ファイル全件解析）"
            ),
            "sync_meta": sync_meta,
            "trip_enrich_meta": trip_enrich_meta,
            "date_range": {"min": date_min, "max": date_max},
            "total_award_rows": total_rows,
            "unique_route_date_combos": len(route_date_map),
            "total_upgrade_rows": upgrade_summary["total_rows"],
            "status_counts": dict(status_counts),
            "cabin_counts": dict(cabin_counts),
            "program_counts": dict(program_counts),
            "product_counts": dict(product_counts),
            "japan_family4_route_count": len(jp_group_4),
            "japan_duo2_route_count": len(jp_group_2),
            "first_2plus_count": first_2plus_count,
            "first_3plus_count": first_3plus_count,
            "first_4plus_count": first_4plus_count,
            "price_gaps_2x_count": len(price_gaps_all),
            "first_cheaper_count": len(first_cheaper_all),
            "source_files": source_files,
        },
        "photos": PHOTOS,
        "spotlights": {
            "japan_family4": japan_family4_picks,
            "japan_duo2": japan_duo2_picks,
            "family_calendar": family_calendar,
            "rare_first_duo": rare_first_duo,
            "honolulu_watch": honolulu_watch,
            "solaseed_watch": solaseed_watch,
            "vpoint_2026_alerts": [
                {"title": "JQみずほルート（70%）新規申込終了", "date": "2026年1月21日", "impact": "必須カード「みずほマイレージクラブカード/ANA」が新規受付終了。既存保有者は継続可だが、新規は「三井住友ANAカード直接交換（60%）」または九州・函館「nimocaルート（70%）」が新定番。"},
                {"title": "Vポイント → BA Avios / Flying Blue 直接移行終了", "date": "2026年3月31日", "impact": "海外マイルへの直接移行が終了。JAL系を狙う場合は「Vポイント→WAON POINT(1:1)→JALマイル(50%)」または「JRキューポ経由(50%)」を活用。"},
                {"title": "ソラシドエア交換レート 200% → 100%改定", "date": "2025〜2026年", "impact": "1Vpt=1マイルへ変更されたが、羽田⇄九州5,000mi・羽田⇄沖縄9,000miと必要マイル自体が極小のため、4人家族の国内旅行（羽田⇄九州往復4万Vpt）では依然として国内最高効率！"},
                {"title": "アメックス ⇄ エミレーツ Skywards 一時休止", "date": "2026年現在", "impact": "日本発行アメックスからの直接移行が一時休止中。エミレーツ狙いはMarriott Bonvoy（6万pt→2.5万mi）またはカンタス経由が代替ルート。"},
            ],
        },
        "section1_programs": {
            "ranking": PROGRAM_CONVENIENCE_RANKING,
            "transfer_matrix": build_program_transfer_matrix(),
            "avios_hub_guide": {
                "programs": ["British Airways Club", "Qatar Airways Privilege Club", "Finnair Plus", "Iberia Plus", "Aer Lingus AerClub"],
                "summary": "5社間で1:1・手数料無料・ほぼ即時に相互移行可能。アメックス(1.25:1)やMarriott(2.4:1)でBAまたはQatarへ移行すれば、BAのJAL国内線値上げ(10,500 Avios)を回避してFinnair/Qatar(6,000〜9,000 Avios帯)で発券でき、さらに長距離はQatar Qsuite（モルディブ/セーシェル35,000 Avios）へ自在に振り分けられる『最強の共通マイル通貨』です。",
            },
        },
        "section2_destinations": enriched_destinations,
        "section3_short_haul": DOMESTIC_SWEET_SPOTS,
        "section4_cabins": enriched_cabins,
        "section5_sweet_spots": {
            "price_gaps_2x": price_gaps_top,
            "first_cheaper_than_biz": first_cheaper_top,
            "iqr_outliers": iqr_outliers[:25],
            "low_miles_low_tax": low_tax_list[:25],
            "first_4plus": first_4plus_list[:20],
            "first_2plus_routes": first_2plus_summary[:25],
            "direction_asymmetry": asym_list[:25],
            "fifth_freedom": fifth_freedom_list[:25],
        },
        "section6_budgets": POINT_BUDGET_TIERS,
        "section7_dream_plans": enriched_plans,
        "section8_statistics": {
            "program_distribution": prog_dist,
            "weekday_stats": weekday_stats,
            "month_stats": month_stats,
            "lead_stats": lead_stats,
            "tax_comparison": tax_comparison,
            "long_haul_efficiency": long_eff_top20,
            "upgrade_summary": upgrade_summary,
            "methodology_notes": [
                "総データ件数は『観測行数』であり、独立した空席数ではありません。シンガポール航空は便単位、他ソースは路線・日付・プログラム単位です。",
                f"通常の特典航空券（{total_rows:,}行）とアップグレード専用在庫（{upgrade_summary['total_rows']:,}行：MTM / Alaska / eUpgrade / PNPZ）は厳密に分離して集計しています。",
                "空席数不明（status=unknown：キャセイAsia Miles等）と空席ゼロ（status=zero）を明確に区別し、複数プログラムに重複掲載される同一便在庫を加算していません。",
                "一時点のスナップショット観測結果であり、将来の空席出現確率や放出周期を保証・断定するものではありません。",
            ],
        },
        "section9_rankings": {
            "japan_top30": japan_top30,
            "near_asia_top20": near_asia_top20,
            "business_top30": biz_top30,
            "first_top30": first_top30,
            "long_eff_top20": long_eff_top20,
            "group_premium_top20": group_premium_top20,
            "bucket_list_top20": bucket_list_top20,
            "rare_aircraft_now": [
                {"rank": 1, "name": "ルフトハンザ B747-8 機首ファーストクラス (1A/1K)", "reason": "ジャンボ機旅客型の最終進化系。退役が進む前に羽田⇄フランクフルトで絶対乗るべき歴史的シート。"},
                {"rank": 2, "name": "シンガポール航空 A380 Suites（ダブルベッド個室）", "reason": "超大型機A380は生産終了済。2階前方6室のみのダブルスイートは航空史上の最高傑作。"},
                {"rank": 3, "name": "エティハド航空 A380 First Apartment（＆The Residence）", "reason": "一度は全機退役危機を迎えた奇跡の復活機。片側1通路の3.6㎡個室＋機内シャワーは二度と作られない贅沢。"},
                {"rank": 4, "name": "ANA A380 FLYING HONU（ハワイ専用3機）", "reason": "世界唯一のホノルル専用A380。2階ラウンジ直結ボーディング＆ファースト8席は唯一無二。"},
                {"rank": 5, "name": "エミレーツ B777-300ER Game Changer（全9機限定）", "reason": "全9機のみの完全密閉スイート＆バーチャルウィンドウ。羽田線投入タイミングは争奪戦。"},
                {"rank": 6, "name": "キャセイパシフィック現行 B77W ファースト（6席）", "reason": "次世代Halo Suite導入前の名作ワイドシート。香港『The Pier』カバナ風呂と合わせて味わいたい。"},
                {"rank": 7, "name": "JAL A350-1000 新ファースト＆ビジネス", "reason": "ヘッドレスト内蔵スピーカー搭載の最新鋭旗艦。順次路線拡大中の今こそマイル発券の旬。"},
                {"rank": 8, "name": "カタール航空 Qsuite ＆ 次世代 Qsuite Next Gen", "reason": "4人家族で向かい合えるQuad Suiteは唯一無二。A350-1000＆B77Wで世界展開。"},
            ],
        },
        "explorer_rows": explorer_pool,
    }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze award CSV data into report_data.json")
    parser.add_argument("--award-csv", required=True, help="Path to award rows CSV")
    parser.add_argument("--upgrade-csv", default="", help="Optional path to upgrade rows CSV")
    parser.add_argument("--files-csv", default="", help="Optional path to 00_files.csv")
    parser.add_argument("--sync-meta", default="", help="Optional path to sync_meta.json from seats.aero")
    parser.add_argument("--enrich-trips", action="store_true", help="Call /partnerapi/trips on top family & Rare First hits")
    parser.add_argument("--max-trip-calls", type=int, default=35, help="Max /trips API calls per run")
    parser.add_argument("--check-solaseed-news", action="store_true", help="Check Solaseed Air public info/campaign pages")
    parser.add_argument("--out", default="data/report_data.json", help="Output JSON path")
    args = parser.parse_args()

    award_path = Path(args.award_csv)
    if not award_path.exists():
        print(f"ERROR: award CSV not found: {award_path}", file=sys.stderr)
        return 1

    upgrade_path = Path(args.upgrade_csv) if args.upgrade_csv else None
    files_path = Path(args.files_csv) if args.files_csv else None
    sync_meta = None
    if args.sync_meta and Path(args.sync_meta).exists():
        sync_meta = json.loads(Path(args.sync_meta).read_text(encoding="utf-8"))

    report = analyze(
        award_path,
        upgrade_path,
        files_path,
        sync_meta,
        enrich_trips=args.enrich_trips,
        max_trip_calls=args.max_trip_calls,
        check_solaseed_news=args.check_solaseed_news,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size_kb = out_path.stat().st_size / 1024
    print(f"Wrote {out_path} ({size_kb:,.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
