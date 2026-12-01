"""Curated Taiwan stock universe & supply-chain cross-check helper."""

from typing import Any, Dict, List, Optional

from tw_stock.db import TwStockDB

# Curated representative Taiwan companies across electronics, equipment, industrials, shipping & financials.
CURATED_TW_UNIVERSE: List[Dict[str, Any]] = [
    # 半導體晶圓/封測
    {"code": "2330", "name": "台積電", "market": "TWSE", "sector_tag": "半導體",
     "role": "全球先進製程晶圓代工龍頭", "products": "3nm/5nm/CoWoS 先進封裝",
     "upstream": ["3131", "3583", "1560", "5434", "2404"], "downstream": ["2454", "2379", "3443"], "peers": ["2303", "3711"]},
    {"code": "2303", "name": "聯電", "market": "TWSE", "sector_tag": "半導體",
     "role": "成熟製程晶圓代工", "products": "28nm/40nm HV/OLED驅動IC代工",
     "upstream": ["5434", "3532"], "downstream": ["3034", "2379"], "peers": ["2330", "5347"]},
    {"code": "3711", "name": "日月光投控", "market": "TWSE", "sector_tag": "半導體",
     "role": "全球第一大封測廠", "products": "IC封裝測試、先進封裝、EMS",
     "upstream": ["2330", "3037", "3189"], "downstream": ["2454", "2317"], "peers": ["6239", "2449"]},
    {"code": "2449", "name": "京元電子", "market": "TWSE", "sector_tag": "半導體",
     "role": "AI/HPC 晶片測試龍頭", "products": "晶圓測試、成品測試、Burn-in",
     "upstream": ["2330", "3711"], "downstream": ["2454"], "peers": ["3711", "6239"]},
    {"code": "6239", "name": "力成", "market": "TWSE", "sector_tag": "半導體",
     "role": "記憶體與邏輯封測大廠", "products": "DRAM/NAND封測、先進封裝",
     "upstream": ["2408", "2344"], "downstream": ["2454", "2317"], "peers": ["3711", "2449"]},
    # IC 設計
    {"code": "2454", "name": "聯發科", "market": "TWSE", "sector_tag": "半導體",
     "role": "手機/AI邊緣SoC設計龍頭", "products": "天璣旗艦SoC、Wi-Fi 7、ASIC",
     "upstream": ["2330", "3711", "2449"], "downstream": ["2317", "2382"], "peers": ["3034", "2379"]},
    {"code": "3034", "name": "聯詠", "market": "TWSE", "sector_tag": "半導體",
     "role": "顯示驅動IC與SoC設計", "products": "OLED DDIC、TDDI、TV SoC",
     "upstream": ["2303", "2330"], "downstream": ["2409", "3481"], "peers": ["2379", "2454"]},
    {"code": "2379", "name": "瑞昱", "market": "TWSE", "sector_tag": "半導體",
     "role": "網通與音訊控制IC設計", "products": "乙太網路、Wi-Fi、車用乙太網晶片",
     "upstream": ["2330", "2303"], "downstream": ["2345", "5388", "3596"], "peers": ["2454", "3034"]},
    {"code": "3443", "name": "創意", "market": "TWSE", "sector_tag": "半導體",
     "role": "ASIC 與 IP 設計服務", "products": "AI ASIC、NRE、Turnkey",
     "upstream": ["2330"], "downstream": ["2382", "6669"], "peers": ["3661", "3035"]},
    # 半導體設備與廠務
    {"code": "3131", "name": "弘塑", "market": "TPEX", "sector_tag": "設備與自動化",
     "role": "CoWoS 濕製程設備龍頭", "products": "單晶圓洗淨、酸槽蝕刻設備",
     "upstream": ["2049", "1590"], "downstream": ["2330", "3711"], "peers": ["3583", "6187"]},
    {"code": "3583", "name": "辛耘", "market": "TWSE", "sector_tag": "設備與自動化",
     "role": "再生晶圓與先進封裝濕製程設備", "products": "自製濕製程設備、代理設備、再生晶圓",
     "upstream": ["1560"], "downstream": ["2330", "3711"], "peers": ["3131", "6187"]},
    {"code": "1560", "name": "中砂", "market": "TWSE", "sector_tag": "設備與自動化",
     "role": "先進製程鑽石碟與再生晶圓", "products": "CMP鑽石碟、再生晶圓、砂輪",
     "upstream": ["2049"], "downstream": ["2330", "2303"], "peers": ["3583", "3680"]},
    {"code": "2404", "name": "漢唐", "market": "TWSE", "sector_tag": "設備與自動化",
     "role": "無塵室與廠務機電工程龍頭", "products": "無塵室統包、機電工程",
     "upstream": ["1519", "1513"], "downstream": ["2330", "2303"], "peers": ["6196", "5536"]},
    {"code": "5434", "name": "崇越", "market": "TWSE", "sector_tag": "設備與自動化",
     "role": "半導體材料通路與環保工程", "products": "光阻液、矽晶圓、石英材料、廠務工程",
     "upstream": ["1560"], "downstream": ["2330", "2303"], "peers": ["2404", "3010"]},
    # AI 伺服器 / 電子代工 / 電源
    {"code": "2317", "name": "鴻海", "market": "TWSE", "sector_tag": "AI伺服器與硬體",
     "role": "全球電子代工與AI伺服器機櫃龍頭", "products": "AI伺服器、iPhone組裝、車用電子",
     "upstream": ["2330", "2308", "3017", "2383"], "downstream": [], "peers": ["2382", "3231", "6669"]},
    {"code": "2382", "name": "廣達", "market": "TWSE", "sector_tag": "AI伺服器與硬體",
     "role": "CSP AI伺服器主力ODM", "products": "AI伺服器、筆電、車用電腦",
     "upstream": ["2330", "2308", "3017", "2383"], "downstream": [], "peers": ["2317", "3231", "6669"]},
    {"code": "3231", "name": "緯創", "market": "TWSE", "sector_tag": "AI伺服器與硬體",
     "role": "AI GPU基板與伺服器代工", "products": "GPU模組基板、AI伺服器、筆電",
     "upstream": ["2383", "6274", "3017"], "downstream": ["6669"], "peers": ["2382", "2317"]},
    {"code": "6669", "name": "緯穎", "market": "TWSE", "sector_tag": "AI伺服器與硬體",
     "role": "純雲端資料中心伺服器ODM", "products": "CSP客製化AI/通用伺服器",
     "upstream": ["3231", "2308", "3017", "3324"], "downstream": [], "peers": ["2382", "2317"]},
    {"code": "2308", "name": "台達電", "market": "TWSE", "sector_tag": "AI伺服器與硬體",
     "role": "AI伺服器電源與液冷散熱龍頭", "products": "高瓦數電源、DC-DC轉換器、散熱、工業自動化",
     "upstream": ["3037"], "downstream": ["2317", "2382", "6669"], "peers": ["2301", "3017"]},
    {"code": "2301", "name": "光寶科", "market": "TWSE", "sector_tag": "AI伺服器與硬體",
     "role": "雲端電源與光電元件廠", "products": "AI伺服器電源、光耦合器、車用照明",
     "upstream": [], "downstream": ["2382", "3231", "2317"], "peers": ["2308"]},
    # PCB / CCL / 散熱
    {"code": "2383", "name": "台光電", "market": "TWSE", "sector_tag": "PCB與材料",
     "role": "高階AI伺服器與800G交換器CCL龍頭", "products": "無鹵素高頻高速銅箔基板",
     "upstream": ["1303"], "downstream": ["2368", "3037", "2382", "2345"], "peers": ["6274", "6213"]},
    {"code": "6274", "name": "台燿", "market": "TPEX", "sector_tag": "PCB與材料",
     "role": "高速CCL與800G交換器板材供應商", "products": "高階高速銅箔基板",
     "upstream": ["1303"], "downstream": ["2368", "2345", "3231"], "peers": ["2383", "6213"]},
    {"code": "3037", "name": "欣興", "market": "TWSE", "sector_tag": "PCB與材料",
     "role": "ABF載板與高階HDI龍頭", "products": "ABF/BT載板、HDI、PCB",
     "upstream": ["2383"], "downstream": ["2330", "3711", "2382"], "peers": ["8046", "3189"]},
    {"code": "2368", "name": "金像電", "market": "TWSE", "sector_tag": "PCB與材料",
     "role": "AI伺服器與高階交換器多層PCB龍頭", "products": "高層數伺服器板、800G網通板",
     "upstream": ["2383", "6274"], "downstream": ["2382", "6669", "2345"], "peers": ["3037", "4958"]},
    {"code": "3017", "name": "奇鋐", "market": "TWSE", "sector_tag": "AI伺服器與硬體",
     "role": "AI伺服器氣冷與液冷散熱龍頭", "products": "3D VC、水冷板、CDU、機殼風扇",
     "upstream": [], "downstream": ["2317", "2382", "6669"], "peers": ["3324", "3653", "2421"]},
    {"code": "3324", "name": "雙鴻", "market": "TPEX", "sector_tag": "AI伺服器與硬體",
     "role": "水冷散熱模組主力廠", "products": "水冷板、分歧管、VC均熱板",
     "upstream": [], "downstream": ["6669", "2382", "3231"], "peers": ["3017", "3653"]},
    # 網通
    {"code": "2345", "name": "智邦", "market": "TWSE", "sector_tag": "網通",
     "role": "白牌資料中心400G/800G交換器龍頭", "products": "AI加速卡、400G/800G Switch",
     "upstream": ["2383", "6274", "2368", "2379"], "downstream": [], "peers": ["5388", "3596"]},
    {"code": "5388", "name": "中磊", "market": "TWSE", "sector_tag": "網通",
     "role": "電信寬頻與Wi-Fi 7設備ODM", "products": "PON光纖設備、5G FWA、Wi-Fi 7",
     "upstream": ["2379", "2454"], "downstream": [], "peers": ["3596", "2345"]},
    {"code": "3596", "name": "智易", "market": "TWSE", "sector_tag": "網通",
     "role": "寬頻閘道器與5G FWA廠", "products": "Wi-Fi 7路由器、5G FWA、光纖接取設備",
     "upstream": ["2379", "2454"], "downstream": [], "peers": ["5388", "2345"]},
    # 重電與自動化
    {"code": "1519", "name": "華城", "market": "TWSE", "sector_tag": "重電與綠能",
     "role": "北美電力變壓器與台灣強韌電網核心廠", "products": "大型電力變壓器、配電盤",
     "upstream": [], "downstream": ["2404"], "peers": ["1513", "1503", "1504"]},
    {"code": "1513", "name": "中興電", "market": "TWSE", "sector_tag": "重電與綠能",
     "role": "GIS氣體絕緣開關設備龍頭", "products": "345kV/161kV GIS開關、氫能設備",
     "upstream": [], "downstream": ["2404"], "peers": ["1519", "1503"]},
    {"code": "1503", "name": "士電", "market": "TWSE", "sector_tag": "重電與綠能",
     "role": "重電變壓器與電裝設備廠", "products": "變壓器、低壓開關、自動化設備",
     "upstream": [], "downstream": [], "peers": ["1519", "1513", "1504"]},
    {"code": "1590", "name": "亞德客-KY", "market": "TWSE", "sector_tag": "設備與自動化",
     "role": "大中華區氣動元件龍頭", "products": "氣動執行/控制元件、線性滑軌",
     "upstream": [], "downstream": ["2049", "3131"], "peers": ["2049"]},
    {"code": "2049", "name": "上銀", "market": "TWSE", "sector_tag": "設備與自動化",
     "role": "滾珠螺桿與線性滑軌傳動龍頭", "products": "線性滑軌、滾珠螺桿、工業機器人",
     "upstream": [], "downstream": ["3131", "1560"], "peers": ["1590"]},
    # 傳產 / 航運 / 工業電腦
    {"code": "2395", "name": "研華", "market": "TWSE", "sector_tag": "AI伺服器與硬體",
     "role": "全球工業電腦與邊緣AI龍頭", "products": "嵌入式系統、工業物聯網平台",
     "upstream": ["2330", "2379"], "downstream": [], "peers": ["6414"]},
    {"code": "2603", "name": "長榮", "market": "TWSE", "sector_tag": "傳產與航運",
     "role": "台灣貨櫃航運龍頭", "products": "遠洋貨櫃運輸",
     "upstream": [], "downstream": ["9910", "1476"], "peers": ["2609", "2615"]},
    {"code": "1216", "name": "統一", "market": "TWSE", "sector_tag": "傳產與航運",
     "role": "食品飲料與零售通路龍頭", "products": "食品飲料、統一超通路、包裝",
     "upstream": [], "downstream": [], "peers": ["2105", "9910"]},
    {"code": "9910", "name": "豐泰", "market": "TWSE", "sector_tag": "傳產與航運",
     "role": "運動鞋製造代工龍頭", "products": "Nike運動鞋代工",
     "upstream": ["1301"], "downstream": [], "peers": ["1476", "2105"]},
    {"code": "1476", "name": "儒鴻", "market": "TWSE", "sector_tag": "傳產與航運",
     "role": "機能性布料與成衣垂直整合龍頭", "products": "彈性針織布、運動機能成衣",
     "upstream": [], "downstream": [], "peers": ["9910"]},
    # 金融
    {"code": "2886", "name": "兆豐金", "market": "TWSE", "sector_tag": "金融",
     "role": "公股外匯與企金龍頭金控", "products": "企金放款、外匯、證券、產險",
     "upstream": [], "downstream": [], "peers": ["2881", "2882", "2891"], "is_financial": 1},
    {"code": "2891", "name": "中信金", "market": "TWSE", "sector_tag": "金融",
     "role": "民營消金與信用卡龍頭金控", "products": "消金財管、法金、壽險",
     "upstream": [], "downstream": [], "peers": ["2881", "2882", "2886"], "is_financial": 1},
]


