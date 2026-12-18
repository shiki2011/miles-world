#!/usr/bin/env python3
"""
2026 Japan Mileage & Point Optimization Engine.
Calculates exact required points across:
  - Amex Membership Rewards Plus (Japan)
  - Marriott Bonvoy (with exact 60k -> +5k / UA +10k threshold optimization)
  - V-Point (SMBC V-Point 2026 rules: SMBC ANA 60%, legacy Mizuho/nimoca 70%,
    Solaseed Air 100%, WAON/JR-Kyupo -> JAL 50%; BA/Flying Blue ended Mar 2026)
  - Avios 1:1 Hub (BA <-> Qatar <-> Finnair <-> Iberia <-> Aer Lingus)
"""

from __future__ import annotations
import math
from typing import Any

# FX rates (reference estimates for JPY tax / cash value comparison, labeled clearly in UI)
FX_TO_JPY: dict[str, float] = {
    "JPY": 1.0,
    "USD": 152.0,
    "EUR": 165.0,
    "GBP": 195.0,
    "AUD": 99.0,
    "CAD": 110.0,
    "SGD": 114.0,
    "HKD": 19.5,
    "THB": 4.4,
    "TWD": 4.7,
    "KRW": 0.11,
    "AED": 41.4,
    "QAR": 41.7,
    "NZD": 90.0,
    "CHF": 173.0,
}

