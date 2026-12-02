"""
台北車站室內定位：讀招牌 → 報「你大概在哪、附近有什麼、靠近哪個出口」
====================================
不做一步一步的路線導引（全程掃地圖太累），只回答使用者最需要的三件事：
    1. 我現在大概在哪一區（台北地下街 Y 區、站前地下街 Z 區…）
    2. 附近有哪些店家／地標（讓使用者自己對照、或問路人時講得出來）
    3. 靠近哪個出口、那個出口通往哪裡

定位方式：只用鏡頭。眼鏡每張影格做 OCR，比對 data/taipei_main_station.json：
    - 店家招牌（「新光三越」「木棉花」…）→ 強線索
    - 出口編號（指標牌上的「Y13」「Z4」「M3」）→ 弱線索（指標可能指向遠處的出口）
連續幾張影格都指向同一個地方才播報，播一次就停，不要一直講。


有座標的資料（來自 OpenStreetMap，tools/osm_import.py 匯入）可以多做：
    - 最近的出口用實際距離排序，說「約幾公尺」
    - 附近 40 公尺內的其他店家、最近的詢問處
    - 手機傳來羅盤方向（heading）時，說出口在「左前方／右手邊…」
      （地下的鋼筋結構會干擾羅盤，所以只在前端回報可信的方向時才用）
    - 同名連鎖店（7-Eleven、國泰世華 ATM…）有好幾家時，用畫面裡其他招牌判斷是哪一家，
      判斷不出來就請使用者再對準別的招牌，不亂猜
"""

import json
import math
import os
import re
import unicodedata

_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
DATA_PATH = os.path.join(_DATA_DIR, "taipei_main_station.json")
HALL_PATH = os.path.join(_DATA_DIR, "taipei_main_1f.json")     # 一樓大廳（相對位置，手動整理）

CONFIRM_FRAMES = 2      # 同一個位置線索要在幾張影格出現才算數
NEAR_SHOP_M = 40        # 「附近還有」的範圍
EXIT_REPORT_M = 200     # 超過這個距離的出口就不報了
AMBIG_RADIUS_M = 60     # 同名店家：離其他線索這麼近才算是那一家
WINDOW_FRAMES = 5       # 在最近幾張影格內累計
HINT_FRAMES = 6         # 掃了這麼多張都沒線索，提示使用者一次
GIVE_UP_FRAMES = 15     # 再掃不到就停止（不要一直開著鏡頭）
MIN_OCR_CONF = 0.5

EXIT_RE = re.compile(r"(?<![A-Z0-9])([YZKRM])\s*-?\s*(\d{1,2})(?!\d)")
# 台北車站一樓的門：出口牌寫「北2門(市民大道)」，地圖寫「北二門」。
# 實測 OCR 常把「門」讀成 月、9、P9、F、阿（「北29（市民大道）」「北2F(市民大道)」），
# 所以「方向＋數字」後面接「門」或接那一側的路名都算；英文行「North 2.」也算。
DOOR_RE = re.compile(r"([東西南北])([1-3一二三])(?:門|[^（(]{0,3}?[（(]?(市民|忠孝|中山|承德))")
DOOR_EN_RE = re.compile(r"(NORTH|SOUTH|EAST|WEST)([1-3])(?!\d)")
_CN_NUM = {"一": "1", "二": "2", "三": "3"}
_EN_DIR = {"NORTH": "北", "SOUTH": "南", "EAST": "東", "WEST": "西"}
_SIDE_ROAD = {"北": "市民", "南": "忠孝", "東": "中山", "西": "承德"}   # 路名前兩個字（OCR 常讀不完整）
MAX_DOORS_PER_FRAME = 2   # 一張影格讀到 3 個以上不同的門，多半是牆上的平面圖，整張都不拿來定位

LOCATE_KEYWORDS = ["我在哪", "這裡是哪", "我現在在哪", "附近有什麼", "附近有甚麼", "最近的出口", "哪個出口"]


