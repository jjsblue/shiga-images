from datetime import datetime, timedelta, timezone
import json
import os
import re
from playwright.sync_api import sync_playwright

WEATHERNEWS_SPOTS = {
    "yakebitai": "https://weathernews.jp/ski/spot/34803/",   # 第一區：燒額山
    "ichinose": "https://weathernews.jp/ski/spot/34820/",    # 第二區：一之瀨
    "hasuike": "https://weathernews.jp/ski/spot/34818/",     # 第三區：蓮池
    "yokoteyama": "https://weathernews.jp/ski/spot/34804/",  # 第四區：橫手山
}

TENKI_URL = "https://tenki.jp/forecast/3/23/4810/20201/10days.html"
SHIGA_LIFT_URL = "https://www.shigakogen-ski.or.jp/lift/index.php"

# 嚴格依照指定列表直接對應 1 ~ 4 區（已將西館山歸入第二區）
ZONE_RESORTS = [
    # 第一區
    ("第一區", "燒額山", "焼額山スキー場"),
    ("第一區", "奧志賀高原", "奥志賀高原スキー場"),
    # 第二區
    ("第二區", "一之瀨山神", "一の瀬山の神スキー場"),
    ("第二區", "一之瀨鑽石", "一の瀬ダイヤモンドスキー場"),
    ("第二區", "一之瀨家庭", "一の瀬ファミリースキー場"),
    ("第二區", "冷杉森林貂鼠", "タンネの森オコジョスキー場"),
    ("第二區", "高天原猛獁", "高天ヶ原マンモススキー場"),
    ("第二區", "寺小屋", "寺小屋スキー場"),
    ("第二區", "東館山", "東館山スキー場"),
    ("第二區", "西館山", "西館山スキー場"),
    ("第二區", "發哺 BUNA 平", "発哺ブナ平スキー場"),
    # 第三區
    ("第三區", "巨人 (Giant)", "ジャイアントスキー場"),
    ("第三區", "蓮池", "蓮池スキー場"),
    ("第三區", "丸池", "丸池スキー場"),
    ("第三區", "太陽谷", "サンバレースキー場"),
    # 第四區
    ("第四區", "涉峠", "渋峠スキー場"),
    ("第四區", "橫手山", "横手山スキー場"),
    ("第四區", "熊之湯", "熊の湯スキー場"),
]

# 你的 GitHub 自製天氣圖示資料夾路徑
MY_WEATHER_ICON_BASE = "https://raw.githubusercontent.com/jjsblue/shiga-images/main/weather"

# 已上傳至 weather/ 資料夾的圖片編號清單
AVAILABLE_WEATHER_CODES = {
    "140", "160", "200", "230", "240", "260",
    "300", "320", "400", "420", "430", "600", "650", "950"
}

# 相近編號對照表：把共用圖案或同系列細分編號，對應到你已上傳的圖片編號
WEATHER_CODE_ALIAS = {
    # 晴天 / 晴時多雲系列 -> 對應到 600.png (你上傳的純太陽圖示)
    "100": "600", "101": "600", "102": "140", "104": "160",
    "110": "600", "111": "600", "112": "140", "114": "140",
    "115": "160", "116": "160", "117": "160",
    "500": "600", "550": "600",

    # 陰天 / 多雲系列 -> 對應到 200.png (你上傳的雲朵圖示)
    "180": "200", "190": "200", "201": "200", "202": "240",
    "204": "260", "210": "200", "211": "200", "212": "240",
    "214": "240", "215": "260", "216": "260", "220": "200",
    "222": "240", "224": "260", "225": "260",

    # 雨天系列 -> 對應到 300.png / 320.png
    "301": "320", "302": "300", "303": "950", "308": "300",
    "311": "320", "313": "300", "314": "950", "350": "300",
    "850": "300",

    # 下雪 / 暴風雪系列 -> 對應到 400.png / 420.png / 430.png
    "401": "420", "402": "430", "403": "950", "405": "400",
    "406": "400", "407": "400", "411": "420", "413": "430",
    "414": "950", "450": "400",
}


def get_jst_forecast_slot(now_jst):
    """依 JST 時段劃分 4 天預報抓取時段：早場 / 晚場 / 離峰"""
    hour = now_jst.hour
    if 5 <= hour < 12:
        return "morning"
    if 15 <= hour <= 23:
        return "evening"
    return "offpeak"