# Program transfer specification (verified against official 2026 Japan rules)
# Key matches CSV/API program names (plus normalized aliases)
PROGRAMS: dict[str, dict[str, Any]] = {
    "KrisFlyer": {
        "display_ja": "シンガポール航空 KrisFlyer",
        "alliance": "Star Alliance",
        "amex_direct_ratio": 1.25,       # 1,250 MR -> 1,000 miles
        "amex_cap_annual": None,
        "amex_transfer_days": "約2〜5営業日",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,        # 60,000 MB -> 25,000 miles (2.4:1)
        "mb_transfer_days": "約2〜5日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "加算から36ヶ月（延長不可・有料延長例外あり）",
        "fuel_surcharge": "自社便は燃油サーチャージ0円（諸税のみ）",
        "booking_url": "https://www.singaporeair.com/ja_JP/jp/ppsclub-krisflyer/use-miles/redeem-miles/",
    },
    "Asia Miles": {
        "display_ja": "キャセイパシフィック Asia Miles",
        "alliance": "oneworld",
        "amex_direct_ratio": 1.25,
        "amex_cap_annual": None,
        "amex_transfer_days": "約1〜3営業日",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜5日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "18ヶ月ごとに増減で実質無期限",
        "fuel_surcharge": "自社便・提携便とも発生（香港発着は比較的控えめ）",
        "booking_url": "https://www.cathaypacific.com/cx/ja_JP/book-a-trip/redeem-flights/redeem-flight-awards.html",
    },
    "Qatar": {
        "display_ja": "カタール航空 Privilege Club (Avios)",
        "alliance": "oneworld",
        "amex_direct_ratio": 1.25,
        "amex_cap_annual": None,
        "amex_transfer_days": "約1〜5営業日（BA経由なら即時合算）",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜4日",
        "vpoint_routes": [],
        "avios_hub": True,
        "expiry": "36ヶ月ごとに増減で実質無期限",
        "fuel_surcharge": "自社Qsuite便の諸税が比較的低廉（一部区間は管理手数料あり）",
        "booking_url": "https://www.qatarairways.com/ja-jp/Privilege-Club/redeem-avios.html",
    },
    "British": {
        "display_ja": "ブリティッシュ・エアウェイズ Club (Avios)",
        "alliance": "oneworld",
        "amex_direct_ratio": 1.25,
        "amex_cap_annual": None,
        "amex_transfer_days": "約1〜3営業日",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜4日",
        "vpoint_routes": [],  # V-Point -> BA ended 2026-03-31
        "vpoint_note": "Vポイント→BA直接移行は2026年3月31日で終了",
        "avios_hub": True,
        "expiry": "36ヶ月ごとに増減で実質無期限",
        "fuel_surcharge": "JAL国内線は諸税ほぼ0円。長距離BA便は高め、提携短距離は低め",
        "booking_url": "https://www.britishairways.com/travel/home/public/ja_jp/",
    },
    "Finnair": {
        "display_ja": "フィンエアー Finnair Plus (Avios)",
        "alliance": "oneworld",
        "amex_direct_ratio": None,       # Indirect 1.25:1 via BA/QR Avios 1:1 hub!
        "amex_avios_hub_ratio": 1.25,
        "amex_cap_annual": None,
        "amex_transfer_days": "BA/QR経由でAvios 1:1即時移行可",
        "mb_direct": False,
        "mb_avios_hub": True,            # MB -> BA/QR -> Finnair 1:1
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "BA/QR経由 約2〜5日",
        "vpoint_routes": [],
        "avios_hub": True,
        "expiry": "18ヶ月ごとに増減で実質無期限",
        "fuel_surcharge": "欧州便の燃油サーチャージが非常に低い／JAL国内線スイートスポット",
        "booking_url": "https://www.finnair.com/jp-ja/finnair-plus",
    },
    "Mileage Bank": {
        "display_ja": "JALマイレージバンク (JMB)",
        "alliance": "oneworld",
        "amex_direct_ratio": 2.5,        # 2,500 MR -> 1,000 JAL miles (MR Plus)
        "amex_cap_annual": None,
        "amex_transfer_days": "約5〜15営業日",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜7日",
        "vpoint_routes": [
            {"name": "WAON POINT経由（iAEON＋イオンカード）", "rate": 0.50, "days": "約1〜2ヶ月"},
            {"name": "JRキューポ経由（JQ CARD等）", "rate": 0.50, "days": "約1〜2ヶ月"},
        ],
        "avios_hub": False,
        "expiry": "搭乗/加算から36ヶ月（最長3年）",
        "fuel_surcharge": "自社便は燃油サーチャージあり（ただし必要マイル自体が割安な路線多数）",
        "booking_url": "https://www.jal.co.jp/jp/ja/jalmile/use/jal/",
    },
    "ANA": {
        "display_ja": "ANAマイレージクラブ (AMC)",
        "alliance": "Star Alliance",
        "amex_direct_ratio": 1.0,        # 1,000 MR -> 1,000 ANA miles (cap 40k/yr, ANA course fee)
        "amex_cap_annual": 40000,
        "amex_transfer_days": "約3〜5営業日",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約3〜7日",
        "vpoint_routes": [
            {"name": "三井住友ANAカード直接交換（2026定番）", "rate": 0.60, "days": "約3〜7日"},
            {"name": "既存JQみずほ / nimocaルート（対象者限定）", "rate": 0.70, "days": "約2〜4週間"},
            {"name": "Vポイント一般直接交換", "rate": 0.50, "days": "約3〜7日"},
        ],
        "avios_hub": False,
        "expiry": "加算から36ヶ月",
        "fuel_surcharge": "自社便・多くの提携便で燃油あり（UA/AC/SQ/NZなど一部提携で低廉）",
        "booking_url": "https://www.ana.co.jp/ja/jp/amc/reference/tukau/award/",
    },
    "Atmos": {
        "display_ja": "Atmos Rewards（旧アラスカ航空＋ハワイアン統合）",
        "alliance": "oneworld",
        "amex_direct_ratio": None,
        "amex_cap_annual": None,
        "amex_transfer_days": "直接不可（Marriott経由で間接移行可）",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜5日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "24ヶ月活動で維持（実質無期限に近い運用）",
        "fuel_surcharge": "JAL・STARLUX・キャセイ便で燃油サーチャージほぼ0円（諸税$50〜$90台）",
        "booking_url": "https://www.alaskaair.com/content/mileage-plan",
    },
    "AAdvantage": {
        "display_ja": "アメリカン航空 AAdvantage",
        "alliance": "oneworld",
        "amex_direct_ratio": None,
        "amex_cap_annual": None,
        "amex_transfer_days": "直接不可（Marriott経由で間接移行可）",
        "mb_direct": True,
        "mb_bonus_per_60k": 0,           # Excluded from Marriott 5k bonus! Flat 3:1
        "mb_transfer_days": "約2〜5日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "24ヶ月ごとに増減で実質無期限",
        "fuel_surcharge": "JAL便・カタール便で燃油サーチャージ0円（諸税$35〜$80台）",
        "booking_url": "https://www.aa.com/i18n/aadvantage-program/miles/redeem/redeem-miles.jsp",
    },
    "Etihad": {
        "display_ja": "エティハド航空 Etihad Guest",
        "alliance": "独自提携（ANA/JAL等と個別提携）",
        "amex_direct_ratio": 1.25,
        "amex_cap_annual": None,
        "amex_transfer_days": "約2〜5営業日",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜5日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "18ヶ月ごとに搭乗等アクティビティ必要（要注意）",
        "fuel_surcharge": "自社便で中程度の諸税・キャリア手数料（約$365〜$392）",
        "booking_url": "https://www.etihadguest.com/en/spend-miles/flying.html",
    },
    "Qantas": {
        "display_ja": "カンタス航空 Frequent Flyer",
        "alliance": "oneworld",
        "amex_direct_ratio": 1.25,
        "amex_cap_annual": None,
        "amex_transfer_days": "約1〜3営業日",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜5日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "18ヶ月ごとに増減で実質無期限",
        "fuel_surcharge": "JAL・エミレーツ便ともに燃油サーチャージが発生（やや高め）",
        "booking_url": "https://www.qantas.com/jp/en/frequent-flyer/use-points/classic-flight-rewards.html",
    },
    "Aeroplan": {
        "display_ja": "エア・カナダ Aeroplan",
        "alliance": "Star Alliance",
        "amex_direct_ratio": None,       # Not direct from Japan Amex MR
        "amex_cap_annual": None,
        "amex_transfer_days": "日本アメックス直接不可（Marriott経由可）",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約1〜3日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "18ヶ月ごとに増減で実質無期限",
        "fuel_surcharge": "燃油サーチャージ0円（提携予約手数料CAD39のみ）！ANAファースト発券の神ルート",
        "booking_url": "https://www.aircanada.com/jp/ja/aco/home/aeroplan.html",
    },
    "Velocity": {
        "display_ja": "ヴァージン・オーストラリア Velocity",
        "alliance": "独自提携（ANA/SQ/QR/UA等と提携）",
        "amex_direct_ratio": None,
        "amex_cap_annual": None,
        "amex_transfer_days": "日本アメックス直接不可（Marriott経由可）",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜5日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "24ヶ月ごとに増減で維持（豪州/NZ住所要件に注意）",
        "fuel_surcharge": "ANA・カタール便にキャリア手数料あり（AUD300〜630）",
        "booking_url": "https://www.velocityfrequentflyer.com/",
    },
    "LifeMiles": {
        "display_ja": "アビアンカ航空 LifeMiles",
        "alliance": "Star Alliance",
        "amex_direct_ratio": None,
        "amex_cap_annual": None,
        "amex_transfer_days": "日本アメックス直接不可（Marriott経由可・ボーナス除外）",
        "mb_direct": True,
        "mb_bonus_per_60k": 0,           # Excluded from Marriott 5k bonus
        "mb_transfer_days": "約1〜3日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "12ヶ月ごとに増減で延長（セール購入が豊富）",
        "fuel_surcharge": "燃油サーチャージ0円（諸税$80前後＋発券手数料$25）",
        "booking_url": "https://www.lifemiles.com/",
    },
    "Miles & More": {
        "display_ja": "ルフトハンザ Miles & More",
        "alliance": "Star Alliance",
        "amex_direct_ratio": None,
        "amex_cap_annual": None,
        "amex_transfer_days": "アメックス・Marriott・Vポイントいずれも交換不可",
        "mb_direct": False,
        "mb_bonus_per_60k": 0,
        "mb_transfer_days": "交換不可",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "36ヶ月（上級会員または提携カードで無期限）",
        "fuel_surcharge": "燃油サーチャージが非常に高額（片道$420〜$1,240）",
        "booking_url": "https://www.miles-and-more.com/",
    },
    "MileagePlus": {
        "display_ja": "ユナイテッド航空 MileagePlus",
        "alliance": "Star Alliance",
        "amex_direct_ratio": None,
        "amex_cap_annual": None,
        "amex_transfer_days": "日本アメックス直接不可（Marriott経由は2:1相当の高レート！）",
        "mb_direct": True,
        "mb_bonus_per_60k": 10000,       # 60,000 MB -> 30,000 UA miles (2.0:1!!)
        "mb_transfer_days": "約1〜3日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "完全無期限",
        "fuel_surcharge": "燃油サーチャージ0円！ANA国内線片道6,000mi〜の神ルート",
        "booking_url": "https://www.united.com/ja/jp/fly/mileageplus.html",
    },
    "Solaseed": {
        "display_ja": "ソラシドエア ソラシド スマイルクラブ",
        "alliance": "独自（ANAコードシェア）",
        "amex_direct_ratio": None,
        "amex_cap_annual": None,
        "amex_transfer_days": "直接不可",
        "mb_direct": False,
        "mb_bonus_per_60k": 0,
        "mb_transfer_days": "交換不可",
        "vpoint_routes": [
            {"name": "ソラシドエアカード保有者 Vポイント直接交換（100%）", "rate": 1.00, "days": "約2〜5日"},
        ],
        "avios_hub": False,
        "expiry": "加算月の36ヶ月後末",
        "fuel_surcharge": "国内線のため0円（空港施設使用料のみ）",
        "booking_url": "https://www.solaseedair.jp/members/miles_use/",
    },
    "Virgin Atlantic": {
        "display_ja": "ヴァージン アトランティック Flying Club",
        "alliance": "SkyTeam（ANAと個別提携）",
        "amex_direct_ratio": 1.25,
        "amex_cap_annual": None,
        "amex_transfer_days": "約2〜5営業日",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜5日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "完全無期限",
        "fuel_surcharge": "ANA提携発券で欧米ファースト/ビジネスに極めて少ないマイル（燃油は発生）",
        "booking_url": "https://flywith.virginatlantic.com/jp/en/flying-club.html",
    },
    "Flying Blue": {
        "display_ja": "エールフランス/KLM Flying Blue",
        "alliance": "SkyTeam（JALと個別提携）",
        "amex_direct_ratio": 1.25,
        "amex_cap_annual": None,
        "amex_transfer_days": "約1〜3営業日",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜4日",
        "vpoint_routes": [],  # V-Point -> Flying Blue ended 2026-03-31
        "vpoint_note": "Vポイント→Flying Blue直接移行は2026年3月31日で終了",
        "avios_hub": False,
        "expiry": "24ヶ月ごとに搭乗または提携カードで延長",
        "fuel_surcharge": "自社欧州便で中〜高程度（毎月Promo Rewardsで25%OFFあり）",
        "booking_url": "https://www.flyingblue.jp/",
    },
    "Emirates": {
        "display_ja": "エミレーツ航空 Skywards",
        "alliance": "独自（JAL等と個別提携）",
        "amex_direct_ratio": None,       # Temporarily suspended on Japan Amex MR in 2026!
        "amex_note": "日本アメックスからの移行はシステム改修等により一時休止中（Marriott経由で可）",
        "amex_cap_annual": None,
        "amex_transfer_days": "一時休止中（通常1.25:1）",
        "mb_direct": True,
        "mb_bonus_per_60k": 5000,
        "mb_transfer_days": "約2〜5日",
        "vpoint_routes": [],
        "avios_hub": False,
        "expiry": "36ヶ月（誕生月末）",
        "fuel_surcharge": "非常に高額（日本↔欧州・ドバイで燃油が重い。シドニー↔クライストチャーチやバンコク↔香港の第五の自由は低廉）",
        "booking_url": "https://www.emirates.com/jp/japanese/skywards/",
    },
}