# ============================================================
# 資料
# ============================================================
_db_cache = {"mtime": None, "db": None}


def load_db(path: str = DATA_PATH, hall_path: str = HALL_PATH) -> dict:
    """讀店家/出口資料（＋一樓大廳資料）；檔案改過會自動重讀（方便實地蒐集時邊改邊測）。"""
    mtime = (os.path.getmtime(path), os.path.getmtime(hall_path) if os.path.exists(hall_path) else None)
    if _db_cache["db"] is None or _db_cache["mtime"] != mtime:
        with open(path, "r", encoding="utf-8") as f:
            db = json.load(f)
        if mtime[1] is not None:
            with open(hall_path, "r", encoding="utf-8") as f:
                _merge_hall(db, json.load(f))
        db["_exit_map"] = {e["id"].upper(): e for e in db.get("exits", [])}
        # 每家店給一個唯一 id（同名連鎖店會有好幾筆）
        for i, shop in enumerate(db.get("shops", [])):
            shop["_id"] = i
        _db_cache.update(mtime=mtime, db=db)
    return _db_cache["db"]


def _merge_hall(db: dict, hall: dict) -> None:
    """
    把一樓大廳資料（data/taipei_main_1f.json）併進來。大廳只有相對位置：
    店家記「在哪一側、靠近哪個門」，門記「在哪一側、通往哪條路、最近的服務台」。
    分成獨立檔案，osm_import.py 重建主資料時才不會被覆蓋。
    """
    zid = hall["zone"]["id"]
    db.setdefault("zones", {})[zid] = {k: v for k, v in hall["zone"].items() if k != "id"}
    exits = {e["id"]: e for e in db.setdefault("exits", [])}
    for did, info in hall.get("doors", {}).items():
        e = exits.get(did)
        if e is None:
            e = {"id": did, "verified": True, "source": hall.get("source", "")}
            db["exits"].append(e)
        e.update(zone=zid, side=info["side"], leads_to=hall["sides"][info["side"]], help=info.get("help"),
                 xy=info.get("xy"), faces=info.get("faces"))
    for s in hall.get("shops", []):
        db.setdefault("shops", []).append({
            "name": s["name"], "aliases": s.get("aliases", []), "zone": zid, "level": "1",
            "kind": s.get("kind", "shop"), "side": s["side"], "near_exits": s.get("near_doors", []),
            "xy": s.get("xy"), "faces": s.get("faces"),
            "verified": s.get("verified", True), "note": s.get("note", ""), "source": hall.get("source", ""),
        })
    db["_hall"] = {"zone": zid, "help_desks": {h["name"]: h for h in hall.get("help_desks", [])},
                   "weak_names": hall.get("weak_names", []), "map": hall.get("map"),
                   "sides": hall.get("sides", {})}


# ============================================================
# 一樓大廳：使用者面向哪邊、前後左右有什麼
# ============================================================
# 不靠羅盤（站內鋼筋會干擾）：鏡頭正在讀的招牌就在使用者正前方，
# 店面朝南開 → 使用者面向北。只有中島的店（不知道朝哪開）才用手機羅盤。
_DIR_ANGLE = {"北": 0, "東": 90, "南": 180, "西": 270}     # 看板座標的方向（上＝北）
STAND_OFF_PX = 25          # 使用者大約站在招牌前方幾像素（約 5 公尺）
SIDE_SHOP_M = 25           # 左右兩邊要報的店，最遠幾公尺


def _map_angle(dx: float, dy: float) -> float:
    """看板座標（x 往東、y 往南）的向量 → 方位角（0＝看板的上方，順時針）。"""
    return (math.degrees(math.atan2(dx, -dy)) + 360) % 360


def _dist_words(m: float) -> str:
    if m < 10:
        return "很近"
    return f"大約{int(round(m / 10.0)) * 10}公尺"


