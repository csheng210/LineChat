r"""export_flex_examples.py - 匯出 formats/ 各家卡片的範例 JSON 到本目錄。

用法(在 LineChatEventHandle 目錄下, 用它的 venv):
  ..\samples\flex_examples\export_flex_examples.py
產出 *-example.json 可直接貼進 LINE Flex Message Simulator 預覽:
  https://developers.line.biz/console/flex/
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EHT = HERE.parents[1] / "LineChatEventHandle"
sys.path.insert(0, str(EHT))

from formats import flex_general_card, flex_hotel_choice_card  # noqa: E402
from formats import flex_room_info_card, flex_position_card  # noqa: E402
from formats import flex_room_photos_card  # noqa: E402


def _dump(name: str, msg) -> None:
    if not msg:
        print(f"  {name}: 算繪失敗(跳過)")
        return
    path = HERE / f"{name}-example.json"
    path.write_text(json.dumps(msg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  {name} -> {path.name}")


def main() -> None:
    # 1) 通用卡片
    _dump("flex_general_card", flex_general_card.render(
        "建聖您好！以下是藍海風晴的空房與價格整理：\n"
        "四人房 NT$2,500/晚、二人房 NT$1,700/晚，目前房況充裕。\n"
        "確認好房型後隨時可以幫您訂房！", guest_name="建聖"))
    # 2) 民宿選擇輪播卡(三家照片 + 按鈕)
    try:
        from config import FLEX_IMAGE_URLS
    except Exception:
        FLEX_IMAGE_URLS = {}
    _dump("flex_hotel_choice_card", flex_hotel_choice_card.render(
        "請問你想查詢哪一家民宿呢?", ask_kind="vacancy", images=FLEX_IMAGE_URLS))
    # 3) 房間資訊輪播卡(前五間 + 更多房間資訊)
    rooms = [
        {"name": "馬公海景四人房", "pdid": "1",
         "photo_url": "https://www.summer-blue.com/images/demo1.jpg",
         "price_weekday": "3480", "price_holiday": "3880",
         "detail_url": "https://www.summer-blue.com/product/item/?pdid=1"},
        {"name": "望安海景二人房", "pdid": "4",
         "photo_url": "https://www.summer-blue.com/images/demo2.jpg",
         "price_weekday": "2480", "price_holiday": "2880",
         "detail_url": "https://www.summer-blue.com/product/item/?pdid=4"},
    ]
    _dump("flex_room_info_card", flex_room_info_card.render(
        "房間資訊: 藍海風晴", rooms=rooms,
        gallery_url="https://www.summer-blue.com/Room.aspx/Gallery/1",
        guest_name="建聖"))
    # 4) 房間照片輪播卡(詳情頁照片, 每張一頁)
    _dump("flex_room_photos_card", flex_room_photos_card.render(
        "房間資訊: 藍海風晴 馬公海景四人房",
        room_photos=[
            "https://www.summer-blue.com/Resources/catalog_demo/D81_4029-sea.jpg",
            "https://www.summer-blue.com/Resources/catalog_demo/D81_4025-sea.jpg",
            "https://www.summer-blue.com/Resources/catalog_demo/D81_4024-sea.jpg"],
        room_name="馬公海景四人房",
        detail_url="https://www.summer-blue.com/product/item/?pdid=1",
        guest_name="建聖"))
    # 5) 位置輪播卡(讀真實參考文檔; 缺檔時用內建最小範例)
    ref = (EHT.parents[1] / "LineChatActions" / "question_class_rag" /
           "reference" / "05-民宿介紹與民宿位置與交通停車與接駁服務.md")
    text = ref.read_text(encoding="utf-8") if ref.is_file() else (
        "# 澎湖民宿-藍海天晴 民宿介紹與位置\n\n## 位置簡介\n步行約 3~5 分鐘可達山水沙灘。\n"
        "## 地址\n民宿外觀圖片：\n地址:澎湖縣馬公市山水里48-6號\n"
        "google 位置: https://maps.app.goo.gl/demo\n")
    _dump("flex_position_card", flex_position_card.render(text, hotel_name="藍海天晴"))


if __name__ == "__main__":
    main()