# Program name normalization for Seats.aero API sources -> canonical names
SOURCE_TO_PROGRAM: dict[str, str] = {
    "singapore": "KrisFlyer",
    "krisflyer": "KrisFlyer",
    "cathay": "Asia Miles",
    "asiamiles": "Asia Miles",
    "qatar": "Qatar",
    "british": "British",
    "ba": "British",
    "finnair": "Finnair",
    "jal": "Mileage Bank",
    "mileagebank": "Mileage Bank",
    "ana": "ANA",
    "alaska": "Atmos",
    "atmos": "Atmos",
    "american": "AAdvantage",
    "aadvantage": "AAdvantage",
    "etihad": "Etihad",
    "qantas": "Qantas",
    "aeroplan": "Aeroplan",
    "velocity": "Velocity",
    "lifemiles": "LifeMiles",
    "lufthansa": "Miles & More",
    "milesandmore": "Miles & More",
    "united": "MileagePlus",
    "virginatlantic": "Virgin Atlantic",
    "flyingblue": "Flying Blue",
    "emirates": "Emirates",
}


def normalize_program(name: str) -> str:
    if not name:
        return "Unknown"
    if name in PROGRAMS:
        return name
    key = name.strip().lower().replace(" ", "").replace("_", "").replace("-", "")
    return SOURCE_TO_PROGRAM.get(key, name.strip())


