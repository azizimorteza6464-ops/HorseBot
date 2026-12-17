import os
import re
import sys
import json
import time
import asyncio
import itertools
import html
import zipfile
import copy
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ForceReply
from telegram.ext import (
    ApplicationBuilder as AB, ContextTypes as C,
    CommandHandler as CH, CallbackQueryHandler,
    MessageHandler, filters
)
from playwright.async_api import async_playwright as ap


# ======================== تنظیمات ========================

T = os.environ.get("BOT_TOKEN")
A = os.environ.get("USER_TOKEN")
D = os.environ.get("USER_DEVICE_ID")
U = os.environ.get("USER_UDI")
G = os.environ.get("GH_PAT")
R = os.environ.get("GITHUB_REPOSITORY")

MY_ID = "184149177"
CARD_NUMBER = "6219-8618-0229-0089"
CARD_HOLDER = "مرتضی عزیزی"
SUB_PRICE = "250,000"
REF_REWARD_DAYS = 3
TRIAL_DAYS = 1

SITE_URL = "https://mosharekat.asbdavani.app/"

RACE_DATA_CACHE = None
RACE_DATA_CACHE_AT = 0.0
RACE_DATA_CACHE_DAY = ""
RACE_DATA_CACHE_TTL = 90
API_BASE = "https://api-mosharekat.asbdavani.app/api/v1"
CACHE_TTL = 45
COOLDOWN = 60
_last_call = {}
AR_CACHE = {}
SITE_WEATHER_CACHE = None
CURRENT_RACE_DAY = ""
CURRENT_TRACK = ""
RUN_SECONDS = int(os.environ.get("RUN_SECONDS", "17400"))

RANK_POINTS = {"1": 10, "2": 6, "3": 3, "4": 1, "5": 0.5}
JOCKEY_TIERS = {
    "S": ["رحمانی", "قهرمانی", "نوروزی"],
    "A": ["وحدانی", "مرادی", "صوفیان", "خواجوی"],
    "B": ["آقاجانی", "حیدری", "نصیری", "مسعودی"],
    "C": ["احمدی", "رضایی"],
}
JOCKEY_POINTS = {"S": 10, "A": 7, "B": 4, "C": 2}


# ======================== ابزارهای عمومی ========================

def clean_text(value):
    value = str(value or "").replace("\u200c", " ").replace("\xa0", " ")
    return re.sub(r"\s+", " ", value).strip()


def safe_float(value):
    if value is None:
        return None
    s = normalize_digits(value).replace("٬", "").replace("٫", ".").replace(",", ".")
    m = re.search(r"\d+(?:\.\d+)?", s)
    try:
        return float(m.group()) if m else None
    except Exception:
        return None


def safe_int(value):
    n = safe_float(value)
    return int(n) if n is not None else None