def should_fetch_tenki_4days(existing_data, now_jst):
    """判斷是否需要重新抓取 tenki.jp（目標：每天早晚各抓一次）"""
    if not existing_data:
        return True
    forecasts = existing_data.get("forecast_4days")
    meta = existing_data.get("forecast_4days_meta") or {}
    if not isinstance(forecasts, list) or len(forecasts) == 0:
        return True

    today_str = now_jst.strftime("%Y-%m-%d")
    current_slot = get_jst_forecast_slot(now_jst)

    # 同一天且同一時段（早/晚）已抓過，直接沿用快取
    if meta.get("date") == today_str and meta.get("slot") == current_slot:
        return False
    # 離峰時段若今天已抓過至少一次，先沿用避免重複打站
    if current_slot == "offpeak" and meta.get("date") == today_str:
        return False
    return True


def translate_tenki_weather(jp_text):
    """將 tenki.jp 的日文天氣文字翻譯為繁體中文（先精準對照，再拆解複合詞）"""
    t = re.sub(r"\s+", "", str(jp_text or "")).strip()
    if not t:
        return "--"

    exact_map = {
        "晴": "晴",
        "晴れ": "晴",
        "曇": "多雲",
        "曇り": "多雲",
        "雨": "雨",
        "雪": "雪",
        "雪のち晴": "雪轉晴",
        "雪のち曇": "雪轉多雲",
        "雪のち雨": "雪轉雨",
        "曇のち晴": "多雲轉晴",
        "曇のち雪": "多雲轉雪",
        "曇のち雨": "多雲轉雨",
        "晴のち曇": "晴轉多雲",
        "晴のち雪": "晴轉雪",
        "晴のち雨": "晴轉雨",
        "雨のち曇": "雨轉多雲",
        "雨のち雪": "雨轉雪",
        "雨のち晴": "雨轉晴",
        "晴時々曇": "晴時多雲",
        "曇時々晴": "多雲時晴",
        "曇時々雪": "多雲時雪",
        "雪時々曇": "雪時多雲",
        "曇時々雨": "多雲時雨",
        "雨時々曇": "雨時多雲",
        "晴一時雨": "晴陣雨",
        "曇一時雨": "多雲陣雨",
        "曇一時雪": "多雲短暫雪",
        "雪一時曇": "雪短暫多雲",
        "晴一時雪": "晴短暫雪",
        "雨一時雪": "雨夾雪",
        "みぞれ": "雨夾雪",
        "暴風雪": "暴風雪",
    }
    if t in exact_map:
        return exact_map[t]

    # 複合詞保底轉換（注意先處理較長的詞，避免「曇」被提前替換）
    t = t.replace("時々", "時")
    t = t.replace("のち", "轉")
    t = t.replace("一時", "短暫")
    t = t.replace("晴れ", "晴")
    t = t.replace("曇り", "多雲")
    t = t.replace("曇", "多雲")
    t = t.replace("みぞれ", "雨夾雪")
    return t


def translate_jp_weekday(date_str):
    """將 01月02日(土) 轉為 1/2 (六)"""
    day_map = {"月": "一", "火": "二", "水": "三", "木": "四", "金": "五", "土": "六", "日": "日"}
    m = re.search(r"(\d{1,2})月(\d{1,2})日\s*[\(（](.)[\)）]", date_str)
    if m:
        mm = m.group(1).lstrip("0") or "0"
        dd = m.group(2).lstrip("0") or "0"
        wd = day_map.get(m.group(3), m.group(3))
        return f"{mm}/{dd} ({wd})"
    for jp, zh in day_map.items():
        date_str = date_str.replace(f"({jp})", f"({zh})").replace(f"（{jp}）", f"({zh})")
    return date_str.strip()