def calc_marriott_points(miles: float, bonus_per_60k: int = 5000) -> int:
    """
    Exact Marriott Bonvoy points needed to yield >= `miles` airline miles.
    Base rate: 3 Marriott pts = 1 mile (minimum transfer 3,000 pts).
    For every 60,000 MB transferred in one block, yield is 20,000 + bonus_per_60k.
    Checks whether jumping up to the next 60,000 block is cheaper than paying 3:1 on the remainder.
    """
    if miles <= 0:
        return 0
    target = math.ceil(miles)
    if bonus_per_60k <= 0:
        return max(3000, target * 3)

    yield_per_block = 20000 + bonus_per_60k  # 25,000 standard; 30,000 United
    full_blocks = target // yield_per_block
    rem = target % yield_per_block

    # Option A: full_blocks * 60,000 + remainder * 3
    if rem == 0:
        opt_a = full_blocks * 60000
    else:
        rem_pts = max(3000, rem * 3) if full_blocks == 0 else rem * 3
        opt_a = full_blocks * 60000 + rem_pts

    # Option B: (full_blocks + 1) * 60,000
    opt_b = (full_blocks + 1) * 60000
    return int(min(opt_a, opt_b))


def calc_all_currencies(program: str, miles: float) -> dict[str, Any]:
    """
    Compute required points for 1 passenger across Amex MR Plus, Marriott Bonvoy,
    V-Point, and indirect routes, plus clean Japanese badges.
    """
    prog_name = normalize_program(program)
    spec = PROGRAMS.get(prog_name)
    if not spec or miles <= 0:
        return {
            "program": prog_name,
            "miles": int(round(miles)) if miles else 0,
            "amex_direct": None,
            "amex_avios_hub": None,
            "amex_via_marriott": None,
            "amex_best": None,
            "amex_path": "交換不可",
            "mb_points": None,
            "mb_path": "交換不可",
            "vpoint_best": None,
            "vpoint_alt": None,
            "vpoint_path": "交換不可",
            "transfer_tier": "直接交換不可",
            "tier_code": "none",
        }

    m = math.ceil(miles)

    # 1. Amex Membership Rewards Plus (Japan)
    amex_direct = None
    amex_avios_hub = None
    amex_via_marriott = None
    if spec.get("amex_direct_ratio"):
        amex_direct = int(math.ceil(m * spec["amex_direct_ratio"]))
    elif spec.get("amex_avios_hub_ratio"):
        amex_avios_hub = int(math.ceil(m * spec["amex_avios_hub_ratio"]))

    # 2. Marriott Bonvoy
    mb_points = None
    mb_path = "交換不可"
    if spec.get("mb_direct"):
        bonus = spec.get("mb_bonus_per_60k", 5000)
        mb_points = calc_marriott_points(m, bonus)
        if bonus == 10000:
            mb_path = "Marriott直接（6万pt→3万mi・実質2:1）"
        elif bonus == 5000:
            mb_path = "Marriott直接（6万pt→2.5万mi・実質2.4:1）"
        else:
            mb_path = "Marriott直接（3:1・ボーナス対象外）"
    elif spec.get("mb_avios_hub"):
        mb_points = calc_marriott_points(m, 5000)
        mb_path = "Marriott→BA/QR→Avios 1:1移行"

    # Indirect Amex -> Marriott (1,000 MR = 990 MB) -> Program
    if mb_points is not None:
        amex_via_marriott = int(math.ceil(mb_points / 0.99))

    # Best Amex route
    if amex_direct is not None:
        amex_best = amex_direct
        rate_str = "1:1（年4万mi上限）" if spec["amex_direct_ratio"] == 1.0 else (
            "2.5:1" if spec["amex_direct_ratio"] == 2.5 else "1.25:1"
        )
        amex_path = f"アメックス直接（{rate_str}）"
    elif amex_avios_hub is not None:
        amex_best = amex_avios_hub
        amex_path = "アメックス→BA/QR→Avios 1:1（実質1.25:1）"
    elif amex_via_marriott is not None:
        amex_best = amex_via_marriott
        amex_path = "間接：アメックス→Marriott→移行"
    else:
        amex_best = None
        amex_path = "交換不可"

    # 3. V-Point (2026 rules)
    v_routes = spec.get("vpoint_routes", [])
    vpoint_best = None
    vpoint_alt = None
    vpoint_path = spec.get("vpoint_note", "交換不可")
    if v_routes:
        # Primary realistic 2026 route (first entry)
        primary = v_routes[0]
        vpoint_best = int(math.ceil(m / primary["rate"]))
        vpoint_path = f"{primary['name']}（{int(primary['rate']*100)}%）"
        if len(v_routes) > 1:
            alt = v_routes[1]
            vpoint_alt = {
                "points": int(math.ceil(m / alt["rate"])),
                "name": alt["name"],
                "rate_pct": int(alt["rate"] * 100),
            }

    # Transfer tier classification (matches prompt Section 10)
    has_amex_direct = amex_direct is not None
    has_mb_direct = bool(spec.get("mb_direct"))
    has_vpoint = vpoint_best is not None
    has_indirect = (amex_avios_hub is not None) or bool(spec.get("mb_avios_hub"))

    if has_amex_direct and has_mb_direct:
        tier = "アメックス・Marriott両方から直接交換可能"
        tier_code = "both"
    elif has_amex_direct:
        tier = "アメックスから直接交換可能"
        tier_code = "amex"
    elif has_mb_direct:
        tier = "Marriott Bonvoyから直接交換可能"
        tier_code = "marriott"
    elif has_indirect:
        tier = "Avios 1:1相互移行を経由して交換可能"
        tier_code = "indirect"
    elif has_vpoint:
        tier = "Vポイントから交換可能"
        tier_code = "vpoint"
    else:
        tier = "主要3ポイントいずれからも直接交換不可"
        tier_code = "none"

    if has_vpoint and tier_code != "vpoint":
        tier += "＋Vポイント対応"

    return {
        "program": prog_name,
        "miles": m,
        "amex_direct": amex_direct,
        "amex_avios_hub": amex_avios_hub,
        "amex_via_marriott": amex_via_marriott,
        "amex_best": amex_best,
        "amex_path": amex_path,
        "mb_points": mb_points,
        "mb_path": mb_path,
        "vpoint_best": vpoint_best,
        "vpoint_alt": vpoint_alt,
        "vpoint_path": vpoint_path,
        "transfer_tier": tier,
        "tier_code": tier_code,
    }


