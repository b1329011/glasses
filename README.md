# glasses

視障輔助智慧眼鏡：室外導航（Agent C）＋ 地下街指標牌辨識（sign_detector）。

```
glasses/
├── agent_c_navigation/   # 室外導航：語音指令、路線規劃、逐步導航（Flask，port 8080）
├── sign-detection/       # 指標牌 YOLO 訓練 / 匯出 / 推論 pipeline（best.pt）
└── webapp/               # 指標牌標註/訓練/辨識介面 + 導航 API（FastAPI，port 8000）
```

## 兩者怎麼串起來：車站指標導引

**任何捷運／火車／高鐵站都會啟動**（原本只有台北車站）。導航的搭乘資訊會轉成要依序找的指標，送給 sign_detector，例如：

> 搭捷運機場線普通車往台北車站方向，在新北產業園區轉乘捷運環狀線往大坪林站方向

| 地點 | 送給 sign_detector 的 target |
|---|---|
| 體育大學站（上車） | `機場捷運` → `往台北車站`（提醒搭普通車） |
| 新北產業園區站（站內轉乘） | `環狀線` → `往大坪林` |
| 板橋站（下車） | `出口` |

支援雙北捷運各線、機場捷運（普通車／直達車、往台北車站／往機場）、輕軌、台鐵、高鐵。
不同站轉乘（例如要出站走到另一個站）會先找出口、走過去，再在新的站找月台。

以下是原本以台北車站為例的說明：

導航偵測到使用者「在台北車站」時，依路線決定要找哪些指標，把鏡頭影格送給
sign_detector 的 `/api/navigate` 辨識方向，再用語音播報（例如「淡水信義線在往左的方向」）。

**什麼時候算在台北車站**：路線上的站名是台北車站，或 GPS 進入台北車站周圍 350 公尺內，
而且這時要進出的是捷運、台鐵或高鐵。在台北車站站牌搭公車不會觸發。

| 情境 | 依序要找的指標 |
|---|---|
| 在台北車站搭淡水信義線往淡水 | `淡水信義線` → `往淡水` |
| 板南線到台北車站，站內轉淡水信義線往象山 | `淡水信義線` → `往象山` |
| 轉機場捷運 | `機場捷運` → `往機場` |
| 轉台鐵／高鐵 | `台鐵` → `往樹林`／`高鐵` → `往左營` |
| 在台北車站下車要出站（或出站轉公車） | `出口` |

- 區間車與英文終點站會先換成指標牌上寫的方向，例如 `北投`→`往淡水`、`Dingpu`→`往頂埔`、`亞東醫院`→`往頂埔`
- 連續 2 張影格方向一致才播報，同一句 8 秒內不重複；沒看到目標時，會提示使用者轉頭找
- 使用者走到目前的指標後說「到了」就換下一個指標；最後一個走完，會接著進入「確認上車」或「走向目的地」

程式位置：
- `agent_c_navigation/modules/station_guide.py`：判斷是否在台北車站、規劃要找的指標、穩定播報
- `agent_c_navigation/modules/station_locator.py`：讀招牌定位、組「附近有什麼、靠近哪個出口」
- `agent_c_navigation/modules/sign_client.py`：呼叫指標辨識（合併後端直接呼叫函式；單獨啟動時走 HTTP）
- `agent_c_navigation/modules/routing.py`：`transit_legs` 支援多段搭乘（轉車）
- `agent_c_navigation/nav_api.py`：導航 API（`station_guidance` 階段、`/sign_frame`、`/position`），掛在合併後端的 `/api/agent-c`

## 台北車站室內定位：我在哪裡、附近有什麼

跟教授討論後，室內以台北車站為主，不做全程逐步導引，改成告訴使用者「大概在哪、附近有什麼、靠近哪個出口」，
讓使用者自己判斷怎麼走。

- **我在哪裡**（語音說「我在哪裡／附近有什麼／最近的出口」，或按 📍 按鈕）：開鏡頭，OCR 讀店家招牌和指標上的出口編號（Y13、Z4…），
  比對 `agent_c_navigation/data/taipei_main_station.json`，連續 2 張影格指向同一處才播報，播完自動關鏡頭。
  掃描時鏡頭下方會即時顯示讀到的字；讀到字但不是資料裡的店會說一聲；約 15 張還認不出來就自動停止。
  例：「你在站前地下街（Z區），新光三越附近，靠近Z2出口（南陽街…）、Z4出口（館前路…），附近還有國立台灣博物館。」
- 任何時候都能用，不會打斷正在進行的導航；原本的「依路線找指標」（淡水信義線 → 往淡水、轉乘、找出口）保留。

### 店家與出口資料

`agent_c_navigation/data/taipei_main_station.json`，主要來自 **OpenStreetMap**（© OpenStreetMap contributors，ODbL 授權，報告/展示需標示出處），
再加上市場處、維基百科等公開資料：

- 66 個出口有座標（Y/Z/K/M/R，加上台北車站東西南北門；只差 Y22）
- 130 個地下店家／地點（餐廳、便利商店、台鐵高鐵進出站口、詢問處…），各自有座標、所屬區域、最近出口
- 台北地下街的服飾／百貨／電子／美食區