def hall_view(db: dict, anchor: dict, heading: float = None):
    """
    以 anchor（鏡頭正在讀的店或門）推算使用者的位置和面向，
    回傳 {"facing_text", "left", "right", "doors": [(門, 方向, 距離)], "help": (服務台, 方向, 距離)}；
    推不出面向就回傳 None（交給沒有方向的說法）。
    """
    hall = db.get("_hall") or {}
    mp = hall.get("map")
    if not mp or not anchor.get("xy"):
        return None
    ax, ay = anchor["xy"]
    faces = anchor.get("faces")
    if faces:
        fa = _DIR_ANGLE[faces]
        # 使用者站在店面前方，面對店面（跟店面朝向相反）
        ux = ax + STAND_OFF_PX * math.sin(math.radians(fa))
        uy = ay - STAND_OFF_PX * math.cos(math.radians(fa))
        facing = (fa + 180) % 360
    elif heading is not None:
        ux, uy = ax, ay
        facing = (heading - mp.get("up_bearing_deg", 0)) % 360    # 羅盤（正北）→ 看板方向
    else:
        return None

    k = mp["m_per_px"]

    def rel(x, y):
        dx, dy = x - ux, y - uy
        d = (_map_angle(dx, dy) - facing + 360) % 360
        return relative_dir(d, 0), math.hypot(dx, dy) * k, d

    side_name = min(_DIR_ANGLE, key=lambda s: min(abs(_DIR_ANGLE[s] - facing), 360 - abs(_DIR_ANGLE[s] - facing)))
    road = hall.get("sides", {}).get(side_name, "")
    out = {"facing_text": f"面向{side_name}邊" + (f"（{road}那邊）" if road else ""),
           "left": None, "right": None, "doors": [], "help": None}

    # 左右兩邊最近的店（不含正在看的這家、服務台、警察局）
    lefts, rights = [], []
    for s in db.get("shops", []):
        if s.get("zone") != hall.get("zone") or not s.get("xy") or s["name"] == anchor.get("name") \
                or s.get("kind") in ("information", "police") or s["name"] in hall.get("help_desks", {}) \
                or not s.get("verified", True):                 # 位置是推估的店不拿來報左右
            continue
        name, m, d = rel(*s["xy"])
        if m > SIDE_SHOP_M:
            continue
        if 45 <= d <= 135:
            rights.append((m, s["name"]))
        elif 225 <= d <= 315:
            lefts.append((m, s["name"]))
    out["left"] = min(lefts)[1] if lefts else None
    out["right"] = min(rights)[1] if rights else None

    # 最近的兩個門
    doors = sorted((rel(*e["xy"]) + (e["id"],) for e in db.get("exits", [])
                    if e.get("zone") == hall.get("zone") and e.get("xy") and e["id"] != anchor.get("id")),
                   key=lambda t: t[1])[:2]
    out["doors"] = [(t[3], t[0], t[1]) for t in doors]

    desk = _hall_help(db, anchor, anchor.get("near_exits") or ([anchor["id"]] if anchor.get("id") else []))
    if desk and desk.get("xy"):
        name, m, _ = rel(*desk["xy"])
        out["help"] = (desk, name, m)
    return out


def hall_view_text(view: dict, anchor_label: str) -> list:
    """hall_view() 的結果 → 一段一段的播報。"""
    parts = [view["facing_text"]]
    if anchor_label:
        parts.append(f"正前方是{anchor_label}")
    lr = []
    if view["left"]:
        lr.append(f"左邊是{view['left']}")
    if view["right"]:
        lr.append(f"右邊是{view['right']}")
    if lr:
        parts.append("、".join(lr))
    if view["doors"]:
        parts.append("；".join(f"{d}在你{n}，{_dist_words(m)}" for d, n, m in view["doors"]))
    if view["help"]:
        desk, n, m = view["help"]
        parts.append(f"最近的服務台是{desk['name']}，在你{n}，{_dist_words(m)}，需要協助可以請服務台人員幫忙")
    return parts