def tax_to_jpy(taxes: float | None, currency: str | None) -> int | None:
    if taxes is None or taxes == "" or not currency:
        return None
    try:
        val = float(taxes)
    except (TypeError, ValueError):
        return None
    rate = FX_TO_JPY.get(currency.strip().upper())
    if rate is None:
        return None
    return int(round(val * rate))


# Typical cash one-way reference fares (JPY) by region distance & cabin for transparent cpp estimation
# Clearly labeled as "参考現金価格目安（1pt価値試算用）"
CASH_FARE_REF_JPY: dict[tuple[str, str], int] = {
    ("domestic", "Economy"): 26000,
    ("near_asia", "Economy"): 42000,
    ("near_asia", "Premium Economy"): 85000,
    ("near_asia", "Business"): 180000,
    ("near_asia", "First"): 380000,
    ("se_asia", "Economy"): 65000,
    ("se_asia", "Premium Economy"): 125000,
    ("se_asia", "Business"): 260000,
    ("se_asia", "First"): 550000,
    ("hawaii", "Economy"): 85000,
    ("hawaii", "Business"): 320000,
    ("hawaii", "First"): 750000,
    ("oceania", "Economy"): 95000,
    ("oceania", "Business"): 360000,
    ("oceania", "First"): 850000,
    ("middle_east", "Economy"): 110000,
    ("middle_east", "Business"): 420000,
    ("middle_east", "First"): 1050000,
    ("north_america", "Economy"): 125000,
    ("north_america", "Business"): 480000,
    ("north_america", "First"): 1250000,
    ("europe", "Economy"): 130000,
    ("europe", "Business"): 500000,
    ("europe", "First"): 1300000,
    ("indian_ocean", "Economy"): 115000,
    ("indian_ocean", "Business"): 450000,
    ("indian_ocean", "First"): 950000,
}