def seed_curated_universe(db: TwStockDB) -> int:
    """Populate ``tw_companies`` and ``tw_supply_chain`` with curated TW baseline data."""
    company_rows = []
    sc_rows = []
    for item in CURATED_TW_UNIVERSE:
        company_rows.append(
            {
                "code": item["code"],
                "name": item["name"],
                "market": item["market"],
                "sector_tag": item["sector_tag"],
                "is_financial": item.get("is_financial", 0),
            }
        )
        sc_rows.append(
            {
                "code": item["code"],
                "upstream_codes": item.get("upstream", []),
                "downstream_codes": item.get("downstream", []),
                "peer_codes": item.get("peers", []),
                "supply_chain_role": item.get("role", ""),
                "key_products": item.get("products", ""),
            }
        )
    db.upsert_companies(company_rows)
    return db.upsert_supply_chain(sc_rows)


def build_supply_chain_report(db: TwStockDB, code: str) -> Dict[str, Any]:
    """
    Assemble upstream, downstream, and peer monthly revenue & quarterly health metrics
    from the local DB for cross-checking a target stock.
    """
    code = str(code).strip()
    sc = db.get_supply_chain(code)
    comp = db.get_company(code)

    def _summarize_peer(peer_code: str) -> Dict[str, Any]:
        p_comp = db.get_company(peer_code) or {"code": peer_code, "name": peer_code}
        revs = db.get_monthly_revenues(peer_code, limit=3)
        qtrs = db.get_quarterly_financials(peer_code, limit=2)
        val = db.get_latest_valuation(peer_code) or {}
        latest_rev = revs[0] if revs else {}
        latest_q = qtrs[0] if qtrs else {}
        return {
            "code": peer_code,
            "name": p_comp.get("name", peer_code),
            "industry": p_comp.get("sector_tag") or p_comp.get("industry") or "",
            "price": val.get("close"),
            "pe": val.get("pe"),
            "latest_ym": latest_rev.get("ym"),
            "month_mom_pct": latest_rev.get("mom_pct"),
            "month_yoy_pct": latest_rev.get("yoy_pct"),
            "cum_yoy_pct": latest_rev.get("cum_yoy_pct"),
            "latest_quarter": latest_q.get("period"),
            "q_eps": latest_q.get("eps"),
            "dso_days": latest_q.get("dso"),
            "dio_days": latest_q.get("dio"),
        }

    if not sc:
        # Fallback: same sector_tag peers from DB
        peers: List[str] = []
        if comp and (comp.get("sector_tag") or comp.get("industry")):
            kw = comp.get("sector_tag") or comp.get("industry")
            peers = [
                c["code"]
                for c in db.list_companies(industry_keyword=kw)
                if c["code"] != code
            ][:5]
        return {
            "code": code,
            "name": comp["name"] if comp else code,
            "role": "",
            "key_products": "",
            "upstream": [],
            "downstream": [],
            "peers": [_summarize_peer(p) for p in peers],
        }

    return {
        "code": code,
        "name": comp["name"] if comp else code,
        "role": sc.get("supply_chain_role", ""),
        "key_products": sc.get("key_products", ""),
        "upstream": [_summarize_peer(c) for c in sc.get("upstream_codes", [])],
        "downstream": [_summarize_peer(c) for c in sc.get("downstream_codes", [])],
        "peers": [_summarize_peer(c) for c in sc.get("peer_codes", [])],
    }