def _hall_help(db: dict, anchor: dict, near_exits: list = None):
    """一樓大廳：最近的服務台（看最近的門，沒有就看在哪一側）。anchor 本身就是服務台時不報。"""
    hall = db.get("_hall")
    if not hall:
        return None
    desks = hall["help_desks"]
    name = None
    for eid in near_exits or []:
        e = db["_exit_map"].get(eid.upper()) or {}
        if e.get("help") in desks:
            name = e["help"]
            break
    if name is None:
        name = next((n for n, h in desks.items() if h.get("side") == anchor.get("side")), None)
    if name is None or name == anchor.get("name"):
        return None
    return desks[name]


def _help_phrase(desk: dict) -> str:
    return f"最近的服務台是{desk['name']}，{desk['where']}，需要協助可以請服務台人員幫忙"


def _norm(s: str) -> str:
    """全形轉半形、去空白、轉大寫、臺→台、常見簡體字轉繁體，讓 OCR 結果和資料好比對。"""
    s = unicodedata.normalize("NFKC", s or "")
    s = s.replace("臺", "台").translate(_SIMP)
    return re.sub(r"\s+", "", s).upper()


# RapidOCR 的中文模型常吐出簡體字；這裡只轉跟門、方向有關的字，店名交給下面的近似比對
_SIMP = str.maketrans({"东": "東", "门": "門"})


def _edit1(a: str, b: str) -> bool:
    """a、b 的編輯距離 ≤ 1（差一個字：錯字、多一個字或少一個字）。"""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(x != y for x, y in zip(a, b)) == 1
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = 0
    while i < la and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def _fuzzy_in(name: str, text: str) -> bool:
    """
    OCR 常錯一個字（玉珍齋→玉珍爵、洪瑞珍→淇瑞珍、三友藥妝→三友藥妆）：
    中文店名 3 個字以上、英文 6 個字母以上，文字裡有一段跟店名只差一個字就算。
    """
    cjk = any("一" <= ch <= "鿿" for ch in name)
    if len(name) < (3 if cjk else 6):
        return False
    n = len(name)
    for w in (n - 1, n, n + 1):
        for i in range(0, max(0, len(text) - w) + 1):
            if _edit1(name, text[i:i + w]):
                return True
    return False


def dist_m(a_lat, a_lon, b_lat, b_lon) -> float:
    k = 111320.0
    return math.hypot((a_lat - b_lat) * k, (a_lon - b_lon) * k * math.cos(math.radians(a_lat)))


def bearing_deg(a_lat, a_lon, b_lat, b_lon) -> float:
    """從 a 看 b 的方位角（0=北，順時針）。"""
    dy = b_lat - a_lat
    dx = (b_lon - a_lon) * math.cos(math.radians(a_lat))
    return (math.degrees(math.atan2(dx, dy)) + 360) % 360