AIRPORT_REGION: dict[str, str] = {
    # Japan
    "HND": "japan", "NRT": "japan", "KIX": "japan", "ITM": "japan",
    "FUK": "japan", "CTS": "japan", "NGO": "japan", "OKA": "japan",
    "ISG": "japan", "MMY": "japan", "KOJ": "japan",
    # Near Asia
    "ICN": "near_asia", "GMP": "near_asia", "PUS": "near_asia",
    "TPE": "near_asia", "TSA": "near_asia", "KHH": "near_asia",
    "HKG": "near_asia", "MFM": "near_asia", "PVG": "near_asia",
    "SHA": "near_asia", "PEK": "near_asia", "PKX": "near_asia",
    "GUM": "near_asia", "MNL": "near_asia", "CEB": "near_asia",
    # SE Asia
    "SIN": "se_asia", "BKK": "se_asia", "KUL": "se_asia",
    "SGN": "se_asia", "HAN": "se_asia", "DAD": "se_asia",
    "DPS": "se_asia", "CGK": "se_asia", "PEN": "se_asia", "HKT": "se_asia",
    # Hawaii
    "HNL": "hawaii", "OGG": "hawaii", "KOA": "hawaii",
    # Oceania
    "SYD": "oceania", "MEL": "oceania", "BNE": "oceania",
    "PER": "oceania", "ADL": "oceania", "AKL": "oceania", "CHC": "oceania",
    # Middle East
    "DXB": "middle_east", "AUH": "middle_east", "DOH": "middle_east",
    "RUH": "middle_east", "JED": "middle_east", "KWI": "middle_east", "MCT": "middle_east",
    # Indian Ocean
    "MLE": "indian_ocean", "SEZ": "indian_ocean", "CMB": "indian_ocean",
    # North America
    "LAX": "north_america", "SFO": "north_america", "JFK": "north_america",
    "EWR": "north_america", "ORD": "north_america", "DFW": "north_america",
    "SEA": "north_america", "BOS": "north_america", "IAD": "north_america",
    "IAH": "north_america", "YYZ": "north_america", "YVR": "north_america",
    "MIA": "north_america", "ATL": "north_america", "SAN": "north_america",
    # Europe
    "LHR": "europe", "CDG": "europe", "FRA": "europe", "MUC": "europe",
    "ZRH": "europe", "FCO": "europe", "MXP": "europe", "AMS": "europe",
    "HEL": "europe", "MAD": "europe", "BCN": "europe", "IST": "europe",
    "VIE": "europe", "CPH": "europe", "ARN": "europe", "DUB": "europe",
    "BRU": "europe", "MAN": "europe",
}


