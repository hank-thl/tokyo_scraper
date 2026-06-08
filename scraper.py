import requests
from bs4 import BeautifulSoup
import time
import json
import os
import re
from urllib.parse import urlparse
from google import genai

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

BASE_URL = "https://t-navi.city.taito.lg.jp"
LIST_URL = f"{BASE_URL}/spot?categoryIds=6,7,8,9,10,11,12,13,14,15,16"
ALLOWED_DOMAIN = "t-navi.city.taito.lg.jp"
MAX_PAGES = 3

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

if load_dotenv:
    load_dotenv()

GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY")
if not GOOGLE_API_KEY:
    raise EnvironmentError("請先設定環境變數 GOOGLE_API_KEY")

gemini = genai.Client(api_key=GOOGLE_API_KEY)

SDG_OPTIONS = [
    # 💰 經濟與消費 (特別適合：伴手禮、美食)
    "支持在地經濟", "在地生產與採購", "傳統老店/商店街", "友善小農/在地食材",
    
    # ⛩️ 文化與歷史 (特別適合：景點、活動)
    "歷史建築保存", "傳統工藝傳承", "宗教與信仰文化", "在地飲食文化",
    
    # 🍃 空間與永續 (特別適合：住宿、景點)
    "老屋活化", "綠色環保旅宿", "徒步友善區", "減塑/減碳理念",
    
    # 🤝 社會與體驗 (特別適合：活動、全類別)
    "教育與深度體驗", "社區發展與回饋", "無障礙空間", "跨文化交流"
]


def is_external(url: str) -> bool:
    parsed = urlparse(url)
    return bool(parsed.netloc) and parsed.netloc != ALLOWED_DOMAIN


def normalize_url(href: str) -> str:
    if href.startswith("http"):
        return href
    return BASE_URL + href


def find_next_page(soup: BeautifulSoup, current_page: int) -> str | None:
    pagination = soup.find(class_="pagination")
    if not pagination:
        return None
    for a_tag in pagination.find_all("a"):
        if a_tag.get_text(strip=True) == str(current_page + 1):
            href = a_tag.get("href", "")
            return href if href.startswith("http") else BASE_URL + href
    return None


def parse_spots_from_page(soup: BeautifulSoup) -> list[dict]:
    spots = []
    for title_el in soup.find_all(class_="post-title"):
        a_tag = title_el.find("a")
        if not a_tag:
            continue

        name_jp = a_tag.get_text(strip=True)
        detail_url = normalize_url(a_tag.get("href", ""))

        img_url = ""
        parent = title_el.parent
        while parent:
            img_wrapper = parent.find(class_="post-image")
            if img_wrapper:
                img_tag = img_wrapper.find("img")
                if img_tag:
                    raw = (
                        img_tag.get("src")
                        or img_tag.get("data-src")
                        or img_tag.get("data-lazy-src")
                        or ""
                    )
                    if raw:
                        img_url = normalize_url(raw)
                break
            parent = parent.parent

        spots.append({
            "name_jp": name_jp,
            "detail_url": detail_url,
            "image_url": img_url,
        })
    return spots