def relative_dir(target_bearing: float, heading: float) -> str:
    """目標方位角 vs 使用者面向 → 「前方／右前方／右手邊…」"""
    d = (target_bearing - heading + 360) % 360
    names = ["前方", "右前方", "右手邊", "右後方", "後方", "左後方", "左手邊", "左前方"]
    return names[int(((d + 22.5) % 360) // 45)]


def _has_xy(x) -> bool:
    return x is not None and x.get("lat") is not None and x.get("lon") is not None


# ============================================================
# 單張影格：從 OCR 文字找位置線索
# ============================================================
def find_clues(ocr_items: list, db: dict = None) -> list:
    """
    Args:
        ocr_items: [{"text": str, "conf": float}, ...] 或 [(text, conf), ...]
    Returns:
        [{"kind": "shop"|"exit", "key": 店名或出口編號, "zone": "Y", "weight": int, "text": OCR原文}, ...]
    """
    db = db or load_db()
    clues, seen = [], set()
    for item in ocr_items:
        text, conf = (item.get("text"), item.get("conf", 1.0)) if isinstance(item, dict) else item
        if not text or (conf is not None and conf < MIN_OCR_CONF):
            continue
        t = _norm(str(text))

        # 店家 / 地標招牌（同名連鎖店會對到好幾筆，一起當候選）
        # 先找完全對得上的；這段字一家都對不上，才用「差一個字」的近似比對
        # （不然「台鐵售票處」也會近似對到「高鐵售票處」）
        def exact(nn):
            return len(nn) >= 2 and (nn in t or (len(t) >= 3 and t in nn and len(t) >= len(nn) * 0.6))
        any_exact = any(exact(_norm(n)) for sh in db.get("shops", []) for n in [sh["name"]] + list(sh.get("aliases", [])))
        for shop in db.get("shops", []):
            names = [shop["name"]] + list(shop.get("aliases", []))
            for n in names:
                nn = _norm(n)
                if exact(nn) or (not any_exact and _fuzzy_in(nn, t)):
                    key = ("shop", shop["name"])
                    if key in seen:
                        cands = next(c for c in clues if c["kind"] == "shop" and c["key"] == shop["name"])["candidates"]
                        if all(x["_id"] != shop["_id"] for x in cands):   # 中英文都對到同一家，不重複算
                            cands.append(shop)
                    else:
                        seen.add(key)
                        clues.append({"kind": "shop", "key": shop["name"], "zone": shop.get("zone"),
                                      "weight": 3, "text": str(text), "candidates": [shop]})
                    break

        # 出口編號（指標牌上的 Y13、Z4…）
        for m in EXIT_RE.finditer(t):
            eid = f"{m.group(1)}{int(m.group(2))}"
            key = ("exit", eid)
            if key not in seen:
                seen.add(key)
                clues.append({"kind": "exit", "key": eid, "zone": m.group(1), "weight": 1, "text": str(text)})

        # 台北車站的門（北2門、南一門…）：資料裡有這個門才算
        doors = []
        for m in DOOR_RE.finditer(t):
            if m.group(3) and _SIDE_ROAD[m.group(1)] != m.group(3):
                continue                                   # 方向和路名對不起來（OCR 讀錯），不算
            doors.append(f"{m.group(1)}{_CN_NUM.get(m.group(2), m.group(2))}門")
        doors += [f"{_EN_DIR[m.group(1)]}{m.group(2)}門" for m in DOOR_EN_RE.finditer(t)]
        for did in doors:
            key = ("exit", did)
            if key not in seen and did.upper() in db["_exit_map"]:
                seen.add(key)
                clues.append({"kind": "exit", "key": did, "zone": db["_exit_map"][did]["zone"],
                              "weight": 2, "text": str(text), "door": True})

    if sum(1 for c in clues if c.get("door")) > MAX_DOORS_PER_FRAME:
        return []          # 平面圖上的店名、門都不是使用者身邊的東西
    return clues


# ============================================================
# 組語音描述
# ============================================================
def _exit_phrase(db: dict, eid: str) -> str:
    e = db["_exit_map"].get(eid.upper())
    if e and e.get("leads_to"):
        extra = f"，{e['note']}" if e.get("note") else ""
        return f"{eid}出口（{e['leads_to']}{extra}）"
    return f"{eid}出口"


def _round_m(d: float) -> int:
    return max(10, int(round(d / 10.0)) * 10)


def describe(anchor: dict, db: dict = None, heading: float = None, kind: str = "shop") -> dict:
    """
    把確認過的位置轉成要播報的話。

    anchor: 店家（db["shops"] 的一筆）或出口（db["exits"] 的一筆）
    heading: 使用者面向的方位角（0=北），有的話出口會說「在你左前方」
    """
    db = db or load_db()
    zone = db.get("zones", {}).get(anchor.get("zone") or "", {})
    zone_name = zone.get("name", "台北車站一帶")

    if kind == "exit" and anchor.get("side") and db.get("_hall") and anchor.get("zone") == db["_hall"]["zone"]:
        # 一樓大廳的門：出口牌就在門上，可以直接說在哪一側、最近的服務台
        eid, side = anchor["id"], anchor["side"]
        label = f"{eid}（通往{anchor['leads_to']}）" if anchor.get("leads_to") else eid
        view = hall_view(db, anchor, heading)
        if view:
            parts = hall_view_text(view, label)
            parts[0] = f"你在{zone_name}{side}側，{parts[0]}"
        else:
            parts = [f"你在{zone_name}{side}側，{label}附近"]
            desk = _hall_help(db, anchor, [eid])
            if desk:
                parts.append(_help_phrase(desk))
        parts.append("如果看到的是指向門的箭頭，門可能還在前面")
        return {"text": "，".join(parts) + "。", "short": f"{zone_name}{side}側，{eid}附近",
                "zone": anchor.get("zone"), "key": eid}

    if kind == "exit":
        eid = anchor["id"]
        parts = [f"附近有{eid}出口的指標，你大概在{zone_name}"]
        if anchor.get("leads_to"):
            parts.append(f"{eid}出口通往{anchor['leads_to']}")
        parts.append("指標可能是指向遠一點的出口，可以再對準店家招牌確認")
        return {"text": "，".join(parts) + "。", "short": f"{zone_name}，{eid}出口指標附近",
                "zone": anchor.get("zone"), "key": eid}

    name = anchor["name"]
    parts = [f"你在{zone_name}，{name}附近"]

    if _has_xy(anchor):
        lat, lon = anchor["lat"], anchor["lon"]
        # 所在區塊（例如台北地下街美食區）
        areas = [a for a in db.get("areas", []) if _has_xy(a) and dist_m(lat, lon, a["lat"], a["lon"]) < 120]
        if areas:
            area = min(areas, key=lambda a: dist_m(lat, lon, a["lat"], a["lon"]))
            parts[0] = f"你在{area['name']}，{name}附近"

        # 最近的出口（英文字母編號的，不含車站東西南北門）＋相對方向
        hall_zone = (db.get("_hall") or {}).get("zone")
        exits = sorted((e for e in db.get("exits", []) if _has_xy(e) and e.get("zone") not in ("T", hall_zone)),
                       key=lambda e: dist_m(lat, lon, e["lat"], e["lon"]))[:2]
        exit_bits = []
        for e in exits:
            d = dist_m(lat, lon, e["lat"], e["lon"])
            if d > EXIT_REPORT_M:
                continue
            bit = f"{_exit_phrase(db, e['id'])}約{_round_m(d)}公尺"
            if heading is not None:
                bit += f"，在你{relative_dir(bearing_deg(lat, lon, e['lat'], e['lon']), heading)}"
            exit_bits.append(bit)
        if exit_bits:
            parts.append("最近的出口：" + "；".join(exit_bits))

        # 附近其他店家（不同名、40 公尺內、最近的 3 家）
        near, seen_names = [], {name}
        for s in sorted((x for x in db.get("shops", []) if _has_xy(x)),
                        key=lambda x: dist_m(lat, lon, x["lat"], x["lon"])):
            if s["name"] in seen_names or s.get("kind") in ("information", "police"):
                continue
            if dist_m(lat, lon, s["lat"], s["lon"]) > NEAR_SHOP_M:
                break
            seen_names.add(s["name"])
            near.append(s["name"])
            if len(near) == 3:
                break
        if near:
            parts.append("附近還有" + "、".join(near))

        # 最近的詢問處
        helps = [h for h in db.get("help_points", []) if _has_xy(h)]
        if helps:
            h = min(helps, key=lambda x: dist_m(lat, lon, x["lat"], x["lon"]))
            d = dist_m(lat, lon, h["lat"], h["lon"])
            if d < 250:
                bit = f"最近的{h['name']}約{_round_m(d)}公尺"
                if heading is not None:
                    bit += f"，在你{relative_dir(bearing_deg(lat, lon, h['lat'], h['lon']), heading)}"
                parts.append(bit)
    else:
        # 一樓大廳：有看板位置就說面向哪邊、前後左右有什麼
        view = hall_view(db, anchor, heading) if anchor.get("zone") == (db.get("_hall") or {}).get("zone") else None
        if view:
            parts = hall_view_text(view, name)
            parts[0] = f"你在{zone_name}{anchor['side']}側，{parts[0]}"
            if anchor.get("note"):
                parts.append(anchor["note"])
            return {"text": "，".join(parts) + "。", "short": f"{zone_name}{anchor['side']}側的{name}附近",
                    "zone": anchor.get("zone"), "key": name}

        # 沒有座標的手動資料：用資料裡寫的 near_exits（一樓大廳另外說在哪一側）
        exits = anchor.get("near_exits") or []
        if anchor.get("side"):
            parts[0] = f"你在{zone_name}{anchor['side']}側，{name}附近"
        if exits:
            parts.append("靠近" + "、".join(_exit_phrase(db, e) for e in exits))
        neighbors = [x["name"] for x in db["shops"]
                     if x["name"] != name and x.get("zone") == anchor.get("zone")
                     and x.get("kind") not in ("information", "police")
                     and set(x.get("near_exits") or []) & set(exits)]
        if neighbors:
            parts.append("附近還有" + "、".join(list(dict.fromkeys(neighbors))[:3]))
        desk = _hall_help(db, anchor, exits) if anchor.get("zone") == (db.get("_hall") or {}).get("zone") else None
        if desk:
            parts.append(_help_phrase(desk))
    if anchor.get("note"):
        parts.append(anchor["note"])
    return {"text": "，".join(parts) + "。", "short": f"{zone_name}的{name}附近",
            "zone": anchor.get("zone"), "key": name,
            "lat": anchor.get("lat"), "lon": anchor.get("lon")}


# ============================================================
# 連續影格：累計線索，穩定後播一次就停
# ============================================================
class LocateSession:
    def __init__(self):
        self.frames = []       # 最近幾張影格的線索
        self.count = 0
        self.result = None     # 確認後的 describe() 結果
        self.hinted = False
        self.ambig_told = set()
        self.unknown_told = False
        self.gave_up = False

    @property
    def done(self) -> bool:
        return self.result is not None or self.gave_up

    def intro_text(self) -> str:
        return "好的，請慢慢左右轉頭，讓鏡頭看看附近的店家招牌，我認出來就告訴你。"

    @staticmethod
    def _resolve(cands: list, others: list):
        """
        同名店家有好幾家時，用其他線索（別家招牌、出口編號）的位置挑最近的那一家。
        挑不出來回傳 None（不亂猜）。
        """
        with_xy = [c for c in cands if _has_xy(c)]
        if len(cands) == 1:
            return cands[0]
        if not with_xy or not others:
            return None
        best, best_d = None, None
        for c in with_xy:
            d = min(dist_m(c["lat"], c["lon"], o["lat"], o["lon"]) for o in others)
            if best_d is None or d < best_d:
                best, best_d = c, d
        return best if best_d is not None and best_d <= AMBIG_RADIUS_M else None

    def process(self, ocr_items: list, db: dict = None, heading: float = None) -> dict:
        """
        吃一張影格的 OCR 結果（heading：使用者面向，0=北，可為 None）。
        Returns: {"speak": bool, "text": str, "done": bool, "clues": [...], "result": {...}|None}
        """
        db = db or load_db()
        if self.done:
            return {"speak": False, "text": "", "done": True, "clues": [], "result": self.result}
        self.count += 1
        clues = find_clues(ocr_items, db)
        self.frames.append(clues)
        self.frames = self.frames[-WINDOW_FRAMES:]
        out = {"speak": False, "text": "", "done": False, "clues": clues, "result": None}

        # 最近幾張影格裡，每個線索出現幾次
        tally = {}
        for frame in self.frames:
            for c in frame:
                t = tally.setdefault((c["kind"], c["key"]), {"clue": c, "hits": 0})
                t["hits"] += 1
        confirmed = [t["clue"] for t in tally.values() if t["hits"] >= CONFIRM_FRAMES]

        # 其他線索的位置：唯一的店家、有座標的出口（用來判斷同名連鎖店是哪一家）
        anchors_xy = []
        for t in tally.values():
            c = t["clue"]
            if c["kind"] == "shop" and len(c["candidates"]) == 1 and _has_xy(c["candidates"][0]):
                anchors_xy.append(c["candidates"][0])
            elif c["kind"] == "exit" and _has_xy(db["_exit_map"].get(c["key"].upper())):
                anchors_xy.append(db["_exit_map"][c["key"].upper()])

        # 先看店家（強線索）。「新光三越」這類到處都有廣告的名字是弱線索：
        # 畫面裡有別的店或門就不用它，只有它一個時才拿來定位
        weak = set((db.get("_hall") or {}).get("weak_names", []))
        shop_clues = sorted((c for c in confirmed if c["kind"] == "shop"),
                            key=lambda c: len(c["candidates"]))       # 唯一的店優先
        strong = [c for c in shop_clues if c["key"] not in weak]
        has_door = any(c["kind"] == "exit" and c.get("door") for c in confirmed)
        if strong or has_door:
            shop_clues = strong
        for c in shop_clues:
            others = [x for x in anchors_xy if x.get("name") != c["key"]]
            shop = self._resolve(c["candidates"], others)
            if shop is not None:
                self.result = describe(shop, db, heading=heading)
                out.update(speak=True, text=self.result["text"], done=True, result=self.result)
                return out
            if c["key"] not in self.ambig_told:
                self.ambig_told.add(c["key"])
                out.update(speak=True, text=f"看到{c['key']}，不過台北車站有{len(c['candidates'])}家，"
                                            "請再對準旁邊其他店家的招牌，我才知道是哪一家。")
                return out

        # 只有出口指標（弱線索）
        exit_clues = sorted((c for c in confirmed if c["kind"] == "exit" and c["key"].upper() in db["_exit_map"]),
                            key=lambda c: -c["weight"])                # 大廳的門（出口牌就在門上）優先
        if exit_clues and not shop_clues:
            e = db["_exit_map"][exit_clues[0]["key"].upper()]
            self.result = describe(e, db, kind="exit", heading=heading)
            out.update(speak=True, text=self.result["text"], done=True, result=self.result)
            return out

        if self.count >= GIVE_UP_FRAMES:
            self.gave_up = True
            out.update(speak=True, done=True,
                       text="一直認不出附近的店家，先停止掃描。可以走近一點對準招牌，再說一次「我在哪裡」。")
            return out
        # 讀到字、但資料裡沒有這家店：說一次，讓使用者知道有在辨識
        if ocr_items and not clues and not self.unknown_told and \
                any(len(_norm(str(i.get("text") if isinstance(i, dict) else i[0]))) >= 2 for i in ocr_items):
            self.unknown_told = True
            out.update(speak=True, text="有看到文字，但不是資料裡的店家，請轉向別的招牌試試。")
            return out
        if self.count >= HINT_FRAMES and not self.hinted:
            self.hinted = True
            out.update(speak=True, text="還沒認出附近的店家，試著靠近一點，把鏡頭對準店家招牌。")
        return out


if __name__ == "__main__":
    db = load_db()
    n_xy = sum(1 for e in db["exits"] if _has_xy(e))
    print(f"資料：{len(db['zones'])} 區、{len(db['exits'])} 個出口（{n_xy} 個有座標）、{len(db['shops'])} 個店家/地點")
    for frames, heading in [
        ([[("麵屋武藏", 0.9)], [("麵屋武藏", 0.9)]], 0),
        ([[("7-ELEVEN", 0.9)], [("7-ELEVEN", 0.9)], [("7-ELEVEN", 0.9), ("JINS", 0.9)], [("JINS", 0.8)]], None),
        ([[("名捷印尼餐廳", 0.9)], [("名捷印尼餐廳", 0.9)]], 270),
    ]:
        s = LocateSession()
        for f in frames:
            r = s.process(f, heading=heading)
            if r["text"]:
                print("🔊", r["text"])
        print("---")