def estimate_cash_and_cpp(
    origin: str, dest: str, cabin: str, miles: float, taxes_jpy: int | None = None
) -> dict[str, Any]:
    r1 = AIRPORT_REGION.get(origin, "")
    r2 = AIRPORT_REGION.get(dest, "")
    if r1 == "japan" and r2 == "japan":
        band = "domestic"
    else:
        non_jp = r2 if r1 == "japan" else (r1 if r2 == "japan" else (r2 or r1 or "se_asia"))
        band = non_jp if non_jp != "japan" else "se_asia"
    ref_jpy = CASH_FARE_REF_JPY.get((band, cabin), CASH_FARE_REF_JPY.get(("se_asia", cabin), 180000))
    net_jpy = max(0, ref_jpy - (taxes_jpy or 0))
    yen_per_mile = round(net_jpy / miles, 1) if miles > 0 else 0.0
    return {
        "cash_ref_jpy": ref_jpy,
        "net_value_jpy": net_jpy,
        "yen_per_mile": yen_per_mile,
    }


def build_program_transfer_matrix() -> list[dict[str, Any]]:
    """Build Section 1 transfer table for 100,000 miles across all currencies."""
    order = [
        "ANA", "Mileage Bank", "KrisFlyer", "Asia Miles", "British", "Qatar",
        "Finnair", "Atmos", "AAdvantage", "MileagePlus", "Aeroplan", "Etihad",
        "Qantas", "Flying Blue", "Virgin Atlantic", "Emirates", "Velocity",
        "LifeMiles", "Solaseed", "Miles & More",
    ]
    rows = []
    for key in order:
        spec = PROGRAMS[key]
        c = calc_all_currencies(key, 100000)
        rows.append({
            "key": key,
            "display_ja": spec["display_ja"],
            "alliance": spec["alliance"],
            "amex_direct_ok": spec.get("amex_direct_ratio") is not None,
            "amex_rate_label": (
                "1,000pt→1,000mi (年4万上限)" if spec.get("amex_direct_ratio") == 1.0
                else ("2,500pt→1,000mi" if spec.get("amex_direct_ratio") == 2.5
                      else ("1,250pt→1,000mi" if spec.get("amex_direct_ratio") == 1.25
                            else (spec.get("amex_note") or ("間接可 (BA/QR Avios経由 1.25:1)" if spec.get("amex_avios_hub_ratio") else "直接不可"))))
            ),
            "amex_for_100k": c["amex_direct"] or c["amex_avios_hub"],
            "amex_via_mb_for_100k": c["amex_via_marriott"] if not (c["amex_direct"] or c["amex_avios_hub"]) else None,
            "mb_direct_ok": bool(spec.get("mb_direct")),
            "mb_rate_label": (
                "3:1 + 6万pt毎+10,000mi (実質2.0:1)" if spec.get("mb_direct") and spec.get("mb_bonus_per_60k") == 10000
                else ("3:1 + 6万pt毎+5,000mi (実質2.4:1)" if spec.get("mb_direct") and spec.get("mb_bonus_per_60k") == 5000
                      else ("3:1 (ボーナス対象外)" if spec.get("mb_direct")
                            else ("間接可 (BA/QR Avios経由)" if spec.get("mb_avios_hub") else "交換不可")))
            ),
            "mb_for_100k": c["mb_points"],
            "vpoint_ok": c["vpoint_best"] is not None,
            "vpoint_rate_label": c["vpoint_path"],
            "vpoint_for_100k": c["vpoint_best"],
            "vpoint_alt_for_100k": c["vpoint_alt"],
            "avios_hub": spec.get("avios_hub", False),
            "expiry": spec["expiry"],
            "fuel_surcharge": spec["fuel_surcharge"],
            "transfer_days": f"Amex: {spec['amex_transfer_days']} / Marriott: {spec['mb_transfer_days']}",
            "booking_url": spec["booking_url"],
        })
    return rows


if __name__ == "__main__":
    import json
    print(json.dumps(build_program_transfer_matrix()[:4], ensure_ascii=False, indent=2))