def parse_tenki_4days(page):
    """略過當天預報，直接抓 tenki.jp 2週間天気 後面 4 天（日期(星期)、天氣(中文)、最高/最低氣溫）"""
    forecasts = []
    try:
        page.goto(TENKI_URL, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(4000)

        visible_text = page.inner_text("body")
        lines = [line.strip() for line in visible_text.splitlines() if line.strip()]

        raw_days = []
        i = 0
        while i < len(lines) and len(raw_days) < 5:
            if re.match(r"^\d{1,2}月\d{1,2}日[\(（][月火水木金土日][\)）]$", lines[i]):
                date_raw = lines[i]
                weather_raw = lines[i + 1] if i + 1 < len(lines) else ""

                temps = []
                for j in range(i + 1, min(i + 6, len(lines))):
                    t_match = re.findall(r"[−\-+]?\d+\s*[℃°C]", lines[j])
                    temps.extend(t_match)
                    if len(temps) >= 2:
                        break

                high_raw = temps[0].replace("℃", "°C").replace("−", "-").replace(" ", "") if len(temps) >= 1 else "--°C"
                low_raw = temps[1].replace("℃", "°C").replace("−", "-").replace(" ", "") if len(temps) >= 2 else "--°C"

                raw_days.append({
                    "date": translate_jp_weekday(date_raw),
                    "weather": translate_tenki_weather(weather_raw),
                    "high": high_raw,
                    "low": low_raw,
                })
                i += 4
                continue
            i += 1

        # 略過第 0 筆（當天），只保留後面 4 天
        forecasts = raw_days[1:5]

    except Exception as e:
        print(f"抓取 tenki.jp 4天天氣預報異常: {e}")

    print(f"[tenki.jp] 後4天預報結果: {forecasts}")
    return forecasts


def map_to_my_weather_icon(telop_src, spot_key=""):
    """解析 Weathernews 的 telop 編號，支援直接命中與相近編號歸併，並印出 Log 供檢查"""
    prefix = f"[{spot_key}] " if spot_key else ""

    if not telop_src:
        print(f"{prefix}圖示對應: 未抓到 telopSrc -> default.png")
        return f"{MY_WEATHER_ICON_BASE}/default.png"

    m = re.search(r"/telop/(\d+)\.(?:png|svg|gif|jpg)", telop_src)
    if m:
        raw_code = m.group(1)
        mapped_code = WEATHER_CODE_ALIAS.get(raw_code, raw_code)

        if mapped_code in AVAILABLE_WEATHER_CODES:
            status = "直接命中" if raw_code == mapped_code else f"歸併為 {mapped_code}"
            print(f"{prefix}圖示對應: 原始編號 {raw_code} ({status}) -> {mapped_code}.png")
            return f"{MY_WEATHER_ICON_BASE}/{mapped_code}.png"
        else:
            print(f"{prefix}圖示對應: 原始編號 {raw_code} (未收錄) -> default.png")
            return f"{MY_WEATHER_ICON_BASE}/default.png"

    print(f"{prefix}圖示對應: 無法解析網址 ({telop_src}) -> default.png")
    return f"{MY_WEATHER_ICON_BASE}/default.png"


def get_wind_arrow(wind_raw):
    """直接解析 Weathernews 風向圖檔編號 (wind_X_0.png ~ wind_X_15.png) 並轉為箭頭實際指向"""
    if not wind_raw:
        return "➤"

    m_wn = re.search(r"wind_\d+_(\d{1,2})\.(?:png|svg|gif|jpg)", str(wind_raw).lower())
    if m_wn:
        idx16 = int(m_wn.group(1)) % 16
        arrows16 = [
            "↓",  # 0: N
            "↙",  # 1: NNE
            "↙",  # 2: NE
            "↙",  # 3: ENE
            "←",  # 4: E
            "↖",  # 5: ESE
            "↖",  # 6: SE
            "↖",  # 7: SSE
            "↑",  # 8: S
            "↗",  # 9: SSW
            "↗",  # 10: SW
            "↗",  # 11: WSW
            "→",  # 12: W
            "↘",  # 13: WNW
            "↘",  # 14: NW
            "↘",  # 15: NNW
        ]
        return arrows16[idx16]

    return "➤"


def parse_weathernews_spot(page, spot_key, url):
    """擷取 Weathernews 的 現在の積雪(snow) 以及逐時預報 天気/気温/風/降雪(snowfall)"""
    spot_data = {
        "icon": "⛅",
        "temp": "--°C",
        "wind": "-- m/s",
        "snow": "-- cm",      # 現在の積雪
        "snowfall": "-- cm",  # 預報降雪
    }
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(4000)

        media_info = page.evaluate("""() => {
            const isVisible = (el) => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = window.getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
            };

            const headings = Array.from(document.querySelectorAll('h2, h3, div, p')).filter(isVisible);
            const titleEl = headings.find(el => el.textContent.trim() === 'スキー場の天気');
            const container = titleEl ? titleEl.parentElement : document.body;

            const leaves = Array.from(container.querySelectorAll('*')).filter(el => el.children.length === 0 && isVisible(el));
            const weatherLabel = leaves.find(el => el.textContent.trim() === '天気');
            const minLeft = weatherLabel ? weatherLabel.getBoundingClientRect().right : 0;

            const telopImgs = Array.from(container.querySelectorAll('img[src*="/telop/"]')).filter(img => {
                return isVisible(img) && img.getBoundingClientRect().left >= minLeft;
            });
            telopImgs.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);

            const windImgs = Array.from(container.querySelectorAll('img[src*="wind"]')).filter(img => {
                return isVisible(img) && img.getBoundingClientRect().left >= minLeft;
            });
            windImgs.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);

            return {
                telopSrc: telopImgs.length > 0 ? telopImgs[0].src : '',
                windSrc: windImgs.length > 0 ? windImgs[0].src : ''
            };
        }""")

        if media_info and media_info.get("telopSrc"):
            spot_data["icon"] = map_to_my_weather_icon(media_info["telopSrc"], spot_key)
        else:
            print(f"[{spot_key}] 圖示對應: 畫面上無可見 telop 圖片 -> default.png")
            spot_data["icon"] = f"{MY_WEATHER_ICON_BASE}/default.png"

        visible_text = page.inner_text("body")
        lines = [line.strip() for line in visible_text.splitlines() if line.strip()]

        for i in range(len(lines) - 1):
            if lines[i] == "現在の積雪":
                raw_depth = lines[i + 1].strip()
                if re.match(r"^\d+(?:\.\d+)?$", raw_depth):
                    spot_data["snow"] = f"{raw_depth} cm"
                else:
                    spot_data["snow"] = "-- cm"
                break

        start_idx = -1
        for i in range(len(lines) - 1):
            if lines[i] == "降雪" and lines[i + 1] == "cm":
                start_idx = i + 2
                break

        if start_idx != -1 and start_idx + 4 < len(lines):
            curr = start_idx
            if "日(" in lines[curr] or "日（" in lines[curr]:
                curr += 1

            if curr + 3 < len(lines):
                temp_val = lines[curr + 1].replace("−", "-")
                wind_val = lines[curr + 2]
                snowfall_val = lines[curr + 3]

                if re.match(r"^[\-+]?\d+(?:\.\d+)?$", temp_val):
                    spot_data["temp"] = f"{temp_val}°C"
                if re.match(r"^\d+(?:\.\d+)?$", wind_val):
                    arrow = get_wind_arrow(media_info.get("windSrc", "") if media_info else "")
                    spot_data["wind"] = f"{arrow} {wind_val} m/s"
                if re.match(r"^\d+(?:\.\d+)?$", snowfall_val):
                    spot_data["snowfall"] = f"{snowfall_val} cm"

    except Exception as e:
        print(f"抓取 {spot_key} ({url}) 異常: {e}")

    print(f"[{spot_key}] 天氣結果: {spot_data}")
    return spot_data


def parse_shiga_lifts_and_night(page):
    """原版逐行掃描邏輯：依指定雪場全名對照表，逐行歸類 1~4 區纜車與夜滑狀態"""
    night_ski = ["無"]
    lift_status = {
        "第一區": [],
        "第二區": [],
        "第三區": [],
        "第四區": [],
    }

    try:
        page.goto(SHIGA_LIFT_URL, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(5000)

        visible_text = page.inner_text("body")
        lines = [line.strip() for line in visible_text.splitlines() if line.strip()]

        current_zone = None
        current_resort = None
        open_night_spots = []

        for idx, line in enumerate(lines):
            for z_name, r_name, jp_full_name in ZONE_RESORTS:
                if jp_full_name in line:
                    current_zone = z_name
                    current_resort = r_name
                    break

            if not current_zone or not current_resort:
                continue

            if "ナイター" in line and any(ok in line for ok in ["運行中", "営業中", "○"]):
                if not any(no in line for no in ["営業なし", "運休", "休止"]):
                    if current_resort not in open_night_spots:
                        open_night_spots.append(current_resort)

            window_text = " ".join(lines[idx : min(idx + 3, len(lines))])

            is_lift_line = bool(re.match(r"^\d{1,2}\s+\S+", line)) or any(
                k in line for k in ["リフト", "ゴンドラ", "スカイ", "ペア", "トリプル", "クワッド", "ロマンス", "高速", "第1", "第2", "第3", "第4", "第5"]
            )

            if is_lift_line and len(line) <= 50 and any(
                st in window_text for st in ["運行中", "運休中", "見合わせ", "準備中"]
            ):
                clean_name = re.sub(r"^\d{1,2}\s+", "", line)
                clean_name = re.split(r"\s+[A-Za-z○×△]", clean_name)[0].strip()

                if len(clean_name) >= 2 and not any(
                    bad in clean_name for bad in ["運行", "運休", "見合わせ", "準備中", "最終更新", "天気", "気温", "積雪", "スキー場"]
                ):
                    if "運行中" in window_text:
                        status_zh = "運行中"
                    elif "見合わせ" in window_text or "準備中" in window_text:
                        status_zh = "天候暫停"
                    else:
                        status_zh = "運行休止"

                    entry = {
                        "resort": current_resort,
                        "lift": clean_name,
                        "status": status_zh,
                    }
                    if entry not in lift_status[current_zone]:
                        lift_status[current_zone].append(entry)

        if open_night_spots:
            night_ski = open_night_spots

    except Exception as e:
        print(f"抓取志賀高原纜車官網異常: {e}")

    total_lifts = sum(len(v) for v in lift_status.values())
    print(f"纜車掃描完成，總共抓到 {total_lifts} 條纜車資訊！")
    for z, items in lift_status.items():
        print(f"  {z}: {len(items)} 條")

    return night_ski, lift_status


def main():
    JST = timezone(timedelta(hours=9))
    now_jst = datetime.now(JST)
    now_str = now_jst.strftime("%Y-%m-%d %H:%M JST")

    existing_data = {}
    if os.path.exists("ski_weather.json"):
        try:
            with open("ski_weather.json", "r", encoding="utf-8") as f:
                existing_data = json.load(f)
        except Exception:
            existing_data = {}

    result = {
        "last_checked": now_str,
        "night_ski": ["無"],
        "yakebitai": {"icon": "⛅", "temp": "--°C", "wind": "-- m/s", "snow": "-- cm", "snowfall": "-- cm"},
        "ichinose": {"icon": "⛅", "temp": "--°C", "wind": "-- m/s", "snow": "-- cm", "snowfall": "-- cm"},
        "hasuike": {"icon": "⛅", "temp": "--°C", "wind": "-- m/s", "snow": "-- cm", "snowfall": "-- cm"},
        "yokoteyama": {"icon": "⛅", "temp": "--°C", "wind": "-- m/s", "snow": "-- cm", "snowfall": "-- cm"},
        "lift_status": {
            "第一區": [],
            "第二區": [],
            "第三區": [],
            "第四區": [],
        },
        "forecast_4days": existing_data.get("forecast_4days", []),
        "forecast_4days_meta": existing_data.get("forecast_4days_meta", {}),
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            )
        )

        for spot_key, url in WEATHERNEWS_SPOTS.items():
            result[spot_key] = parse_weathernews_spot(page, spot_key, url)

        night_ski, lift_status = parse_shiga_lifts_and_night(page)
        result["night_ski"] = night_ski
        result["lift_status"] = lift_status

        if should_fetch_tenki_4days(existing_data, now_jst):
            fetched_4days = parse_tenki_4days(page)
            if fetched_4days:
                result["forecast_4days"] = fetched_4days
                result["forecast_4days_meta"] = {
                    "date": now_jst.strftime("%Y-%m-%d"),
                    "slot": get_jst_forecast_slot(now_jst),
                    "updated_at": now_str,
                }
        else:
            print(
                f"[tenki.jp] 當日時段 ({result['forecast_4days_meta'].get('slot')}) 已抓過，沿用快取"
            )

        browser.close()

    with open("ski_weather.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())


if __name__ == "__main__":
    main()