def fetch_spot_list() -> list[dict]:
    all_spots = []
    current_url = LIST_URL

    for page_num in range(1, MAX_PAGES + 1):
        print(f"正在取得第 {page_num} 頁：{current_url}")
        resp = requests.get(current_url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        page_spots = parse_spots_from_page(soup)
        print(f"  本頁找到 {len(page_spots)} 筆景點")
        all_spots.extend(page_spots)

        if page_num < MAX_PAGES:
            next_url = find_next_page(soup, page_num)
            if not next_url:
                print(f"  第 {page_num} 頁已是最後一頁，停止翻頁")
                break
            current_url = next_url
            time.sleep(2)

    print(f"共取得 {len(all_spots)} 筆景點")
    return all_spots


def fetch_description(url: str) -> str | None:
    """
    回傳景點介紹文字。
    若最終 URL 為外部網域（如 gnavi.co.jp），回傳 None 表示略過。
    """
    if is_external(url):
        print(f"  [略過] 連結本身為外部網域：{url}")
        return None

    try:
        resp = requests.get(url, headers=HEADERS, allow_redirects=True, timeout=15)
        final_url = resp.url
        if is_external(final_url):
            print(f"  [略過] 重新導向至外部網域：{final_url}")
            return None

        soup = BeautifulSoup(resp.text, "html.parser")
        desc_el = soup.find(class_="spot-description")
        return desc_el.get_text(separator="\n", strip=True) if desc_el else ""

    except requests.RequestException as e:
        print(f"  [錯誤] 無法取得詳細頁面：{e}")
        return None


def call_gemini(name_jp: str, description_jp: str) -> dict:
    prompt = f"""
你是一位專業的日文旅遊內容編譯員。請根據以下日文景點資料，以 JSON 格式回覆，禁止使用 Markdown 程式碼區塊。

景點名稱（日文）：{name_jp}
景點介紹（日文）：{description_jp if description_jp else "（無介紹）"}

請嚴格輸出以下 JSON 結構，不得添加其他文字：
{{
  "name_zh": "繁體中文景點名稱",
  "description_zh": "繁體中文景點介紹（至少 80 字）",
  "sdg_tags": ["標籤1", "標籤2"],
  "ai_context": "AI 背景介紹（繁體中文，至少 150 字，包含歷史背景、文化意義、旅遊建議）"
}}

sdg_tags 請從以下選項中選擇最相關的 2～4 個：
{", ".join(SDG_OPTIONS)}
"""

    for attempt in range(3):
        try:
            response = gemini.models.generate_content(
                model="gemini-2.5-flash-lite", contents=prompt
            )
            time.sleep(4)
            break
        except Exception as e:
            if attempt == 2:
                raise
            print(f"  [重試 {attempt + 1}/3] Gemini 限流，等待 15 秒...")
            time.sleep(15)
    text = response.text.strip()

    # 移除可能殘留的 markdown 程式碼區塊
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)

    return json.loads(text.strip())


def main():
    output_path = "taito_spots.json"

    # 讀取已完成的資料，實現斷點續跑
    if os.path.exists(output_path):
        with open(output_path, "r", encoding="utf-8") as f:
            results = json.load(f)
        done_names = {r["name"]["jp"] for r in results}
        print(f"載入既有資料：{len(results)} 筆，將跳過已處理的景點")
    else:
        results = []
        done_names = set()

    spots = fetch_spot_list()
    pending = [s for s in spots if s["name_jp"] not in done_names]
    print(f"待處理：{len(pending)} 筆（已完成 {len(done_names)} 筆）\n")

    for idx, spot in enumerate(pending, start=len(done_names) + 1):
        print(f"\n[{idx}/{len(spots)}] {spot['name_jp']}")
        print(f"  URL：{spot['detail_url']}")

        time.sleep(2)

        description_jp = fetch_description(spot["detail_url"])
        if description_jp is None:
            print("  → 已略過（外部連結）")
            continue

        print(f"  介紹字數：{len(description_jp)} 字")
        print("  呼叫 Gemini API 中...")

        try:
            gemini_data = call_gemini(spot["name_jp"], description_jp)
        except (json.JSONDecodeError, Exception) as e:
            print(f"  [錯誤] Gemini 回應解析失敗：{e}")
            continue

        record = {
            "category": "spot",
            "name": {
                "zh": gemini_data.get("name_zh", ""),
                "jp": spot["name_jp"],
            },
            "image_url": spot["image_url"],
            "ui_description": {
                "zh": gemini_data.get("description_zh", ""),
                "jp": description_jp,
            },
            "sdg_tags": gemini_data.get("sdg_tags", []),
            "ai_context": gemini_data.get("ai_context", ""),
        }

        results.append(record)
        print(f"  → 完成：{record['name']['zh']}")

        # 每筆完成後立即存檔，確保中途中斷不遺失進度
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)

    print(f"\n全部完成，共 {len(results)} 筆資料已儲存至 {output_path}")


if __name__ == "__main__":
    main()
