"""
用實地照片測「我在哪裡」：每張照片跑 OCR，再丟進 LocateSession，看會不會講對位置。
====================================
用法（在 agent_c_navigation 資料夾）：
    pip install rapidocr_onnxruntime opencv-python-headless
    python tools/locate_photo_test.py 照片資料夾
    python tools/locate_photo_test.py 照片資料夾 --cache ocr.json   # OCR 結果存起來，改資料後重跑很快

每張照片連送兩次（實際使用時鏡頭連續幾張影格差不多），印出讀到的字、找到的線索、會播報的話。
OCR 設定和後端一樣：RapidOCR、最長邊縮到 1024。
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from modules import station_locator as sl  # noqa: E402


def run_ocr(folder: str) -> dict:
    import cv2
    from rapidocr_onnxruntime import RapidOCR
    reader, out = RapidOCR(), {}
    files = sorted(f for f in os.listdir(folder) if f.lower().endswith((".jpg", ".jpeg", ".png")))
    for i, f in enumerate(files, 1):
        img = cv2.imread(os.path.join(folder, f))
        if img is None:
            continue
        h, w = img.shape[:2]
        s = min(1.0, 1024 / max(h, w))
        if s < 1:
            img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
        res, _ = reader(img)
        out[f] = [{"text": t, "conf": round(float(c), 3)} for _b, t, c in (res or [])]
        print(f"\rOCR {i}/{len(files)}", end="", flush=True)
    print()
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--cache", help="OCR 結果的快取檔（有就直接讀，沒有就跑完存起來）")
    args = ap.parse_args()

    if args.cache and os.path.exists(args.cache):
        ocr = json.load(open(args.cache, encoding="utf-8"))
    else:
        ocr = run_ocr(args.folder)
        if args.cache:
            json.dump(ocr, open(args.cache, "w", encoding="utf-8"), ensure_ascii=False)

    db = sl.load_db()
    located = ambiguous = 0
    for f, items in ocr.items():
        clues = sl.find_clues(items, db)
        s, said = sl.LocateSession(), ""
        for _ in range(2):
            r = s.process(items, db)
            said = r["text"] or said
        if r["done"] and r["result"]:
            located += 1
        elif said.startswith("看到"):
            ambiguous += 1
        texts = [t["text"] for t in items if t["conf"] >= sl.MIN_OCR_CONF][:6]
        print(f"{f}\n  讀到：{texts}\n  線索：{[c['key'] for c in clues]}")
        if said:
            print(f"  🔊 {said}")
    print(f"\n{len(ocr)} 張：{located} 張講出位置、{ambiguous} 張請使用者再對準別的招牌（同名連鎖店）")


if __name__ == "__main__":
    sys.exit(main())