def safe_bool(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return clean_text(value).lower() in {
        "1", "true", "yes", "y", "بله", "آری", "scratched",
        "withdrawn", "non_runner", "non-runner",
    }


PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_digits(value):
    return str("" if value is None else value).translate(PERSIAN_DIGITS)


def parse_form_ranks(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        raw = [safe_int(x) for x in value]
    else:
        text = normalize_digits(value).replace("−", "-").replace("–", "-")
        raw = [safe_int(x) for x in re.findall(r"(?<![A-Za-z])\d+", text)]
    return [x for x in raw if x is not None and 1 <= x <= 30][:10]


def _mean(values, default=None):
    vals = [float(x) for x in values if x is not None]
    return sum(vals) / len(vals) if vals else default


def _safe_name(value):
    return clean_text(value).translate(str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک"}))


def _split_safe(text, max_len=3500):
    if len(text) <= max_len:
        return [text]
    chunks, current = [], ""
    for line in text.split("\n"):
        if len(current) + len(line) + 1 > max_len:
            if current:
                chunks.append(current)
            current = line
        else:
            current = current + "\n" + line if current else line
    if current:
        chunks.append(current)
    return chunks


async def send_long_message(c, chat_id, text, max_len=3500):
    for part in _split_safe(text, max_len):
        try:
            await c.bot.send_message(chat_id, part, parse_mode="HTML")
        except Exception:
            plain = html.unescape(re.sub(r"<[^>]*>", "", part))
            await c.bot.send_message(chat_id, plain)
        await asyncio.sleep(0.15)


# ======================== GitHub Variables ========================

async def bot_is_enabled():
    return (await get_github_var("AUTO_UPDATE", "true")).strip().lower() != "false"


async def get_github_var(var_name, default_val=""):
    if not R or not G:
        return default_val
    try:
        url = f"https://api.github.com/repos/{R}/actions/variables/{var_name}"
        headers = {
            "Authorization": f"Bearer {G}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with httpx.AsyncClient(timeout=20) as client:
            res = await client.get(url, headers=headers)
            if res.status_code == 200:
                return res.json().get("value", default_val)
    except Exception as e:
        print("get_github_var:", e)
    return default_val


async def set_github_var(var_name, val):
    if not R or not G:
        return False
    url = f"https://api.github.com/repos/{R}/actions/variables/{var_name}"
    headers = {
        "Authorization": f"Bearer {G}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            old = await client.get(url, headers=headers)
            if old.status_code == 404:
                res = await client.post(
                    f"https://api.github.com/repos/{R}/actions/variables",
                    headers=headers,
                    json={"name": var_name, "value": str(val)},
                )
                return res.status_code in (201, 204)
            if old.status_code != 200:
                print("GitHub read error:", old.status_code, old.text[:300])
                return False
            res = await client.patch(
                url, headers=headers,
                json={"name": var_name, "value": str(val)},
            )
            return res.status_code in (200, 204)
    except Exception as e:
        print("set_github_var:", e)
        return False


async def get_allowed_users_dict():
    raw = await get_github_var("ALLOWED_USERS", "{}")
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        result = {}
        if raw and ("," in raw or raw.strip().isdigit()):
            exp = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
            for uid in raw.split(","):
                if uid.strip():
                    result[uid.strip()] = exp
        return result


async def is_premium(chat_id):
    if str(chat_id) == MY_ID:
        return True
    users = await get_allowed_users_dict()
    exp = users.get(str(chat_id))
    if not exp:
        return False
    try:
        return datetime.now() <= datetime.strptime(exp, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return False


async def add_vip_days(target_id, days):
    users = await get_allowed_users_dict()
    now = datetime.now()
    try:
        current = datetime.strptime(users.get(str(target_id), ""), "%Y-%m-%d %H:%M:%S")
        if current < now:
            current = now
    except Exception:
        current = now
    expiry = (current + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    users[str(target_id)] = expiry
    await set_github_var("ALLOWED_USERS", json.dumps(users, ensure_ascii=False))
    return expiry


async def get_referrals():
    try:
        result = json.loads(await get_github_var("REFERRALS", "{}"))
        return result if isinstance(result, dict) else {}
    except Exception:
        return {}


# ======================== هوا و مدل آماری ========================

async def get_weather():
    global SITE_WEATHER_CACHE
    if SITE_WEATHER_CACHE:
        return SITE_WEATHER_CACHE
    try:
        url = (
            "https://api.open-meteo.com/v1/forecast"
            "?latitude=37.25&longitude=55.16"
            "&current=temperature_2m,wind_speed_10m"
            "&timezone=auto"
        )
        async with httpx.AsyncClient(timeout=18) as client:
            res = await client.get(url)
            res.raise_for_status()
            current = res.json().get("current", {})
        temp = current.get("temperature_2m")
        wind = current.get("wind_speed_10m")
        if temp is not None and wind is not None:
            return f"🌡 دما: {temp}°C | 💨 باد: {wind} km/h"
    except Exception as e:
        print("weather fallback failed:", repr(e))
    return "🌤 وضعیت هوا: اطلاعات تازه از سرویس هواشناسی دریافت نشد."


def extract_site_weather(body_text):
    text = clean_text(body_text)
    temp = re.search(r"(?:دما|temperature|temp)\s*[:：]?\s*(-?\d+(?:[.,]\d+)?)\s*°?\s*C", text, re.I)
    wind = re.search(r"(?:باد|wind)\s*[:：]?\s*(\d+(?:[.,]\d+)?)\s*(?:km\s*/\s*h|kmh|کیلومتر\s*/?\s*ساعت)", text, re.I)
    if temp and wind:
        t = temp.group(1).replace(",", ".")
        w = wind.group(1).replace(",", ".")
        return f"🌡 دما: {t}°C | 💨 باد: {w} km/h"
    return None


def decayed_form(perf_str, decay=0.82):
    ranks = parse_form_ranks(perf_str)
    if not ranks:
        return 0.0
    points = {1: 10, 2: 7, 3: 5, 4: 4, 5: 3, 6: 2, 7: 1.5, 8: 1, 9: 0.5}
    weighted = sum(points.get(rank, 0) * (decay ** i) for i, rank in enumerate(ranks))
    maximum = sum(10 * (decay ** i) for i in range(len(ranks)))
    return weighted / maximum if maximum else 0.0


def form_trend_label(value):
    ranks = parse_form_ranks(value)
    if len(ranks) < 4:
        return "داده کافی نیست"
    split = max(2, len(ranks) // 2)
    recent = _mean(ranks[:split])
    older = _mean(ranks[split:])
    if recent is None or older is None:
        return "داده کافی نیست"
    delta = recent - older
    if delta <= -0.75:
        return "رو به بهبود"
    if delta >= 0.75:
        return "رو به افت"
    return "نسبتاً باثبات"


def jockey_score(name):
    name = clean_text(name)
    if name in ("", "نامشخص", "ناموجود", "None"):
        return 0
    for tier, names in JOCKEY_TIERS.items():
        if any(x in name for x in names):
            return JOCKEY_POINTS[tier]
    return 0


def get_confidence_level(horses):
    if not horses:
        return "⚠️ پایین"
    coverage = _mean([h.get("data_coverage", 0) for h in horses], 0) or 0
    top = horses[0]
    second = horses[1] if len(horses) > 1 else top
    gap = top.get("model_prob", 0) - second.get("model_prob", 0)
    if coverage >= 0.75 and gap >= 8:
        return "🔥 بالا"
    if coverage >= 0.45 and gap >= 4:
        return "⚖️ متوسط"
    return "⚠️ پایین"


def power_probs(scores, power=1.8):
    if not scores:
        return []
    values = [max(0.0001, float(x)) for x in scores]
    powered = [x ** power for x in values]
    total = sum(powered)
    return [x / total for x in powered] if total else [1 / len(values)] * len(values)


def quinella_prob(probs, i, j):
    pi, pj = probs[i], probs[j]
    if pi <= 0 or pj <= 0 or pi >= 1 or pj >= 1:
        return 0.0
    a = pi * pj / max(1e-9, 1 - pi)
    b = pj * pi / max(1e-9, 1 - pj)
    return min(1.0, a + b)


def place_probability(probs, index, places=3):
    if not probs or index >= len(probs):
        return 0.0
    p = probs[index]
    if p <= 0:
        return 0.0
    n = len(probs)
    result = p
    if places >= 2:
        for j in range(n):
            if j == index:
                continue
            pj = probs[j]
            if pj < 1:
                result += pj * p / max(1e-9, 1 - pj)
    if places >= 3:
        for j in range(n):
            if j == index:
                continue
            pj = probs[j]
            for k in range(n):
                if k in (index, j):
                    continue
                pk = probs[k]
                den = 1 - pj - pk
                if den > 1e-9:
                    result += pj * pk / max(1e-9, 1 - pj) * p / den
    return min(1.0, result)


# ======================== مرورگر و استخراج جدول ========================

def is_login_page(page_url, body_text):
    """تشخیص دقیق‌تر صفحه ورود؛ از مثبت کاذب منوی سایت جلوگیری می‌کند."""
    url = (page_url or "").lower()
    text = clean_text(body_text).lower()
    if re.search(r"/(?:login|signin|sign-in|auth/login|register|signup)(?:[/?#]|$)", url):
        return True
    strong_phrases = (
        "ورود به حساب کاربری",
        "لطفا وارد حساب",
        "لطفاً وارد حساب",
        "sign in to your account",
        "login to your account",
        "رمز عبور خود را وارد کنید",
        "شماره موبایل خود را وارد کنید",
    )
    has_form_word = any(w in text for w in ("رمز عبور", "password", "کد تایید", "verification code"))
    return any(phrase in text for phrase in strong_phrases) and has_form_word


async def prepare_page(pg):
    await pg.wait_for_timeout(2500)
    try:
        await pg.keyboard.press("Escape")
    except Exception:
        pass


async def make_browser_context(p):
    browser = await p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
    )
    context = await browser.new_context(
        viewport={"width": 1440, "height": 1000},
        locale="fa-IR",
    )
    cookies = []
    for name, value in (
        ("auth_token", A), ("device_id", D), ("_udi", U)
    ):
        if value:
            cookies.append({
                "name": name, "value": value,
                "domain": ".asbdavani.app", "path": "/",
            })
    if cookies:
        await context.add_cookies(cookies)
    return browser, context


async def extract_race_columns(pg):
    result = await pg.evaluate("""
    () => {
        const root = document.querySelector(
            'main div.flex.items-start.user-select-none'
        );
        if (!root) return {error: 'race container not found', rounds: []};

        const output = [];
        const children = Array.from(root.children);

        for (const col of children) {
            const headerEl = col.querySelector(':scope > div:first-child');
            const header = (headerEl?.innerText || '').trim();
            const m = header.match(/^R\\s*(\\d+)$/i);
            if (!m) continue;

            const round = Number(m[1]);
            const btns = Array.from(col.querySelectorAll(':scope > button'));
            const horses = [];

            btns.forEach((btn, idx) => {
                const name = (btn.innerText || '').trim()
                    .replace(/\\s+/g, ' ');
                if (!name) return;

                const attrs = [
                    btn.getAttribute('data-number'),
                    btn.getAttribute('data-horse-number'),
                    btn.getAttribute('aria-label'),
                    btn.getAttribute('title')
                ].filter(Boolean).join(' ');
                const nm = attrs.match(/(?:اسب|horse|شماره)?\\s*#?\\s*(\\d{1,2})\\b/i);

                horses.push({
                    num: nm ? Number(nm[1]) : idx + 1,
                    name: name,
                    row: idx
                });
            });

            if (horses.length) output.push({round, horses});
        }

        output.sort((a,b) => a.round-b.round);
        return {rounds: output};
    }
    """)
    if result.get("error"):
        raise ValueError(result["error"])
    return result.get("rounds", [])


async def extract_selected_horse_details(pg, round_no):
    return await pg.evaluate("""(roundNo) => {
        const root = document.querySelector(
            'main div.flex.items-start.user-select-none'
        );
        if (!root) return [];
        const cols = Array.from(root.children);
        const col = cols.find(el => {
            const h = el.querySelector(':scope > div:first-child');
            return (h?.innerText || '').trim().toUpperCase() === 'R' + roundNo;
        });
        if (!col) return [];

        return Array.from(col.querySelectorAll(':scope > button')).map((btn, i) => {
            const text = (btn.innerText || '').trim();
            const all = (btn.outerHTML || '') + ' ' + text;
            const weightMatch = all.match(/(\\d+(?:\\.\\d+)?)\\s*kg/i);
            const iorMatch = all.match(/(?:IOR|ضریب|امتیاز)\\s*[:：]?\\s*(\\d+(?:\\.\\d+)?)/i);
            const perfMatch = all.match(/\\b([1-5](?:\\s*-\\s*[1-5]){1,8})\\b/);
            return {
                row: i,
                weight: weightMatch ? Number(weightMatch[1]) : null,
                ior: iorMatch ? Number(iorMatch[1]) : null,
                perf: perfMatch ? perfMatch[1].replace(/\\s/g, '') : null
            };
        });
    }""", round_no)


async def get_all_races(pg):
    await prepare_page(pg)
    rounds = await extract_race_columns(pg)
    if not rounds:
        body = clean_text(await pg.locator("body").inner_text())
        if is_login_page(pg.url, body):
            raise PermissionError("صفحه ورود نمایش داده شد؛ نشست سایت احتمالاً معتبر نیست.")
        raise ValueError("جدول دورهای مسابقه در صفحه پیدا نشد.")

    all_data = {}
    for race in rounds:
        detail_rows = await extract_selected_horse_details(pg, race["round"])
        detail_by_row = {x["row"]: x for x in detail_rows}
        horses = []
        for horse in race["horses"]:
            d = detail_by_row.get(horse["row"], {})
            horses.append({
                "num": horse["num"],
                "n": clean_text(horse["name"]),
                "weight": d.get("weight"),
                "ior": d.get("ior"),
                "perf": d.get("perf") or "ناموجود",
                "j": "نامشخص",
                "pishbar_odd": None,
                "miyanbar_odd": None,
                "paybar_odd": None,
                "survey_percent": None,
                "scratched": False,
            })
        all_data[race["round"]] = horses
    return all_data


def _balanced_json_array(text, start):
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
    return None


def _balanced_json_object(text, start):
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
    return None


def _horse_row_from_entry(entry, race=None, week=None):
    h = entry.get("horse") or {}
    if not isinstance(h, dict):
        h = {}
    horse_id = clean_text(h.get("id") or "")
    name = clean_text(h.get("name") or entry.get("horse_name") or "")
    if not horse_id and not name:
        return None
    ranks = parse_form_ranks(h.get("lastRanks"))
    owner_obj = h.get("owner") if isinstance(h.get("owner"), dict) else {}
    coach_obj = entry.get("coach") if isinstance(entry.get("coach"), dict) else {}
    rider_obj = entry.get("rider")
    rider = (rider_obj.get("name") or rider_obj.get("fullName")) if isinstance(rider_obj, dict) else (rider_obj if isinstance(rider_obj, str) else None)
    last_date = h.get("lastRaceDate")
    days_since = None
    if last_date:
        try:
            days_since = max(0, (datetime.now().date() - datetime.fromisoformat(str(last_date).replace("Z", "+00:00")).date()).days)
        except Exception:
            pass
    race = race or {}
    week = week or {}
    extra = race.get("extra") if isinstance(race.get("extra"), dict) else {}
    plan = race.get("plan") if isinstance(race.get("plan"), dict) else {}
    condition = plan.get("condition") if isinstance(plan.get("condition"), dict) else {}
    prizes = race.get("prize") if isinstance(race.get("prize"), dict) else {}
    prize_rows = prizes.get("prizes") if isinstance(prizes.get("prizes"), list) else []
    prize_by_rank = {safe_int(x.get("rank")): safe_float(x.get("prize")) for x in prize_rows if isinstance(x, dict)}
    start_at = extra.get("start")
    start_text = ""
    if start_at:
        try:
            start_text = datetime.fromisoformat(str(start_at).replace("Z", "+00:00")).strftime("%H:%M")
        except Exception:
            start_text = clean_text(start_at)
    return {
        "horse_id": horse_id or None,
        "entry_id": entry.get("id"),
        "name": name,
        "number": safe_int(entry.get("number")),
        "weight": safe_float(entry.get("weight")),
        "ior": safe_float(entry.get("entranceRating")),
        "perf": "-".join(str(x) for x in ranks) if ranks else None,
        "last_ranks": ranks,
        "last_race_date": last_date,
        "days_since_last": days_since,
        "p1": safe_int(h.get("p1")),
        "p2": safe_int(h.get("p2")),
        "p3": safe_int(h.get("p3")),
        "starts": safe_int(h.get("starts")),
        "owner": clean_text(entry.get("owner") or owner_obj.get("name")),
        "coach": clean_text(coach_obj.get("name") or entry.get("coach_name")),
        "jockey": clean_text(rider),
        "father": clean_text((h.get("father") or {}).get("name") if isinstance(h.get("father"), dict) else ""),
        "mother": clean_text((h.get("mother") or {}).get("name") if isinstance(h.get("mother"), dict) else ""),
        "sex": clean_text(h.get("sex")),
        "birthdate": h.get("birthdate"),
        "race_round": safe_int(race.get("round")),
        "race_class": clean_text(race.get("name")),
        "race_plan": clean_text(plan.get("name")),
        "race_condition": clean_text(condition.get("name")),
        "race_distance": safe_int(plan.get("distance")),
        "race_start": start_text,
        "race_temperature": safe_float(extra.get("temperature")),
        "race_wcode": extra.get("wcode"),
        "race_week": clean_text(week.get("name")),
        "race_date": week.get("date"),
        "race_blood": clean_text(plan.get("blood")),
        "race_age_class": clean_text(plan.get("age")),
        "race_prize_1": prize_by_rank.get(1),
        "race_prize_2": prize_by_rank.get(2),
        "race_prize_3": prize_by_rank.get(3),
        "source": "racecards_weekinfo",
    }


def _extract_racecard_flight_rows(page_html):
    rows = []
    seen = set()
    pattern = r'self\.__next_f\.push\(\[1,("(?:\\.|[^"\\])*")\]\)'
    global CURRENT_RACE_DAY
    for match in re.finditer(pattern, page_html):
        try:
            flight_text = json.loads(match.group(1))
        except Exception:
            continue
        week_marker = re.search(r'"_weekInfo"\s*:\s*\{', flight_text)
        if week_marker:
            raw_week = _balanced_json_object(flight_text, week_marker.end() - 1)
            if raw_week:
                try:
                    week = json.loads(raw_week)
                except Exception:
                    week = {}
                if isinstance(week, dict):
                    CURRENT_RACE_DAY = clean_text(week.get("name") or CURRENT_RACE_DAY)
                    for race in week.get("races", []) or []:
                        if not isinstance(race, dict):
                            continue
                        for entry in race.get("raceHorses", []) or []:
                            if not isinstance(entry, dict):
                                continue
                            row = _horse_row_from_entry(entry, race, week)
                            if not row:
                                continue
                            identity = row.get("horse_id") or normalize_horse_name(row.get("name"))
                            if identity not in seen:
                                seen.add(identity)
                                rows.append(row)
                    if rows:
                        return rows
        for marker in re.finditer(r'"raceHorses"\s*:\s*\[', flight_text):
            raw_array = _balanced_json_array(flight_text, marker.end() - 1)
            if not raw_array:
                continue
            try:
                entries = json.loads(raw_array)
            except Exception:
                continue
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                row = _horse_row_from_entry(entry)
                if not row:
                    continue
                identity = row.get("horse_id") or normalize_horse_name(row.get("name"))
                if identity not in seen:
                    seen.add(identity)
                    rows.append(row)
    return rows


async def fetch_racecard_performance(pg):
    url = "https://asbdavani.app/racecards"
    try:
        await pg.goto(url, timeout=90000, wait_until="domcontentloaded")
        await pg.wait_for_timeout(2500)
        page_html = await pg.content()
        rows = _extract_racecard_flight_rows(page_html)
        if rows:
            return rows
        return await pg.evaluate("""() => {
          const clean = s => (s || '').replace(/\\u200c/g,' ').replace(/\\s+/g,' ').trim();
          const norm = s => String(s || '').replace(/[۰-۹]/g, d => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d));
          const num = s => { const m = norm(s).match(/\\d+(?:[.,]\\d+)?/); return m ? Number(m[0].replace(',','.')) : null; };
          return Array.from(document.querySelectorAll('.race-card-item')).map(card => {
            const a = card.querySelector('a.race-card-horse-name'); if (!a) return null;
            const href = a.getAttribute('href') || '';
            const idm = href.match(/\\/performance\\/horses\\/([^/?#]+)/);
            const rating = card.querySelector('.race-card-rating');
            const spans = rating ? Array.from(rating.querySelectorAll(':scope > span')) : [];
            const weightEl = spans.find(x => /kg/i.test(x.innerText || ''));
            const perf = card.querySelector('.race-card-performance');
            const perfSpans = perf ? Array.from(perf.querySelectorAll(':scope > span')).map(x => clean(x.innerText)) : [];
            const ranks = norm(perfSpans[1] || '').replace(/[^0-9-]/g,'');
            const stat = norm(perfSpans[2] || '');
            const statm = stat.match(/(\\d+)\\s*[-–]\\s*(\\d+)\\s*[-–]\\s*(\\d+)\\s*\\/\\s*(\\d+)/);
            const ownerCoach = card.querySelector('.race-card-jockey');
            const coachEl = card.querySelector('a.race-card-coach');
            const owner = ownerCoach ? clean(Array.from(ownerCoach.children).find(x => !x.matches('a'))?.innerText) : '';
            const riderEl = card.querySelector('.race-card-rider, [class*="rider"]');
            return {horse_id:idm?idm[1]:null,name:clean(a.innerText),weight:weightEl?num(weightEl.innerText):null,
              ior:num(rating?.querySelector('.ior')?.innerText),perf:ranks||null,
              last_ranks:ranks?ranks.split('-').map(Number):[],days_since_last:num(perfSpans[0]),
              p1:statm?Number(statm[1]):null,p2:statm?Number(statm[2]):null,p3:statm?Number(statm[3]):null,
              starts:statm?Number(statm[4]):null,owner,coach:coachEl?clean(coachEl.innerText):'',
              jockey:riderEl?clean(riderEl.innerText):'',source:'racecards_dom'};
          }).filter(Boolean);
        }""")
    except Exception as e:
        print("racecard performance scrape failed:", repr(e))
        return []


# ======================== تحلیل هر دور ========================

def _normalized_inverse_odds(horses, field="pishbar_odd"):
    values = [safe_float(h.get(field)) for h in horses]
    valid = [1.0 / x if x and x > 1e-9 else 0.0 for x in values]
    total = sum(valid)
    if total <= 0 or sum(x > 0 for x in valid) < 2:
        return [None] * len(horses)
    return [x / total if x > 0 else None for x in valid]


def _normalized_percentages(horses, field="survey_percent"):
    vals = [safe_float(h.get(field)) for h in horses]
    known = [x for x in vals if x is not None and x >= 0]
    total = sum(known)
    if total <= 0 or sum(x > 0 for x in known) < 2:
        return [None] * len(horses)
    return [x / total if x is not None else None for x in vals]


def _normalized_amounts(horses, field):
    vals = [safe_float(h.get(field)) for h in horses]
    known = [x for x in vals if x is not None and x >= 0]
    total = sum(known)
    if total <= 0 or sum(x > 0 for x in known) < 2:
        return [None] * len(horses)
    return [x / total if x is not None else None for x in vals]


def _relative_component(values):
    present = [float(x) for x in values if x is not None]
    if not present:
        return [None] * len(values)
    low, high = min(present), max(present)
    if high - low < 1e-9:
        return [0.5 if x is not None else None for x in values]
    return [((float(x) - low) / (high - low)) if x is not None else None for x in values]


def _career_score(horse):
    starts = safe_int(horse.get("starts"))
    p1, p2, p3 = (safe_int(horse.get(k)) for k in ("p1", "p2", "p3"))
    if not starts or starts <= 0 or any(x is None or x < 0 for x in (p1, p2, p3)):
        return None
    if p1 + p2 + p3 > starts:
        return None
    win_rate = p1 / starts
    podium_rate = (p1 + p2 + p3) / starts
    return min(1.0, 0.60 * win_rate + 0.40 * podium_rate)


def _recency_score(horse):
    days = safe_int(horse.get("days_since_last"))
    if days is None:
        return None
    if days <= 15:
        return 1.0
    if days <= 45:
        return 0.85
    if days <= 90:
        return 0.65
    if days <= 180:
        return 0.45
    return 0.25


def _has_form_signal(horses):
    return any(parse_form_ranks(h.get("perf") or h.get("last_ranks")) for h in horses) or any(_career_score(h) is not None for h in horses)


def analyze_horses(horses):
    if not horses:
        raise ValueError("فهرست اسب‌های دور خالی است.")
    horses = [dict(h) for h in horses if not h.get("scratched")]
    if len(horses) < 2:
        raise ValueError("برای تحلیل حداقل دو اسب فعال لازم است.")

    form_raw = [
        decayed_form(h.get("last_ranks") or h.get("perf"))
        if parse_form_ranks(h.get("last_ranks") or h.get("perf")) else None
        for h in horses
    ]
    career_raw = [_career_score(h) for h in horses]
    recency_raw = [_recency_score(h) for h in horses]
    jockey_raw = [jockey_score(h.get("j")) / 10.0 if clean_text(h.get("j")) not in ("", "نامشخص", "ناموجود") else None for h in horses]

    # IOR (rating) component
    ior_vals = [safe_float(h.get("ior")) for h in horses]
    ior_raw = _relative_component(ior_vals)

    # Weight advantage: lighter weight (especially 53-55kg) is favorable
    weight_vals = [safe_float(h.get("weight")) for h in horses]
    weight_raw = []
    for w in weight_vals:
        if w is None:
            weight_raw.append(None)
        else:
            weight_raw.append(max(0.0, min(1.0, (60.0 - w) / 7.0)))

    market = _normalized_inverse_odds(horses, "pishbar_odd")
    survey = _normalized_percentages(horses, "survey_percent")
    dorei = _normalized_amounts(horses, "dorei_amount")

    components = [
        ("form", 0.36, _relative_component(form_raw)),
        ("career", 0.15, _relative_component(career_raw)),
        ("market", 0.22, _relative_component(market)),
        ("survey", 0.10, _relative_component(survey)),
        ("dorei", 0.05, _relative_component(dorei)),
        ("recency", 0.04, _relative_component(recency_raw)),
        ("jockey", 0.02, _relative_component(jockey_raw)),
        ("ior", 0.04, ior_raw),
        ("weight", 0.02, _relative_component(weight_raw)),
    ]
    active = [(name, weight, vals) for name, weight, vals in components if sum(x is not None for x in vals) >= 2]
    primary_signals = (
        sum(x is not None for x in _relative_component(form_raw)) >= 2
        or sum(x is not None for x in _relative_component(career_raw)) >= 2
        or sum(x is not None for x in _relative_component(market)) >= 2
        or sum(x is not None for x in _relative_component(survey)) >= 2
    )
    if not active or not primary_signals:
        raise ValueError("داده کافی نیست: فرم/کارنامه، ضرایب یا مشارکت باید برای دست‌کم دو اسب داده معتبر داشته باشند.")
    weight_total = sum(weight for _, weight, _ in active)

    raw_scores = []
    for i, horse in enumerate(horses):
        weighted = 0.0
        coverage_count = 0
        for name, weight, vals in active:
            available = [x for x in vals if x is not None]
            neutral = _mean(available, 0.5)
            value = vals[i] if vals[i] is not None else neutral
            weighted += (weight / weight_total) * value
            if vals[i] is not None:
                coverage_count += 1
        horse["form_score"] = form_raw[i] * 100 if form_raw[i] is not None else None
        horse["career_score"] = career_raw[i] * 100 if career_raw[i] is not None else None
        horse["market_prob"] = market[i] * 100 if market[i] is not None else None
        horse["survey_prob"] = survey[i] * 100 if survey[i] is not None else None
        horse["dorei_share"] = dorei[i] * 100 if dorei[i] is not None else None
        horse["data_coverage"] = coverage_count / max(1, len(active))
        raw_scores.append(max(0.02, weighted))

    final = power_probs(raw_scores, power=1.45)
    for i, horse in enumerate(horses):
        horse["model_prob"] = final[i] * 100
        horse["edge"] = (horse["model_prob"] - horse["market_prob"]) if horse["market_prob"] is not None else None
        horse["place_prob"] = place_probability(final, i, 3) * 100
        horse["place_fair_odd"] = round(100 / horse["place_prob"], 2) if horse["place_prob"] > 0 else None
        horse["form_ranks"] = parse_form_ranks(horse.get("last_ranks") or horse.get("perf"))
        horse["form_trend"] = form_trend_label(horse.get("last_ranks") or horse.get("perf"))
        starts = safe_int(horse.get("starts")) or 0
        p1, p2, p3 = (safe_int(horse.get(k)) or 0 for k in ("p1", "p2", "p3"))
        horse["win_rate"] = (p1 / starts * 100) if starts > 0 else None
        horse["podium_rate"] = ((p1 + p2 + p3) / starts * 100) if starts > 0 else None

    ranked = sorted(horses, key=lambda x: x["model_prob"], reverse=True)
    probs = [h["model_prob"] / 100 for h in ranked]
    quinella_odds = horses[0].get("quinella_odds") or {}
    q_candidates = []
    for i, j in itertools.combinations(range(len(ranked)), 2):
        qp = quinella_prob(probs, i, j)
        pair = tuple(sorted((safe_int(ranked[i].get("num")) or 0, safe_int(ranked[j].get("num")) or 0)))
        offered = safe_float(quinella_odds.get(f"{pair[0]}||{pair[1]}"))
        q_candidates.append({
            "h1": ranked[i], "h2": ranked[j], "prob": qp * 100,
            "fair_odd": round(1 / qp, 2) if qp > 0 else None,
            "market_odd": offered,
            "value_ratio": (qp * offered) if offered is not None else None,
        })
    q_candidates.sort(key=lambda x: x["prob"], reverse=True)
    longshots = [h for h in ranked[2:] if h["model_prob"] >= 5]
    if not longshots:
        longshots = ranked[2:] or ranked[-1:]

    # Value bets detection: outsiders with strong hidden signals
    value_bets = []
    for h in ranked[2:]:
        odds = safe_float(h.get("pishbar_odd"))
        if odds is None:
            continue
        survey_p = safe_float(h.get("survey_percent")) or 0
        ior = safe_float(h.get("ior")) or 0
        ranks = h.get("form_ranks") or []
        has_good_form = bool(ranks and min(ranks[:4]) <= 2)
        weight = safe_float(h.get("weight"))
        light = weight is not None and weight <= 54.5
        if (odds >= 6 and survey_p >= 8) or (odds >= 15 and (ior >= 80 or has_good_form or light)):
            score = survey_p * 2 + (ior * 0.1) + (10 if has_good_form else 0) + (5 if light else 0)
            value_bets.append((score, h))
    value_bets.sort(key=lambda x: x[0], reverse=True)
    value_bets = [h for _, h in value_bets[:4]]

    # Surprises: horses outside top3 with best hidden potential
    surprises = []
    for h in ranked[3:]:
        ranks = h.get("form_ranks") or []
        ior = safe_float(h.get("ior")) or 0
        survey_p = safe_float(h.get("survey_percent")) or 0
        weight = safe_float(h.get("weight"))
        score = 0
        if ranks:
            if 1 in ranks[:4]:
                score += 25
            elif 2 in ranks[:4]:
                score += 15
        if ior >= 78:
            score += ior - 75
        if weight is not None and weight <= 54.5:
            score += 8
        score += survey_p * 1.5
        if score > 0:
            surprises.append((score, h))
    surprises.sort(key=lambda x: x[0], reverse=True)
    surprises = [h for _, h in surprises[:3]]

    market_count = sum(x is not None for x in market)
    survey_count = sum(x is not None for x in survey)
    dorei_count = sum(x is not None for x in dorei)
    form_count = sum(bool(parse_form_ranks(h.get("last_ranks") or h.get("perf"))) for h in horses)
    career_count = sum(_career_score(h) is not None for h in horses)
    return {
        "horses": ranked, "w": ranked[0], "p": ranked[1],
        "s": ranked[2] if len(ranked) > 2 else ranked[1],
        "threat4": ranked[3] if len(ranked) > 3 else None,
        "q": q_candidates[0] if q_candidates else None,
        "q_candidates": q_candidates,
        "value_bets": value_bets,
        "surprises": surprises,
        "su": longshots[0],
        "qs": (f"{longshots[0]['num']}-{longshots[0]['n']} + {longshots[1]['num']}-{longshots[1]['n']}" if len(longshots) > 1 else "N/A"),
        "conf": get_confidence_level(ranked),
        "market_available": market_count >= len(horses),
        "survey_available": survey_count >= len(horses),
        "market_count": market_count, "survey_count": survey_count,
        "dorei_count": dorei_count, "form_count": form_count,
        "career_count": career_count, "runner_count": len(horses),
        "model_signal": form_count > 0 or career_count > 0,
        "components": [name for name, _, _ in active],
    }


async def save_to_history(res_dict, round_no):
    raw = await get_github_var("BOT_HISTORY", "[]")
    try:
        history = json.loads(raw)
    except Exception:
        history = []
    q = res_dict.get("q")
    entry = {
        "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "round": round_no,
        "win": f"{res_dict['w']['num']}-{res_dict['w']['n']}",
        "quinella": (
            f"{q['h1']['num']}-{q['h1']['n']} + "
            f"{q['h2']['num']}-{q['h2']['n']}"
            if q else "ناموجود"
        ),
        "confidence": res_dict["conf"],
    }
    history.insert(0, entry)
    await set_github_var(
        "BOT_HISTORY",
        json.dumps(history[:5], ensure_ascii=False),
    )


async def analyze_round(pg, all_races, round_no, save_history=False):
    if round_no not in all_races:
        return None
    horses = [dict(h) for h in all_races[round_no]]
    result = analyze_horses(horses)
    if save_history:
        await save_to_history(result, round_no)
    return result


# ======================== قالب‌بندی تحلیل عمیق ========================

def _esc(value, fallback="—"):
    if value in (None, "", "ناموجود", "نامشخص"):
        value = fallback
    return html.escape(str(value))


def _num(value, places=1):
    value = safe_float(value)
    return f"{value:.{places}f}" if value is not None else "—"


def _horse_reasons(h, res, rank_label=None):
    reasons = []
    odds = safe_float(h.get("pishbar_odd"))
    miyan = safe_float(h.get("miyanbar_odd"))
    pay = safe_float(h.get("paybar_odd"))
    survey = safe_float(h.get("survey_percent"))
    ior = safe_float(h.get("ior"))
    weight = safe_float(h.get("weight"))
    days = safe_int(h.get("days_since_last"))
    ranks = h.get("form_ranks") or []

    # Market strength
    if odds is not None:
        all_odds = sorted([safe_float(x.get("pishbar_odd")) for x in res["horses"] if safe_float(x.get("pishbar_odd")) is not None])
        if all_odds and odds == all_odds[0]:
            reasons.append(f"کمترین ضریب برد/پیش‌بر ({odds})")
        elif odds <= 5:
            reasons.append(f"ضریب برد مطلوب ({odds})")
    if miyan is not None and miyan <= 2.5:
        reasons.append(f"ضریب میان‌بر قوی ({miyan})")
    if pay is not None and pay <= 2.2:
        reasons.append(f"ضریب پی‌بر قوی ({pay})")

    # Survey
    if survey is not None and survey >= 14:
        reasons.append(f"بالاترین/مشارکت بالای مردمی ({survey:.0f}٪)")
    elif survey is not None and survey >= 8:
        reasons.append(f"مشارکت مردمی خوب ({survey:.0f}٪)")

    # Form
    if ranks:
        good = [x for x in ranks[:4] if x <= 3]
        if len(good) >= 2:
            reasons.append("فرم اخیر قوی (" + "-".join(map(str, ranks[:4])) + ")")
        elif 1 in ranks[:4]:
            reasons.append("سابقه برد در فرم اخیر (" + "-".join(map(str, ranks[:4])) + ")")

    # IOR
    if ior is not None and ior >= 80:
        reasons.append(f"IOR بالا ({ior:.0f})")

    # Weight
    if weight is not None and weight <= 54.5:
        reasons.append(f"وزن سبک ({weight:g}kg)")

    # Recency
    if days is not None:
        if days <= 15:
            reasons.append(f"تازه از مسابقه ({days} روز پیش)")
        elif days >= 90:
            reasons.append(f"ریسک دوری طولانی از میدان ({days} روز)")

    # Career
    wr = safe_float(h.get("win_rate"))
    if wr is not None and wr >= 25:
        reasons.append(f"کارنامه قوی (نرخ برد {wr:.0f}٪)")

    return reasons


def format_deep_round_analysis(round_no, res, meta=None):
    horses = res.get("horses") or []
    w, p, s = res["w"], res["p"], res["s"]
    t4 = res.get("threat4")
    meta = meta or (horses[0] if horses else {})

    msg = f"🏁 <b>تحلیل عمیق دور R{_esc(round_no)}</b>\n"
    race_bits = []
    if meta.get("race_distance") is not None:
        race_bits.append(f"{_esc(meta['race_distance'])} متر")
    if meta.get("race_class"):
        race_bits.append(_esc(meta["race_class"]))
    if meta.get("race_start"):
        race_bits.append(f"شروع {_esc(meta['race_start'])}")
    if meta.get("race_week"):
        race_bits.append(_esc(meta["race_week"]))
    if race_bits:
        msg += "🏟 " + "  |  ".join(race_bits) + "\n"
    msg += f"📡 کیفیت داده: <b>{_esc(res.get('conf'))}</b> | اسب فعال: {len(horses)}"
    if res.get("market_count") is not None:
        msg += f" | ضرایب: {res.get('market_count')}/{len(horses)}"
    if res.get("survey_count") is not None:
        msg += f" | نظرسنجی: {res.get('survey_count')}/{len(horses)}"
    msg += "\n━━━━━━━━━━━━━━━━━━\n"

    # Full runners table/list
    msg += "\n<b>📊 داده کامل اسب‌های فعال</b>\n"
    for idx, h in enumerate(horses, 1):
        ranks_txt = "-".join(map(str, h.get("form_ranks") or [])) or "ثبت‌نشده"
        odds_txt = " / ".join(_num(h.get(k), 2) for k in ("pishbar_odd", "miyanbar_odd", "paybar_odd"))
        line = (
            f"<b>{idx}) #{_esc(h.get('num'))} {_esc(h.get('n'))}</b>"
            f" — {_esc(h.get('j'))}\n"
            f"   💰 پیش/میان/پی: <code>{odds_txt}</code>"
            f" | 📊 نظرسنجی: {_num(h.get('survey_percent'), 0)}٪"
            f" | 📈 فرم: <code>{_esc(ranks_txt)}</code>\n"
            f"   ⚖️ وزن: {_esc(h.get('weight'))} | IOR: {_esc(h.get('ior'))}"
            f" | ⏱ آخرین مسابقه: {_esc(h.get('days_since_last')) if h.get('days_since_last') is not None else '—'} روز"
            f" | 🎯 سهم مدل: <b>{_num(h.get('model_prob'))}٪</b>"
        )
        msg += line + "\n"

    # Top 3 + threat 4 with reasons
    msg += "\n━━━━━━━━━━━━━━━━━━\n<b>🏆 انتخاب‌های اصلی مدل و دلایل</b>\n"

    def add_pick(icon, title, horse):
        nonlocal msg
        if not horse:
            return
        reasons = _horse_reasons(horse, res)
        msg += (
            f"\n{icon} <b>{title}: #{_esc(horse.get('num'))} {_esc(horse.get('n'))}</b>"
            f" ({_esc(horse.get('j'))})\n"
            f"سهم مدل: <b>{_num(horse.get('model_prob'))}٪</b> | "
            f"احتمال ۳ رتبه اول: {_num(horse.get('place_prob'))}٪\n"
        )
        if reasons:
            msg += "دلایل: " + "، ".join(_esc(r) for r in reasons) + "\n"
        else:
            msg += "دلایل: بر اساس ترکیب داده‌های موجود.\n"

    add_pick("🥇", "پیش‌بر (انتخاب اول)", w)
    add_pick("🥈", "میان‌بر (انتخاب دوم)", p)
    add_pick("🥉", "پی‌بر (انتخاب سوم)", s)
    if t4:
        reasons4 = _horse_reasons(t4, res)
        msg += (
            f"\n⚠️ <b>تهدید جدی سکو (رتبه چهارم): #{_esc(t4.get('num'))} {_esc(t4.get('n'))}</b>"
            f" ({_esc(t4.get('j'))})\n"
            f"سهم مدل: {_num(t4.get('model_prob'))}٪ | احتمال ۳ رتبه اول: {_num(t4.get('place_prob'))}٪\n"
        )
        if reasons4:
            msg += "نقاط قوت: " + "، ".join(_esc(r) for r in reasons4) + "\n"

    # Quinellas
    msg += "\n━━━━━━━━━━━━━━━━━━\n<b>👥 پیشنهاد دوقلوها (کوئینلا)</b>\n"
    q = res.get("q")
    if q:
        msg += (
            f"🟢 <b>دوقلوی امن اصلی:</b> #{_esc(q['h1'].get('num'))} {_esc(q['h1'].get('n'))} + "
            f"#{_esc(q['h2'].get('num'))} {_esc(q['h2'].get('n'))} | سهم: {_num(q.get('prob'))}٪"
        )
        if q.get("market_odd") is not None:
            msg += f" | ضریب بازار: {_num(q.get('market_odd'), 2)}"
        msg += "\n"
    cands = res.get("q_candidates") or []
    # Alternative safe: top pair involving p or s if different from q
    if len(cands) > 1:
        q_alt = None
        for cand in cands[1:]:
            nums = {cand["h1"].get("num"), cand["h2"].get("num")}
            if s.get("num") in nums or p.get("num") in nums:
                q_alt = cand
                break
        if q_alt:
            msg += (
                f"🟢 <b>دوقلوی امن جایگزین:</b> #{_esc(q_alt['h1'].get('num'))} {_esc(q_alt['h1'].get('n'))} + "
                f"#{_esc(q_alt['h2'].get('num'))} {_esc(q_alt['h2'].get('n'))} | سهم: {_num(q_alt.get('prob'))}٪\n"
            )
    # Value quinella: pair among value bets or involving 3rd + value
    vb = res.get("value_bets") or []
    if vb:
        h_val = vb[0]
        # pair with best ranked horse not same
        partner = next((x for x in [w, p, s] if x.get("num") != h_val.get("num")), w)
        msg += (
            f"💎 <b>دوقلوی ارزشی:</b> #{_esc(h_val.get('num'))} {_esc(h_val.get('n'))} + "
            f"#{_esc(partner.get('num'))} {_esc(partner.get('n'))}\n"
        )
    # Lucky quinella: among outsiders with best prob
    outsiders = [x for x in cands if x["h1"] not in horses[:2] or x["h2"] not in horses[:2]]
    if outsiders:
        ql = max(outsiders, key=lambda x: x["prob"])
        msg += (
            f"🍀 <b>دوقلوی شانسی:</b> #{_esc(ql['h1'].get('num'))} {_esc(ql['h1'].get('n'))} + "
            f"#{_esc(ql['h2'].get('num'))} {_esc(ql['h2'].get('n'))} | سهم: {_num(ql.get('prob'))}٪\n"
        )

    # Value bets
    msg += "\n━━━━━━━━━━━━━━━━━━\n<b>💎 شکار ارزش (Value Bets)</b>\n"
    if vb:
        for h in vb:
            reasons = _horse_reasons(h, res)
            msg += f"• #{_esc(h.get('num'))} {_esc(h.get('n'))} (پیش‌بر {_num(h.get('pishbar_odd'), 2)}) — "
            msg += "، ".join(_esc(r) for r in reasons[:3]) + "\n"
    else:
        msg += "گزینه ارزشی با سیگنال قوی و ضریب مناسب پیدا نشد.\n"

    # Surprises
    msg += "\n━━━━━━━━━━━━━━━━━━\n<b>🎲 شگفتی‌ها و گزینه‌های پنهان</b>\n"
    sur = res.get("surprises") or []
    if sur:
        for h in sur:
            reasons = _horse_reasons(h, res)
            msg += f"• اسب شگفتی: #{_esc(h.get('num'))} {_esc(h.get('n'))} — "
            msg += ("، ".join(_esc(r) for r in reasons[:3]) if reasons else "سیگنال‌های فرم/IOR/وزن") + "\n"
        if len(sur) >= 2:
            msg += f"🔥 دوقلوی شگفتی: #{_esc(sur[0].get('num'))} {_esc(sur[0].get('n'))} + #{_esc(sur[1].get('num'))} {_esc(sur[1].get('n'))}\n"
    else:
        msg += "گزینه شگفتی برجسته‌ای با داده‌های فعلی پیدا نشد.\n"

    # Final one-line summary
    msg += "\n━━━━━━━━━━━━━━━━━━\n<b>📌 جمع‌بندی نهایی یک‌خطی</b>\n"
    msg += (
        f"برد (پیش‌بر): <b>#{_esc(w.get('num'))} {_esc(w.get('n'))}</b> | "
        f"جایگاه: #{_esc(p.get('num'))} {_esc(p.get('n'))} و #{_esc(s.get('num'))} {_esc(s.get('n'))}"
    )
    if t4:
        msg += f" (تهدید: #{_esc(t4.get('num'))})"
    msg += "\n"
    if q:
        msg += f"دوقلوی مطمئن: <b>#{_esc(q['h1'].get('num'))} + #{_esc(q['h2'].get('num'))}</b>"
    if vb:
        msg += f" | ارزش/شگفتی: #{_esc(vb[0].get('num'))}"
    msg += "\n\n⚠️ <i>درصدها و رتبه‌ها تخمینی و نسبی هستند؛ تضمین‌کننده نتیجه قطعی نیستند.</i>"
    return msg


def format_round_result(round_no, res, detailed=False):
    if detailed:
        return format_deep_round_analysis(round_no, res)
    # Compact version for all-rounds view
    horses = res.get("horses") or []
    w, p, s = res["w"], res["p"], res["s"]
    meta = horses[0] if horses else {}

    msg = f"\n🏁 <b>دور R{_esc(round_no)}</b>\n"
    race_bits = []
    if meta.get("race_distance") is not None:
        race_bits.append(f"{_esc(meta['race_distance'])} متر")
    if meta.get("race_start"):
        race_bits.append(f"شروع {_esc(meta['race_start'])}")
    if race_bits:
        msg += "🏟 " + " | ".join(race_bits) + "\n"

    msg += (
        f"🥇 پیش‌بر: <b>#{_esc(w.get('num'))} {_esc(w.get('n'))}</b> ({_num(w.get('model_prob'))}٪)\n"
        f"🥈 میان‌بر: <b>#{_esc(p.get('num'))} {_esc(p.get('n'))}</b> ({_num(p.get('model_prob'))}٪)\n"
        f"🥉 پی‌بر: <b>#{_esc(s.get('num'))} {_esc(s.get('n'))}</b> ({_num(s.get('model_prob'))}٪)\n"
    )
    q = res.get("q")
    if q:
        msg += (
            f"👥 دوقلوی امن: #{_esc(q['h1'].get('num'))} {_esc(q['h1'].get('n'))} + "
            f"#{_esc(q['h2'].get('num'))} {_esc(q['h2'].get('n'))}\n"
        )
    msg += f"📡 کیفیت: {_esc(res.get('conf'))} | تعداد اسب: {len(horses)}\n"
    return msg


async def process_odds(
    chat_id, c, specific_round=None, all_rounds=False,
    bet_amount=None, is_reminder=False
):
    if not await bot_is_enabled() and not is_reminder:
        return await c.bot.send_message(chat_id, "🛑 ربات توسط مدیریت خاموش شده است.")
    if not is_reminder:
        await c.bot.send_message(chat_id, "⏳ در حال دریافت جدول، فرم اسب‌ها، ضرایب، مشارکت و اطلاعات دوره‌ای...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races:
        return
    weather = await get_weather()
    available = sorted(races.keys())
    selected = ([specific_round] if specific_round in races else []) if specific_round is not None else (available if all_rounds else [])
    if not selected:
        await c.bot.send_message(chat_id, "⚠️ دور درخواستی در جدول فعلی وجود ندارد.\nدورهای موجود: " + ", ".join("R" + str(x) for x in available))
        return
    msg = "🏇 <b>تحلیل مسابقات</b>\n"
    if globals().get("CURRENT_RACE_DAY"):
        msg += f"📅 {html.escape(CURRENT_RACE_DAY)}\n"
    if globals().get("CURRENT_TRACK"):
        msg += f"📍 پیست: {html.escape(CURRENT_TRACK)}\n"
    msg += weather + "\n"
    if bet_amount:
        msg += f"💰 سرمایه ثبت‌شده: <code>{bet_amount:,}</code> تومان\n"
    msg += "━━━━━━━━━━━━━━\n"
    for r in selected:
        try:
            res = analyze_horses([dict(x) for x in races[r]])
            msg += format_round_result(r, res, detailed=(specific_round is not None))
            if specific_round is not None:
                await save_to_history(res, r)
        except Exception as e:
            msg += f"\n🏁 <b>دور R{r}</b>: ⚠️ تحلیل نشد: {html.escape(clean_text(e))}\n━━━━━━━━━━━━━━\n"
    if all_rounds or specific_round is None:
        msg += "\nℹ️ سهم مدل تخمینی است و تضمین نتیجه نیست."
    await send_long_message(c, chat_id, msg)


async def process_quinellas(chat_id, c, variant_type):
    if not await bot_is_enabled():
        return await c.bot.send_message(chat_id, "🛑 ربات توسط مدیریت خاموش شده است.")
    titles = {"q_safe": "🟢 دوقلوی کم‌ریسک‌تر مدل", "q_value": "💎 بررسی ارزش دوقلو", "q_lucky": "🍀 دوقلوی پرریسک"}
    await c.bot.send_message(chat_id, "⏳ در حال بررسی ضرایب دوقلو و فرم اسب‌ها...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races:
        return
    msg = f"<b>{titles[variant_type]}</b>\n━━━━━━━━━━━━━━\n"
    for r in sorted(races):
        try:
            res = analyze_horses([dict(x) for x in races[r]])
        except Exception as exc:
            msg += f"\n🏁 دور R{r}: داده کافی نیست ({html.escape(clean_text(exc))})\n"
            continue
        candidates = res["q_candidates"]
        if not candidates:
            continue
        if variant_type == "q_safe":
            chosen = candidates[0]
        elif variant_type == "q_value":
            priced = [x for x in candidates if x.get("market_odd") and x.get("value_ratio") is not None]
            positive = [x for x in priced if x["value_ratio"] > 1.05]
            if not positive:
                msg += f"\n🏁 دور R{r}: ضریب دوقلوی قابل‌مقایسه یا ارزش مثبتِ قابل بررسی پیدا نشد.\n"
                continue
            chosen = max(positive, key=lambda x: x["value_ratio"])
        else:
            outsiders = [x for x in candidates if x["h1"] not in res["horses"][:2] or x["h2"] not in res["horses"][:2]]
            chosen = max(outsiders, key=lambda x: x["prob"]) if outsiders else candidates[-1]
        msg += (
            f"\n🏁 <b>دور R{r}</b>\n"
            f"👥 {chosen['h1']['num']}-{html.escape(str(chosen['h1']['n']))} + {chosen['h2']['num']}-{html.escape(str(chosen['h2']['n']))}\n"
            f"📊 سهم تخمینی مدل: {chosen['prob']:.1f}٪"
        )
        if chosen.get("market_odd") is not None:
            msg += f" | ضریب واقعی ثبت‌شده: {chosen['market_odd']:.2f}"
            msg += f" | نسبت ارزش مدل: {chosen['value_ratio']:.2f}"
        elif variant_type == "q_value":
            msg += " | ضریب بازار ناموجود"
        msg += "\n━━━━━━━━━━━━━━\n"
    msg += "\n⚠️ احتمال‌های مدل هنوز با داده‌های تاریخی مسابقات کالیبره نشده‌اند."
    await send_long_message(c, chat_id, msg)


async def process_multileg(chat_id, c, leg_type, bet_amount=None):
    if not await bot_is_enabled():
        return await c.bot.send_message(chat_id, "🛑 ربات توسط مدیریت خاموش شده است.")
    await c.bot.send_message(chat_id, "⏳ در حال ساخت ترکیب پره‌ها...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races:
        return
    available = sorted(races)
    if leg_type == "ml_6":
        selected = available[-6:]
        title = "۶ پره"
    elif leg_type == "ml_5":
        selected = available[-5:]
        title = "۵ پره"
    elif leg_type == "ml_3a":
        selected = available[:3]
        title = "۳ پره اول"
    elif leg_type == "ml_3b":
        selected = available[-3:]
        title = "۳ پره دوم"
    else:
        return
    picks = []
    details = []
    for r in selected:
        try:
            res = analyze_horses([dict(x) for x in races[r]])
        except Exception as exc:
            details.append(f"R{r}: داده کافی نیست ({html.escape(clean_text(exc))})")
            continue
        picks.append(f"R{r}: {res['w']['num']}-{html.escape(str(res['w']['n']))}")
        details.append(
            f"R{r}: {res['w']['num']}-{html.escape(str(res['w']['n']))} "
            f"({res['w']['model_prob']:.1f}%)"
        )
    msg = (
        f"🎯 <b>ترکیب {title}</b>\n\n"
        + "\n".join(details)
        + "\n\n<code>"
        + " | ".join(picks)
        + "</code>\n\n"
        "⚠️ ترکیب چندپره ریسک بالایی دارد؛ سهم‌های مدل احتمال کالیبره‌شده نیستند و تضمینی وجود ندارد."
    )
    await send_long_message(c, chat_id, msg)


async def process_surprises(chat_id, c, mode, bet_amount=None):
    if not await bot_is_enabled():
        return await c.bot.send_message(chat_id, "🛑 ربات توسط مدیریت خاموش شده است.")
    await c.bot.send_message(chat_id, "⏳ در حال بررسی اسب‌ها و ترکیب‌های شگفتی...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races:
        return
    title = "🎲 اسب شگفتی" if mode == "sur_h" else "🔥 دوقلوی شگفتی"
    msg = f"<b>{title}</b>\n━━━━━━━━━━━━━━\n"
    for r in sorted(races):
        try:
            res = analyze_horses([dict(x) for x in races[r]])
        except Exception as exc:
            msg += f"\n🏁 دور R{r}: داده کافی نیست ({html.escape(clean_text(exc))})\n"
            continue
        if mode == "sur_h":
            choices = res.get("surprises") or [h for h in res["horses"][2:] if h.get("form_score") is not None or h.get("market_prob") is not None]
            h = choices[0] if choices else res["su"]
            msg += f"\n🏁 دور R{r}: {h['num']}-{html.escape(str(h['n']))} | سهم مدل {h['model_prob']:.1f}٪\n"
            msg += f"   فرم: {'-'.join(map(str,h.get('form_ranks') or [])) or 'ناموجود'}\n"
        else:
            sur = res.get("surprises") or []
            if len(sur) >= 2:
                msg += f"\n🏁 دور R{r}: {sur[0]['num']}-{html.escape(str(sur[0]['n']))} + {sur[1]['num']}-{html.escape(str(sur[1]['n']))}\n"
            else:
                candidates = [x for x in res["q_candidates"] if x["h1"] not in res["horses"][:2] or x["h2"] not in res["horses"][:2]]
                chosen = max(candidates, key=lambda x: x["prob"]) if candidates else (res["q"] or None)
                if chosen:
                    msg += f"\n🏁 دور R{r}: {chosen['h1']['num']} + {chosen['h2']['num']} | سهم مدل {chosen['prob']:.1f}٪\n"
    msg += "\n⚠️ گزینه‌های شگفتی پرریسک‌اند و تضمین نتیجه ندارند."
    await send_long_message(c, chat_id, msg)


async def process_value_bets(chat_id, c, bet_amount=None):
    if not await bot_is_enabled():
        return await c.bot.send_message(chat_id, "🛑 ربات خاموش است.")
    await c.bot.send_message(chat_id, "⏳ در حال بررسی گزینه‌های ارزش...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races:
        return
    msg = "💎 <b>شکار ارزش و غربالگری اولیه</b>\n━━━━━━━━━━━━━━\n"
    found = False
    for r in sorted(races):
        try:
            res = analyze_horses([dict(x) for x in races[r]])
        except Exception as exc:
            msg += f"\n🏁 دور R{r}: داده کافی نیست ({html.escape(clean_text(exc))})\n"
            continue
        vb = res.get("value_bets") or []
        if vb:
            found = True
            msg += f"\n🏁 <b>دور R{r}</b>\n"
            for h in vb:
                reasons = _horse_reasons(h, res)
                msg += (
                    f"💎 #{h['num']} {html.escape(str(h['n']))} | پیش‌بر {_num(h.get('pishbar_odd'), 2)}"
                    f" | سهم مدل {h['model_prob']:.1f}%"
                )
                if reasons:
                    msg += " | " + "، ".join(html.escape(x) for x in reasons[:2])
                msg += "\n"
    if not found:
        msg += "\n⚠️ گزینه ارزشی با سیگنال قوی و ضریب مناسب پیدا نشد."
    msg += "\n⚠️ این غربالگری بر پایه سهم نسبی مدل و سیگنال‌های موجود است؛ بازده قطعی را اثبات نمی‌کند."
    await send_long_message(c, chat_id, msg)


# ======================== تاریخچه و یادآوری ========================

async def cmd_history(chat_id, c):
    try:
        history = json.loads(await get_github_var("BOT_HISTORY", "[]"))
    except Exception:
        history = []
    if not history:
        return await c.bot.send_message(chat_id, "📜 تاریخچه‌ای ثبت نشده است.")
    msg = "📜 <b>۵ تحلیل آخر</b>\n\n"
    for item in history[:5]:
        msg += (
            f"📅 {item.get('date','') } | دور {item.get('round','')}\n"
            f"🥇 {html.escape(str(item.get('win','')))}\n"
            f"👥 {html.escape(str(item.get('quinella','')))}\n"
            f"🎯 {item.get('confidence','')}\n"
            "━━━━━━━━━━━━━━\n"
        )
    await send_long_message(c, chat_id, msg)


async def check_expirations(bot):
    await asyncio.sleep(60)
    while True:
        try:
            users = await get_allowed_users_dict()
            now = datetime.now()
            try:
                notified = json.loads(await get_github_var("EXPIRY_NOTIFIED", "{}"))
                if not isinstance(notified, dict):
                    notified = {}
            except Exception:
                notified = {}
            changed = False
            for uid, exp in users.items():
                try:
                    dt = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S")
                    seconds_left = (dt - now).total_seconds()
                    if 0 < seconds_left <= 48 * 3600 and notified.get(str(uid)) != exp:
                        await bot.send_message(
                            int(uid),
                            "⚠️ کمتر از دو روز تا پایان اشتراک شما باقی مانده است.\n"
                            f"زمان انقضا: {exp}\nبرای تمدید از منوی خرید اشتراک اقدام کنید.",
                        )
                        notified[str(uid)] = exp
                        changed = True
                    elif seconds_left <= 0 and str(uid) in notified:
                        notified.pop(str(uid), None)
                        changed = True
                except Exception:
                    continue
            for uid in list(notified):
                if uid not in users:
                    notified.pop(uid, None)
                    changed = True
            if changed:
                await set_github_var("EXPIRY_NOTIFIED", json.dumps(notified, ensure_ascii=False))
        except Exception as e:
            print("expiration check:", e)
        await asyncio.sleep(3600)


async def run_reminder(chat_id, c, round_no, delay_minutes):
    await asyncio.sleep(delay_minutes * 60)
    await c.bot.send_message(chat_id, f"⏰ یادآوری تحلیل دور {round_no}")
    await process_odds(
        chat_id, c, specific_round=round_no,
        bet_amount=c.user_data.get("bet_amount"),
        is_reminder=True,
    )


# ======================== دستورات مدیریت ========================

async def cmd_approve(u: Update, c: C):
    if str(u.effective_chat.id) != MY_ID:
        return
    try:
        _, target, days = u.message.text.split()[:3]
        days = int(days)
        if days < 1 or days > 3650:
            raise ValueError("days out of range")
        expiry = await add_vip_days(target, days)
        await u.message.reply_text(
            f"✅ کاربر <code>{target}</code> برای {days} روز فعال شد.\n"
            f"انقضا: <code>{expiry}</code>",
            parse_mode="HTML",
        )
        try:
            await c.bot.send_message(
                int(target),
                f"🎉 اشتراک شما به مدت {days} روز فعال شد.\nانقضا: {expiry}",
            )
        except Exception:
            pass
    except Exception:
        await u.message.reply_text(
            "فرمت صحیح:\n<code>/approve 123456789 30</code>",
            parse_mode="HTML",
        )


async def cmd_remove(u: Update, c: C):
    if str(u.effective_chat.id) != MY_ID:
        return
    try:
        target = u.message.text.split()[1]
        users = await get_allowed_users_dict()
        users.pop(target, None)
        ok = await set_github_var(
            "ALLOWED_USERS", json.dumps(users, ensure_ascii=False)
        )
        await u.message.reply_text("✅ حذف شد." if ok else "❌ ذخیره در GitHub ناموفق بود.")
    except Exception:
        await u.message.reply_text("فرمت صحیح: /remove 123456789")


async def cmd_broadcast(u: Update, c: C):
    if str(u.effective_chat.id) != MY_ID:
        return
    if not c.args:
        return await u.message.reply_text("متن پیام را بعد از /broadcast بنویسید.")
    users = await get_allowed_users_dict()
    ok = fail = 0
    status = await u.message.reply_text(f"⏳ ارسال به {len(users)} کاربر...")
    for uid in users:
        try:
            await c.bot.send_message(int(uid), html.escape(" ".join(c.args)))
            ok += 1
            await asyncio.sleep(0.08)
        except Exception:
            fail += 1
    await status.edit_text(f"✅ پایان ارسال\nموفق: {ok}\nناموفق: {fail}")


async def cmd_refresh(u: Update, c: C):
    if str(u.effective_chat.id) != MY_ID:
        return
    global RACE_DATA_CACHE, RACE_DATA_CACHE_AT, RACE_DATA_CACHE_DAY
    RACE_DATA_CACHE = None
    RACE_DATA_CACHE_AT = 0.0
    RACE_DATA_CACHE_DAY = ""
    await u.message.reply_text("✅ کش جدول پاک شد؛ درخواست بعدی داده تازه می‌گیرد.")


async def cmd_check_auth(u: Update, c: C):
    """تست وضعیت نشست و کوکی‌ها برای ادمین."""
    if str(u.effective_chat.id) != MY_ID:
        return await u.message.reply_text("⛔ فقط ادمین.")
    await u.message.reply_text("⏳ در حال تست نشست و API سایت...")
    browser = None
    try:
        if not all([A, D, U]):
            return await u.message.reply_text("❌ یکی از مقادیر USER_TOKEN / USER_DEVICE_ID / USER_UDI خالی است.")
        async with ap() as p:
            browser, context = await make_browser_context(p)
            pg = await context.new_page()
            await pg.goto(SITE_URL, timeout=90000, wait_until="domcontentloaded")
            await pg.wait_for_timeout(2500)
            body = clean_text(await pg.locator("body").inner_text())
            login_flag = is_login_page(pg.url, body)
            lines = [f"URL: {pg.url}", f"تشخیص صفحه ورود: {'بله' if login_flag else 'خیر'}"]
            try:
                days_payload = await api_get_json(pg, "/races/days?limit=5&offset=0&has_races=true")
                days = _api_data(days_payload).get("race_days", [])
                lines.append(f"✅ API جواب داد؛ تعداد روزها: {len(days)}")
                if days:
                    lines.append("اولین روز: " + html.escape(str(days[0].get("name") or days[0].get("date"))))
            except PermissionError as e:
                lines.append("❌ خطای احراز هویت API: " + html.escape(str(e)))
            except Exception as e:
                lines.append("⚠️ خطای API: " + html.escape(str(e)[:300]))
            await u.message.reply_text("\n".join(lines), parse_mode="HTML")
    except Exception as e:
        await u.message.reply_text(f"❌ خطا: {html.escape(str(e)[:500])}", parse_mode="HTML")
    finally:
        if browser:
            await browser.close()


async def cmd_debug(u: Update, c: C):
    if str(u.effective_chat.id) != MY_ID:
        return await u.message.reply_text("⛔ فقط ادمین.")
    browser = None
    try:
        await u.message.reply_text("⏳ در حال بررسی بخش‌های سایت و دریافت داده‌ها...")
        async with ap() as p:
            browser, context = await make_browser_context(p)
            pg = await context.new_page()
            dump_dir = "asbdavani_debug"
            os.makedirs(dump_dir, exist_ok=True)
            network_log = []
            tasks = []

            async def save_response(response):
                try:
                    req = response.request
                    if req.resource_type not in ("xhr", "fetch"):
                        return
                    headers = await response.all_headers()
                    ctype = headers.get("content-type", "")
                    entry = {"url": response.url, "method": req.method,
                             "status": response.status, "resource_type": req.resource_type,
                             "content_type": ctype}
                    if re.search(
                        r"/(?:auth/|users/(?:me|balance)|financial/|bank-accounts(?:[/?]|$)|"
                        r"transactions(?:[/?]|$)|wallet(?:[/?]|$)|bets(?:[/?]|$)|payments(?:[/?]|$))",
                        response.url, re.I,
                    ):
                        entry["body_saved"] = False
                        entry["redacted_reason"] = "personal/account endpoint"
                        network_log.append(entry)
                        return
                    network_log.append(entry)
                    if "json" in ctype.lower() or "text/" in ctype.lower():
                        body = await response.body()
                        if "json" in ctype.lower() and re.search(r"/dorei(?:[/?]|$)", response.url, re.I):
                            try:
                                payload = json.loads(body.decode("utf-8", errors="replace"))
                                payload_data = payload.get("data") if isinstance(payload, dict) else None
                                if isinstance(payload_data, dict):
                                    payload_data.pop("my_horse_ids", None)
                                    payload_data.pop("my_group_ids", None)
                                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                            except Exception:
                                entry["body_saved"] = False
                                entry["redacted_reason"] = "could not sanitize personal DOREI fields"
                                return
                        if len(body) <= 2_000_000:
                            base = re.sub(r"[^a-zA-Z0-9._-]+", "_", response.url.split("?")[0].split("/")[-1])[:80] or "response"
                            fname = f"{len(network_log):03d}_{base}.txt"
                            with open(os.path.join(dump_dir, fname), "wb") as f:
                                f.write(body)
                            entry["saved_body"] = fname
                except Exception as ex:
                    network_log.append({"url": getattr(response, "url", ""), "error": str(ex)})

            pg.on("response", lambda response: tasks.append(asyncio.create_task(save_response(response))))
            pages = [
                ("home", SITE_URL), ("odds", SITE_URL.rstrip("/") + "/odds"),
                ("dorei", SITE_URL.rstrip("/") + "/dorei"),
                ("racecards", "https://asbdavani.app/racecards"),
                ("live", "https://asbdavani.app/live"),
            ]
            for label, url in pages:
                try:
                    await pg.goto(url, timeout=90000, wait_until="domcontentloaded")
                    await pg.wait_for_timeout(3500)
                    if label != "dorei":
                        with open(os.path.join(dump_dir, label + ".html"), "w", encoding="utf-8") as f:
                            f.write(await pg.content())
                        try:
                            body_text = await pg.locator("body").inner_text(timeout=5000)
                            with open(os.path.join(dump_dir, label + ".txt"), "w", encoding="utf-8") as f:
                                f.write(body_text)
                        except Exception:
                            pass
                except Exception as ex:
                    with open(os.path.join(dump_dir, label + "_ERROR.txt"), "w", encoding="utf-8") as f:
                        f.write(url + "\n" + str(ex))
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            with open(os.path.join(dump_dir, "network_requests.json"), "w", encoding="utf-8") as f:
                json.dump(network_log, f, ensure_ascii=False, indent=2)
            archive = "asbdavani_debug.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
                for name in os.listdir(dump_dir):
                    full = os.path.join(dump_dir, name)
                    if os.path.isfile(full):
                        zf.write(full, arcname=name)
            with open(archive, "rb") as f:
                await c.bot.send_document(u.effective_chat.id, document=f, filename=archive,
                    caption="گزارش صفحات سایت و پاسخ‌های fetch/XHR")
    except Exception as e:
        await u.message.reply_text(f"❌ خطای بررسی سایت: {e}")
    finally:
        if browser:
            await browser.close()


# ======================== ورودی‌ها و پرداخت ========================

async def _forward_receipt(u: Update, c: C):
    chat_id = u.effective_chat.id
    if str(chat_id) == MY_ID:
        return
    name = u.effective_chat.first_name or "کاربر"
    await c.bot.forward_message(
        chat_id=int(MY_ID),
        from_chat_id=chat_id,
        message_id=u.message.message_id,
    )
    await c.bot.send_message(
        int(MY_ID),
        f"🔔 <b>رسید جدید اشتراک</b>\nنام: {html.escape(name)}\n"
        f"آیدی: <code>{chat_id}</code>\n"
        f"تأیید: <code>/approve {chat_id} 30</code>",
        parse_mode="HTML",
    )
    await u.message.reply_text("✅ رسید دریافت شد. پس از بررسی مدیر، اشتراک فعال می‌شود.")


async def handle_photo(u: Update, c: C):
    await _forward_receipt(u, c)


async def handle_document(u: Update, c: C):
    await _forward_receipt(u, c)


async def handle_inputs(u: Update, c: C):
    if not u.message or not u.message.text:
        return
    if c.user_data.get("awaiting_bet"):
        c.user_data["awaiting_bet"] = False
        try:
            amount = int(re.sub(r"[^\d]", "", u.message.text))
            if amount < 1000:
                raise ValueError
            c.user_data["bet_amount"] = amount
            await u.message.reply_text(
                f"✅ سرمایه ثبت شد: <code>{amount:,}</code> تومان",
                parse_mode="HTML",
            )
        except Exception:
            await u.message.reply_text("❌ مبلغ معتبر و حداقل ۱۰۰۰ تومان وارد کنید.")
        return
    if c.user_data.get("awaiting_rem"):
        c.user_data["awaiting_rem"] = False
        try:
            mins = int(re.sub(r"[^\d]", "", u.message.text))
            if mins < 1 or mins > 10080:
                raise ValueError
            round_no = c.user_data.get("rem_round", 1)
            asyncio.create_task(run_reminder(
                u.effective_chat.id, c, round_no, mins
            ))
            await u.message.reply_text(f"✅ یادآوری برای {mins} دقیقه دیگر تنظیم شد.")
        except Exception:
            await u.message.reply_text("❌ عددی بین ۱ تا ۱۰۰۸۰ دقیقه وارد کنید.")


# ======================== راهنما و منوی اصلی ========================

async def cmd_menu(u: Update, c: C):
    await u.effective_message.reply_text(
        "🏇 <b>HorseBot | مرکز تحلیل مسابقات</b>\n"
        "برای شروع، دور مسابقه یا یکی از ابزارهای تحلیلی را انتخاب کنید.",
        reply_markup=get_main_menu(u.effective_chat.id),
        parse_mode="HTML",
    )


async def cmd_help(u: Update, c: C):
    await u.effective_message.reply_text(
        "📖 <b>راهنمای HorseBot</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🏁 <b>تحلیل دور</b>: رتبه‌بندی اسب‌ها بر پایه فرم، کارنامه، ضرایب، IOR، وزن، مشارکت و داده‌های در دسترس.\n"
        "🥇 <b>پیش‌بر</b>: انتخاب اول مدل؛ <b>میان‌بر</b>: انتخاب دوم؛ <b>پی‌بر</b>: انتخاب سوم.\n"
        "⚠️ <b>تهدید سکو</b>: رتبه چهارم مدل که می‌تواند وارد سه رتبه اول شود.\n"
        "👥 <b>دوقلوها</b>: امن، امن جایگزین، ارزشی و شانسی.\n"
        "💎 <b>شکار ارزش</b>: گزینه‌های با سیگنال پنهان نسبت به ضریب.\n"
        "🎲 <b>شگفتی‌ها</b>: گزینه‌های غیرمنتظره‌تر مدل.\n"
        "🎯 <b>پره‌ها</b>: ترکیب انتخاب‌ها از چند دور.\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "ℹ️ درصدها سهم نسبی مدل هستند، نه احتمال قطعی یا تضمین برد.\n"
        "برای بازگشت به امکانات، /menu را بزنید.",
        parse_mode="HTML",
    )


# ======================== شروع و دعوت ========================

async def cmd_start(u: Update, c: C):
    chat_id = str(u.effective_chat.id)
    if c.args and c.args[0].startswith("ref_"):
        referrer = c.args[0][4:]
        if referrer != chat_id:
            refs = await get_referrals()
            users = await get_allowed_users_dict()
            invited = refs.setdefault(referrer, [])
            if chat_id not in invited and chat_id not in users:
                invited.append(chat_id)
                await set_github_var("REFERRALS", json.dumps(refs))
                expiry = await add_vip_days(referrer, REF_REWARD_DAYS)
                try:
                    await c.bot.send_message(
                        int(referrer),
                        f"🎁 دعوت موفق! {REF_REWARD_DAYS} روز هدیه اضافه شد.\n{expiry}",
                    )
                except Exception:
                    pass

    users = await get_allowed_users_dict()
    if chat_id != MY_ID and chat_id not in users:
        expiry = (
            datetime.now() + timedelta(days=TRIAL_DAYS)
        ).strftime("%Y-%m-%d %H:%M:%S")
        users[chat_id] = expiry
        await set_github_var("ALLOWED_USERS", json.dumps(users))
        welcome = (
            "👋 خوش آمدید!\n"
            "🎁 یک روز اشتراک آزمایشی برای شما فعال شد."
        )
    else:
        welcome = "🏇 <b>به HorseBot خوش آمدید.</b>\nربات آماده تحلیل مسابقات است."
    await c.bot.send_message(
        u.effective_chat.id,
        welcome,
        reply_markup=get_main_menu(chat_id),
        parse_mode="HTML",
    )


# ======================== دکمه‌ها ========================

async def button_callback(u: Update, c: C):
    query = u.callback_query
    await query.answer()
    chat_id = query.message.chat_id
    data = query.data or ""

    premium_buttons = {
        "r1", "r2", "r3", "r4", "r5", "r6", "r7", "rall",
        "q_safe", "q_value", "q_lucky", "value",
        "ml_6", "ml_5", "ml_3a", "ml_3b", "sur_h", "sur_d",
    }
    if data in premium_buttons and not await is_premium(chat_id):
        return await query.message.reply_text(
            "⛔ دسترسی ویژه مشترکین است. برای تهیه اشتراک از دکمه خرید استفاده کنید."
        )

    if data in ("on", "off") and str(chat_id) != MY_ID:
        return await query.message.reply_text("⛔ دسترسی ندارید.")

    now = time.time()
    key = f"{chat_id}:{data}"
    if (
        now - _last_call.get(key, 0) < COOLDOWN
        and data not in ("bet_set", "admin_refresh", "admin_help", "menu", "help", "on", "off")
        and not data.startswith(("rem_", "adm_"))
    ):
        remain = int(COOLDOWN - (now - _last_call.get(key, 0)))
        return await query.message.reply_text(f"⏳ برای اجرای دوباره این گزینه {remain} ثانیه صبر کنید.")
    _last_call[key] = now

    if data == "buy_sub":
        await query.message.reply_text(
            f"💳 اشتراک ویژه\nمبلغ: {SUB_PRICE} تومان\n"
            f"شماره کارت: <code>{CARD_NUMBER}</code>\n"
            f"به نام: {CARD_HOLDER}\n\nپس از پرداخت، تصویر رسید را ارسال کنید.",
            parse_mode="HTML",
        )
    elif data == "my_status":
        users = await get_allowed_users_dict()
        if await is_premium(chat_id):
            await query.message.reply_text(
                f"✅ اشتراک فعال\nانقضا: <code>{users.get(str(chat_id), 'مدیر')}</code>",
                parse_mode="HTML",
            )
        else:
            await query.message.reply_text("❌ اشتراک شما فعال نیست.")
    elif data == "invite":
        info = await c.bot.get_me()
        link = f"https://t.me/{info.username}?start=ref_{chat_id}"
        refs = await get_referrals()
        count = len(refs.get(str(chat_id), []))
        await query.message.reply_text(
            f"🎁 لینک دعوت:\n<code>{link}</code>\n"
            f"تعداد دعوت‌شده: {count}\n"
            f"هدیه هر دعوت: {REF_REWARD_DAYS} روز",
            parse_mode="HTML",
        )
    elif data in ("on", "off"):
        if str(chat_id) != MY_ID:
            return await query.message.reply_text("⛔ فقط مدیر اجازه تغییر وضعیت دارد.")
        value = "true" if data == "on" else "false"
        ok = await set_github_var("AUTO_UPDATE", value)
        if ok:
            await cmd_admin_panel(chat_id, c, message=query.message)
        else:
            await query.message.reply_text("❌ ذخیره وضعیت در GitHub ناموفق بود.")
    elif data in ("admin_help", "admin_refresh"):
        if str(chat_id) == MY_ID:
            await cmd_admin_panel(chat_id, c, message=query.message)
    elif data.startswith("adm_"):
        if str(chat_id) != MY_ID:
            return
        parts = data.split("_")
        if len(parts) < 3:
            return await query.message.reply_text("درخواست مدیریت نامعتبر است.")
        action, uid = parts[1], parts[2]
        users = await get_allowed_users_dict()
        if action == "ren":
            days = int(parts[3]) if len(parts) > 3 else 30
            expiry = await add_vip_days(uid, days)
            await query.message.reply_text(f"✅ اشتراک تا {expiry} تمدید شد.")
        elif action == "can":
            users[uid] = (
                datetime.now() - timedelta(days=1)
            ).strftime("%Y-%m-%d %H:%M:%S")
            ok = await set_github_var("ALLOWED_USERS", json.dumps(users))
            await query.message.reply_text("🚫 اشتراک لغو شد." if ok else "❌ خطا در ذخیره.")
        elif action == "del":
            users.pop(uid, None)
            ok = await set_github_var("ALLOWED_USERS", json.dumps(users))
            await query.message.reply_text("🗑 کاربر حذف شد." if ok else "❌ خطا در ذخیره.")
        await cmd_admin_panel(chat_id, c, message=query.message)
    elif data == "help":
        await c.bot.send_message(
            chat_id,
            "📖 <b>راهنمای HorseBot</b>\n"
            "پیش‌بر = انتخاب اول مدل | میان‌بر = انتخاب دوم | پی‌بر = انتخاب سوم\n"
            "تهدید سکو = رتبه چهارم | دوقلوها = امن/جایگزین/ارزش/شانسی\n"
            "شکار ارزش = گزینه‌های ارزشی | شگفتی‌ها = گزینه‌های پرریسک‌تر\n"
            "⚠️ سهم مدل تضمین نتیجه نیست و هنوز کالیبراسیون تاریخی کامل ندارد.",
            parse_mode="HTML",
        )
    elif data == "menu":
        await c.bot.send_message(
            chat_id,
            "🏇 <b>منوی اصلی HorseBot</b>\nیک ابزار را انتخاب کنید:",
            reply_markup=get_main_menu(chat_id),
            parse_mode="HTML",
        )
    elif data == "history":
        await cmd_history(chat_id, c)
    elif data == "weather":
        await query.message.reply_text(await get_weather())
    elif data == "change_city":
        await query.message.reply_text("🏙 پیست و محل مسابقه به‌صورت خودکار از روز مسابقه دریافت می‌شود؛ تغییر دستی شهر هنوز در نسخه فعلی فعال نیست.")
    elif data == "bet_set":
        c.user_data["awaiting_bet"] = True
        current = c.user_data.get("bet_amount", 0)
        await query.message.reply_text(
            f"سرمایه فعلی: {current:,} تومان\nمبلغ جدید را ارسال کنید.",
            reply_markup=ForceReply(selective=True),
        )
    elif data.startswith("rem_set_"):
        try:
            c.user_data["rem_round"] = int(data.rsplit("_", 1)[1])
        except Exception:
            c.user_data["rem_round"] = 1
        c.user_data["awaiting_rem"] = True
        await query.message.reply_text(
            "چند دقیقه دیگر یادآوری کنم؟",
            reply_markup=ForceReply(selective=True),
        )
    elif data in ("q_safe", "q_value", "q_lucky"):
        await process_quinellas(chat_id, c, data)
    elif data == "value":
        await process_value_bets(chat_id, c, c.user_data.get("bet_amount"))
    elif data.startswith("r"):
        if data == "rall":
            await process_odds(chat_id, c, all_rounds=True)
        else:
            try:
                await process_odds(
                    chat_id, c, specific_round=int(data[1:]),
                    bet_amount=c.user_data.get("bet_amount"),
                )
            except Exception:
                await query.message.reply_text("شماره دور نامعتبر است.")
    elif data.startswith("ml_"):
        await process_multileg(
            chat_id, c, data, c.user_data.get("bet_amount")
        )
    elif data in ("sur_h", "sur_d"):
        await process_surprises(chat_id, c, data, c.user_data.get("bet_amount"))


# ======================== اجرای اصلی ========================

async def main():
    if not T:
        raise RuntimeError("BOT_TOKEN تنظیم نشده است.")
    if not all([A, D, U]):
        print("WARNING: USER_TOKEN / USER_DEVICE_ID / USER_UDI ناقص است؛ استخراج جدول کار نخواهد کرد.")

    app = AB().token(T).build()
    app.add_handler(CH("start", cmd_start))
    app.add_handler(CH("menu", cmd_menu))
    app.add_handler(CH("help", cmd_help))
    app.add_handler(CH("approve", cmd_approve))
    app.add_handler(CH("remove", cmd_remove))
    app.add_handler(CH("broadcast", cmd_broadcast))
    app.add_handler(CH("refresh", cmd_refresh))
    app.add_handler(CH("check_auth", cmd_check_auth))
    app.add_handler(CH("debug", cmd_debug))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_inputs))

    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)

    expiry_task = asyncio.create_task(check_expirations(app.bot))
    try:
        await asyncio.sleep(RUN_SECONDS)
    finally:
        expiry_task.cancel()
        try:
            await expiry_task
        except asyncio.CancelledError:
            pass
        await app.updater.stop()
        await app.stop()
        await app.shutdown()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print("CRITICAL ERROR:", repr(exc))
        sys.exit(1)