有座標所以能說「M6 出口約 20 公尺，在你左前方」：方向用手機羅盤（Android 直接可用，iOS 按 📍 時會詢問權限）。
**地下鋼筋會干擾羅盤**，只有讀數新鮮、精度可接受時才會說左右，否則只報距離。

同名連鎖店（7-Eleven 4 家、國泰世華 ATM 5 家、吉豚屋 2 家…）只看到它時不會亂猜，會請使用者再對準旁邊別的招牌。

### 一樓大廳（相對位置）

`agent_c_navigation/data/taipei_main_1f.json`：一樓大廳只記「在大廳哪一側、靠近哪個門」，沒有座標，
來源是新光三越臺北車站 1F 樓層看板加實地照片（2026-11-26）。這個檔案獨立放，`osm_import.py` 重建主資料時不會被覆蓋。

- 讀到店家招牌：「你在台北車站一樓大廳北側，面向北邊（市民大道那邊），正前方是三友藥妝，左邊是美麗市場，北2門在你右手邊，大約20公尺；北3門在你左手邊，大約40公尺，最近的服務台是旅客中心，在你後方…」
- **面向哪邊不靠羅盤**：鏡頭正在讀的招牌就在使用者正前方，店面朝南開＝使用者面向北。每家店、門在 1F 看板上的位置（`xy`）和店面朝向（`faces`）記在 JSON 裡，
  用 9 個門的 OpenStreetMap 座標校正比例（每像素約 0.194 公尺，誤差約 10 公尺），所以只說前後左右和大概幾十公尺。
  中島的店不知道朝哪開（`faces: null`），有手機羅盤才說左右，沒有就只說靠近哪個門。
- 讀到門上的出口牌（北2門(市民大道)）：一樣說面向哪邊、左右是什麼店、另外兩個最近的門和服務台。OCR 常把「門」讀成「月」「9」「P9」，有路名對得上也算。
- 服務台：西側旅客中心（台鐵售票處南端）、東側高鐵旅客服務台（東2門附近），依最近的門決定報哪一個。
- 一張影格讀到 3 個以上不同的門，多半是牆上的平面圖，整張不拿來定位；「新光三越」到處都有廣告，畫面裡有別的店或門時不拿來定位。
- `verified=false` 的店是看板上看不清楚、依照片拍攝順序推估的，實地再確認。

用實地照片測試：

```bash
cd agent_c_navigation
pip install rapidocr_onnxruntime opencv-python-headless
python tools/locate_photo_test.py 照片資料夾 --cache ocr.json
```

更新資料：

```bash
cd agent_c_navigation
python tools/osm_import.py --fetch   # 從 OpenStreetMap 抓最新（需要網路）
python tools/osm_import.py           # 用已存的 data/osm_raw_taipei_main.json 重建
```

實地發現 OSM 沒有的店，可以直接在 JSON 的 `shops` 加（有座標最好，沒有就填 `near_exits`），或到 openstreetmap.org 補上再重新匯入。
存檔後後端會自動重讀。

## 執行

前端和後端都已經合成一個：

- **後端**：`webapp/backend`（FastAPI，port 8000）＝ 指標辨識 API ＋ Agent C 語音導航 API（`/api/agent-c/*`，程式在 `agent_c_navigation/nav_api.py`）。
  台北車站指標導引要辨識時，直接在同一個程式裡呼叫指標辨識，不經過 HTTP。
- **前端**：`webapp/frontend`（Vue）

| 頁面 | 功能 |
|---|---|
| 🗣️ 語音導航（首頁） | 語音指令、GPS 地圖、逐步導航、台北車站指標導引 |
| 🧭 指標導航 | 手動輸入目標，對準指標牌報方向 |

標註、訓練、辨識測試頁已從前端移除（後端的訓練 API 還在；要再訓練可用 `sign-detection/train.py`）。

```bash
# 終端機 1：後端
cd webapp/backend
pip install -r requirements.txt
uvicorn main:app --port 8000

# 終端機 2：前端
cd webapp/frontend
npm install
npm run dev        # 手機開 https://電腦IP:5173
```

Agent C 的金鑰（GEMINI_API_KEY、GOOGLE_MAPS_API_KEY、TDX_*）一樣放在 `agent_c_navigation/.env`，
從 `webapp/backend` 啟動也會讀到。

只想測導航、電腦沒裝 YOLO 時，可以單獨啟動 Agent C（舊版單頁介面，https://電腦IP:8080）：

```bash
cd agent_c_navigation
pip install -r requirements.txt
SIGN_DETECTOR_MOCK=1 python3 app.py     # Windows PowerShell：$env:SIGN_DETECTOR_MOCK="1"; python app.py
```

文字模擬版與轉乘示範：

```bash
cd agent_c_navigation
python3 main.py
python3 modules/transit_navigation.py transfer
```

`agent_c_navigation/.env` 可設定：

```
SIGN_DETECTOR_URL=http://127.0.0.1:8000   # sign_detector 位址（預設）
SIGN_DETECTOR_MOCK=1                       # 沒有模型時用模擬辨識結果展示流程
```

沒有 Google Maps 金鑰時，假資料路線池裡有一條轉乘示範路線：說「導航去台北車站」，
再說兩次「換一個」就能選到它。
