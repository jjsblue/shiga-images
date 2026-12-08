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

SHIGA_LIFT_URL = "https://www.shigakogen-ski.or.jp/lift/index.php"

# 嚴格依照指定列表直接對應 1 ~ 4 區
ZONE_RESORTS = [
    # 第一區
    ("第一區", "燒額山", "焼額山スキー場"),
    ("第一區", "奧志賀高原", "奥志賀高原スキー場"),
    # 第二區（已將西館山移入第二區）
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


def get_wind_arrow(wind_raw):
    """直接解析 Weathernews 風向圖檔編號 (wind_X_0.png ~ wind_X_15.png) 並轉為箭頭實際指向"""
    if not wind_raw:
        return "➤"

    raw_lower = str(wind_raw).lower()

    # 解析 wind_0_13.png 結尾的 0~15 氣象風向編號 (0=北風↓, 4=東風←, 8=南風↑, 12=西風→)
    m_wn = re.search(r"wind_\d+_(\d{1,2})\.(?:png|svg|gif|jpg)", raw_lower)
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
    """直接從畫面可見 DOM 擷取「現在の積雪」以及預報表第一欄的 天気/気温/風/降雪"""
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

        scraped = page.evaluate("""() => {
            const isVisible = (el) => {
                if (!el) return false;
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
            };

            const allLeaves = Array.from(document.querySelectorAll('*'))
                .filter(el => el.children.length === 0 && isVisible(el));

            // 1. 擷取畫面上方的「現在の積雪」
            let currentSnow = '';
            const snowTitle = allLeaves.find(el => el.textContent.trim() === '現在の積雪');
            if (snowTitle && snowTitle.parentElement) {
                const parentText = snowTitle.parentElement.innerText || '';
                const m = parentText.match(/現在の積雪\\s*(\\d+(?:\\.\\d+)?)/);
                if (m) currentSnow = m[1];
            }

            // 2. 鎖定「スキー場の天気」區塊內的可見預報表
            const titleEl = allLeaves.find(el => el.textContent.trim() === 'スキー場の天気');
            const container = titleEl ? titleEl.parentElement : document.body;
            const leaves = Array.from(container.querySelectorAll('*'))
                .filter(el => el.children.length === 0 && isVisible(el));

            // 依左側標題列（天気、気温、風、降雪）的垂直 Y 座標，抓取同一水平列最左側的第一格可見元素
            const findRowFirstElements = (labelText) => {
                const label = leaves.find(el => el.textContent.trim() === labelText);
                if (!label) return [];
                const lRect = label.getBoundingClientRect();
                const midY = lRect.top + lRect.height / 2;

                let rowBox = label.parentElement;
                for (let i = 0; i < 4 && rowBox; i++) {
                    if (rowBox.getBoundingClientRect().width > 200) break;
                    rowBox = rowBox.parentElement;
                }
                if (!rowBox) return [];

                const candidates = Array.from(rowBox.querySelectorAll('*')).filter(el => {
                    if (!isVisible(el)) return false;
                    const r = el.getBoundingClientRect();
                    const cy = r.top + r.height / 2;
                    return r.left > lRect.right + 4 && Math.abs(cy - midY) <= 18;
                });

                candidates.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
                return candidates;
            };

            // 取得「天気」第一格背景色與圖示
            let weatherBg = '';
            let weatherImg = '';
            const weatherEls = findRowFirstElements('天気');
            for (const el of weatherEls) {
                const bg = window.getComputedStyle(el).backgroundColor;
                if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'rgb(255, 255, 255)' && bg !== 'rgb(245, 245, 245)' && bg !== 'rgb(240, 240, 240)') {
                    weatherBg = bg;
                    const img = el.tagName === 'IMG' ? el : el.querySelector('img');
                    if (img) weatherImg = (img.src || '') + ' ' + (img.alt || '');
                    break;
                }
            }

            // 取得「気温」第一格數值
            let tempText = '';
            const tempEls = findRowFirstElements('気温');
            for (const el of tempEls) {
                const t = el.textContent.trim().replace('−', '-');
                if (/^[\\-+]?\\d+(?:\\.\\d+)?$/.test(t)) {
                    tempText = t;
                    break;
                }
            }

            // 取得「風」第一格風速數字與風向圖檔
            let windSpeed = '';
            let windImgSrc = '';
            const windEls = findRowFirstElements('風');
            for (const el of windEls) {
                const t = el.textContent.trim();
                if (!windSpeed && /^\\d+(?:\\.\\d+)?$/.test(t)) {
                    windSpeed = t;
                }
                const img = el.tagName === 'IMG' ? el : el.querySelector('img');
                if (!windImgSrc && img && (img.src || '').includes('wind')) {
                    windImgSrc = img.src;
                }
                if (windSpeed && windImgSrc) break;
            }

            // 取得「降雪」第一格數值
            let snowfallText = '';
            const snowEls = findRowFirstElements('降雪');
            for (const el of snowEls) {
                const t = el.textContent.trim();
                if (/^\\d+(?:\\.\\d+)?$/.test(t)) {
                    snowfallText = t;
                    break;
                }
            }

            return {
                currentSnow,
                weatherBg,
                weatherImg,
                tempText,
                windSpeed,
                windImgSrc,
                snowfallText
            };
        }""")

        print(f"[{spot_key}] DOM 原始擷取: {scraped}")

        if scraped.get("currentSnow"):
            spot_data["snow"] = f"{scraped['currentSnow']} cm"

        if scraped.get("tempText"):
            spot_data["temp"] = f"{scraped['tempText']}°C"

        if scraped.get("windSpeed"):
            arrow = get_wind_arrow(scraped.get("windImgSrc", ""))
            spot_data["wind"] = f"{arrow} {scraped['windSpeed']} m/s"

        snowfall_num = 0.0
        if scraped.get("snowfallText"):
            spot_data["snowfall"] = f"{scraped['snowfallText']} cm"
            snowfall_num = float(scraped["snowfallText"])

        # 優先依據「天気」第一格方塊背景色判定圖示 (橘=晴、淺藍=雪、深藍=雨、灰=陰)
        icon_found = ""
        bg = scraped.get("weatherBg", "")
        w_img = scraped.get("weatherImg", "").lower()

        if bg:
            m_rgb = re.search(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", bg)
            if m_rgb:
                r, g, b = int(m_rgb.group(1)), int(m_rgb.group(2)), int(m_rgb.group(3))
                if r > 200 and g > 80 and b < 90:
                    icon_found = "☀️"
                elif b > 180 and r >= 95 and g >= 145:
                    icon_found = "❄️"
                elif b > 180 and r < 95:
                    icon_found = "🌧️"
                elif abs(r - g) < 25 and abs(g - b) < 25 and 90 < r < 220:
                    icon_found = "☁️"

        if not icon_found and w_img:
            if any(k in w_img for k in ["晴", "sun", "clear", "/100", "_100", "101"]):
                icon_found = "☀️"
            elif any(k in w_img for k in ["雪", "snow", "/400", "_400", "401", "402"]):
                icon_found = "❄️"
            elif any(k in w_img for k in ["曇", "cloud", "/200", "_200", "201"]):
                icon_found = "☁️"
            elif any(k in w_img for k in ["雨", "rain", "/300", "_300"]):
                icon_found = "🌧️"

        if icon_found:
            spot_data["icon"] = icon_found
        elif snowfall_num > 0:
            spot_data["icon"] = "❄️"
        else:
            spot_data["icon"] = "⛅"

    except Exception as e:
        print(f"抓取 {spot_key} ({url}) 異常: {e}")

    print(f"[{spot_key}] 天氣結果: {spot_data}")
    return spot_data


def parse_shiga_lifts_and_night(page):
    """直接依指定雪場全名對照表，逐行歸類 1~4 區纜車與夜滑狀態"""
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
    now_str = datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")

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

        browser.close()

    with open("ski_weather.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())


if __name__ == "__main__":
    main()
