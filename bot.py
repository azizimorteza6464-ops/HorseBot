import os
import re
import sys
import json
import time
import asyncio
import itertools
import html
import zipfile
from datetime import datetime, timedelta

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

MY_ID = os.environ.get("ADMIN_ID", "184149177")

ADMIN_CONTACT_INFO = (
    "📞 <b>راه‌های ارتباط با مدیر:</b>\n\n"
    "آیدی تلگرام: @Your_Admin_Username\n"
    "شماره تماس: 09120000000\n\n"
    "💬 در ساعات ۹ صبح تا ۱۰ شب در خدمت شما هستیم."
)

CARD_NUMBER = os.environ.get("CARD_NUMBER", "6219861802290089")
CARD_HOLDER = os.environ.get("CARD_HOLDER", "مرتضی عزیزی")
SUB_PRICE = os.environ.get("SUB_PRICE", "250,000")

REF_REWARD_DAYS = 3
TRIAL_DAYS = 1

SITE_URL = "https://mosharekat.asbdavani.app/"
RACECARDS_URL = "https://asbdavani.app/racecards"
API_BASE = "https://api-mosharekat.asbdavani.app/api/v1"
CACHE_TTL = 45
COOLDOWN = 60
_last_call = {}
AR_CACHE = {}
SITE_WEATHER_CACHE = None
RACE_DAY_INFO = {}
RUN_SECONDS = max(60, int(os.environ.get("RUN_SECONDS", "17400")))

RANK_POINTS = {"1": 10, "2": 6, "3": 3, "4": 1, "5": 0.5}
JOCKEY_TIERS = {
    "S": ["رحمانی", "قهرمانی", "نوروزی"],
    "A": ["وحدانی", "مرادی", "صوفیان", "خواجوی"],
    "B": ["آقاجانی", "حیدری", "نصیری", "مسعودی"],
    "C": ["احمدی", "رضایی"],
}
JOCKEY_POINTS = {"S": 10, "A": 7, "B": 4, "C": 2}

WEEKDAYS_FA = {
    0: "دوشنبه", 1: "سه‌شنبه", 2: "چهارشنبه", 3: "پنجشنبه",
    4: "جمعه", 5: "شنبه", 6: "یکشنبه"
}

# ======================== ابزارهای عمومی ========================

def clean_text(value):
    value = str(value or "").replace("\u200c", " ").replace("\xa0", " ")
    return re.sub(r"\s+", " ", value).strip()

def normalize_digits(value):
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫٬", "01234567890123456789.,")
    return str(value or "").translate(table)

def safe_float(value):
    if value is None:
        return None
    s = normalize_digits(value).replace(",", ".")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    try:
        return float(m.group()) if m else None
    except Exception:
        return None

def safe_int(value):
    n = safe_float(value)
    return int(n) if n is not None else None

def gregorian_to_jalali(gy, gm, gd):
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + (365 * gy) + ((gy2 + 3) // 4) - ((gy2 + 99) // 100) + ((gy2 + 399) // 400) + gd + g_d_m[gm - 1]
    jy = -1595 + (33 * (days // 12053))
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + (days // 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + ((days - 186) // 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd

def format_full_date(date_str):
    try:
        base = str(date_str).split("T")[0]
        dt = datetime.strptime(base, "%Y-%m-%d")
        jy, jm, jd = gregorian_to_jalali(dt.year, dt.month, dt.day)
        weekday = WEEKDAYS_FA.get(dt.weekday(), "")
        return f"{weekday} {jy}/{jm:02d}/{jd:02d} شمسی"
    except Exception:
        return str(date_str)

def _split_safe(text, max_len=3900):
    text = str(text)
    chunks, current = [], ""
    for line in text.splitlines() or [""]:
        while len(line) > max_len:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:max_len])
            line = line[max_len:]
        candidate = current + ("\n" if current else "") + line
        if len(candidate) > max_len:
            if current:
                chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [""]

async def send_long_message(c, chat_id, text, max_len=3900):
    for part in _split_safe(text, max_len):
        try:
            await c.bot.send_message(chat_id, "\u200f" + part, parse_mode="HTML")
        except Exception:
            plain = html.unescape(re.sub(r"<[^>]*>", "", part))
            await c.bot.send_message(chat_id, "\u200f" + plain)
        await asyncio.sleep(0.15)

# ======================== GitHub Variables ========================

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
                return False
            res = await client.patch(
                url, headers=headers,
                json={"name": var_name, "value": str(val)},
            )
            return res.status_code in (200, 204)
    except Exception:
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
        url = "https://api.open-meteo.com/v1/forecast?latitude=37.25&longitude=55.16&current=temperature_2m,wind_speed_10m&timezone=auto"
        async with httpx.AsyncClient(timeout=18) as client:
            res = await client.get(url)
            res.raise_for_status()
            current = res.json().get("current", {})
        temp = current.get("temperature_2m")
        wind = current.get("wind_speed_10m")
        if temp is not None and wind is not None:
            return f"🌡 {temp}°C | 💨 {wind} km/h"
    except Exception as e:
        print("weather fallback failed:", repr(e))
    return "🌤 اطلاعات هوا دریافت نشد."

def decayed_form(perf_str, decay=0.85):
    if not perf_str:
        return 0.0
    total = 0.0
    for i, item in enumerate(str(perf_str).split("-")):
        rank = item.strip()
        if rank.isdigit():
            total += RANK_POINTS.get(rank, 0) * (decay ** i)
    return total

def jockey_score(name):
    name = clean_text(name)
    for tier, names in JOCKEY_TIERS.items():
        if any(x in name for x in names):
            return JOCKEY_POINTS[tier]
    return 0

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
    if not probs or index < 0 or index >= len(probs):
        return 0.0
    places = max(1, min(int(places), len(probs)))
    others = [i for i in range(len(probs)) if i != index]
    total = 0.0
    for n_before in range(places):
        for order in itertools.permutations(others, n_before):
            remaining = 1.0
            probability = 1.0
            for j in order:
                probability *= probs[j] / max(1e-12, remaining)
                remaining -= probs[j]
            probability *= probs[index] / max(1e-12, remaining)
            total += probability
    return min(1.0, max(0.0, total))

def get_confidence_level(horses, sources=None):
    if not horses:
        return "⚠️ پایین"
    gap = horses[0].get("model_prob", 0) - (
        horses[1].get("model_prob", 0) if len(horses) > 1 else 0
    )
    sources = sources or {}
    quality = sum(bool(sources.get(k)) for k in ("market", "survey", "form", "stats"))
    if quality >= 3 and gap >= 10:
        return "🔥 نسبتاً بالا"
    if quality >= 2 and gap >= 5:
        return "⚖️ متوسط"
    return "⚠️ پایین"

# ======================== مرورگر و استخراج جدول ========================

async def prepare_page(pg):
    await pg.wait_for_timeout(1200)
    try:
        await pg.keyboard.press("Escape")
    except Exception:
        pass

async def make_browser_context(p):
    browser = await p.chromium.launch(
        headless=True,
        args=[
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--ignore-certificate-errors",
            "--disable-setuid-sandbox",
            "--disable-blink-features=AutomationControlled",
            "--disable-web-security",
        ],
    )
    context = await browser.new_context(
        viewport={"width": 1280, "height": 800},
        locale="fa-IR",
        ignore_https_errors=True,
        bypass_csp=True,
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
    cookies = []
    for name, value in (("auth_token", A), ("device_id", D), ("_udi", U)):
        if value:
            cookies.append({"name": name, "value": value, "domain": ".asbdavani.app", "path": "/"})
    if cookies:
        await context.add_cookies(cookies)
    return browser, context

async def extract_race_columns(pg):
    try:
        await pg.wait_for_selector(
            'main div.flex.items-start.user-select-none',
            timeout=25000
        )
    except Exception as e:
        print("[DEBUG] wait_for_selector race container failed:", repr(e))

    result = await pg.evaluate("""
    () => {
        const root = document.querySelector('main div.flex.items-start.user-select-none');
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
                const name = (btn.innerText || '').trim().replace(/\\s+/g, ' ');
                if (!name) return;
                const attrs = [btn.getAttribute('data-number'), btn.getAttribute('data-horse-number'), btn.getAttribute('aria-label'), btn.getAttribute('title')].filter(Boolean).join(' ');
                const nm = attrs.match(/(?:اسب|horse|شماره)?\\s*#?\\s*(\\d{1,2})\\b/i);
                horses.push({num: nm ? Number(nm[1]) : idx + 1, name: name, row: idx});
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
        const root = document.querySelector('main div.flex.items-start.user-select-none');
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
        if "ورود" in body or "login" in body.lower():
            raise PermissionError("کوکی ورود معتبر نیست.")
        raise ValueError("جدول دورهای مسابقه پیدا نشد.")
    all_data = {}
    for race in rounds:
        detail_rows = await extract_selected_horse_details(pg, race["round"])
        detail_by_row = {x["row"]: x for x in detail_rows}
        horses = []
        for horse in race["horses"]:
            d = detail_by_row.get(horse["row"], {})
            horses.append({
                "num": horse["num"], "n": clean_text(horse["name"]),
                "weight": d.get("weight"), "ior": d.get("ior"),
                "perf": d.get("perf") or "ناموجود", "j": "نامشخص",
                "pishbar_odd": None, "miyanbar_odd": None, "paybar_odd": None,
                "survey_percent": None, "scratched": False,
            })
        all_data[race["round"]] = horses
    return all_data

async def fetch_racecard_performance(pg):
    try:
        await pg.goto(RACECARDS_URL, timeout=60000, wait_until="domcontentloaded")
        await pg.wait_for_timeout(3500)
        rows = await pg.evaluate("""() => {
          const clean = s => (s || '').replace(/\\u200c/g,' ').replace(/\\s+/g,' ').trim();
          const num = s => {
            s = String(s || '').replace(/[۰-۹]/g, d => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d));
            const m = s.match(/\\d+(?:[.,]\\d+)?/); return m ? Number(m[0].replace(',','.')) : null;
          };
          return Array.from(document.querySelectorAll('.race-card-item')).map(card => {
            const a = card.querySelector('a.race-card-horse-name');
            if (!a) return null;
            const href = a.getAttribute('href') || '';
            const idm = href.match(/\\/performance\\/horses\\/([^/?#]+)/);
            const imgAlt = card.querySelector('.race-card-horse img')?.getAttribute('alt') || '';
            const nm = imgAlt.match(/([0-9۰-۹]+)\\s*$/);
            const number = nm ? num(nm[1]) : null;
            const rating = card.querySelector('.race-card-rating');
            const spans = rating ? Array.from(rating.querySelectorAll(':scope > span')) : [];
            const weightEl = spans.find(x => /kg/i.test(x.innerText || ''));
            const weight = weightEl ? num(weightEl.innerText) : null;
            const iorEl = rating?.querySelector('.ior');
            const ior = iorEl ? num(iorEl.innerText) : null;
            const perf = card.querySelector('.race-card-performance');
            const perfSpans = perf ? Array.from(perf.querySelectorAll(':scope > span')).map(x => clean(x.innerText)) : [];
            const ranks = (perfSpans[1] || '').replace(/[۰-۹]/g, d => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d)).replace(/[^0-9-]/g,'');
            const stat = (perfSpans[2] || '').replace(/[۰-۹]/g, d => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d));
            const statm = stat.match(/(\\d+)\\s*[-–]\\s*(\\d+)\\s*[-–]\\s*(\\d+)\\s*\\/\\s*(\\d+)/);
            const jockeyBox = card.querySelector('.race-card-jockey');
            const coachEl = card.querySelector('a.race-card-coach');
            const owner = jockeyBox ? clean(Array.from(jockeyBox.children).find(x => !x.matches('a'))?.innerText) : '';
            const riderEl = card.querySelector('.race-card-rider, .race-card-jockey a.race-card-jockey, [class*="race-card-jockey"] [class*="rider"]');
            const rider = riderEl ? clean(riderEl.innerText) : '';
            const coach = coachEl ? clean(coachEl.innerText) : '';
            const days = num(perfSpans[0]);
            return {
              horse_id: idm ? idm[1] : null, name: clean(a.innerText), number, weight, ior,
              perf: ranks || null, days_since_last: days,
              p1: statm ? Number(statm[1]) : null, p2: statm ? Number(statm[2]) : null,
              p3: statm ? Number(statm[3]) : null, starts: statm ? Number(statm[4]) : null,
              owner, coach, jockey: rider || null
            };
          }).filter(Boolean);
        }""")
        return rows or []
    except Exception as e:
        print("racecard performance scrape failed:", repr(e))
        return []

async def fetch_racecard_table(pg):
    try:
        await pg.goto(RACECARDS_URL, timeout=60000, wait_until="domcontentloaded")
        await pg.wait_for_timeout(3500)
        rows = await pg.evaluate("""() => {
            const clean = s => (s || '').replace(/\\u200c/g,' ').replace(/\\s+/g,' ').trim();
            const num = s => {
                s = String(s || '').replace(/[۰-۹]/g, d => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d));
                const m = s.match(/\\d+(?:[.,]\\d+)?/); return m ? Number(m[0].replace(',','.')) : null;
            };
            const tables = Array.from(document.querySelectorAll('table'));
            let output = {};
            for (const table of tables) {
                let round = null;
                const parent = table.closest('div.border.border-gray-200.rounded-lg');
                if (parent) {
                    const titleEl = parent.querySelector('.bg-indigo-600');
                    if (titleEl) {
                        const t = titleEl.innerText.trim();
                        const m = t.match(/دور\\s*(\\d+)/);
                        if (m) round = Number(m[1]);
                    }
                }
                if (!round) continue;
                const trs = Array.from(table.querySelectorAll('tbody tr'));
                const horses = [];
                for (const tr of trs) {
                    const tds = Array.from(tr.querySelectorAll('td'));
                    if (tds.length < 4) continue;
                    const nameCell = tds[0].innerText.trim();
                    const mNum = nameCell.match(/^([0-9۰-۹]+)/);
                    const num = mNum ? Number(mNum[1].replace(/[۰-۹]/g, d => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d))) : null;
                    const name = nameCell.replace(/^[0-9۰-۹]+/, '').trim();
                    
                    const weightText = tds[2]?.innerText || '';
                    const weightM = weightText.match(/([0-9۰-۹]+)/);
                    const weight = weightM ? Number(weightM[1].replace(/[۰-۹]/g, d => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d))) : null;
                    
                    const perfText = tds[2]?.innerText || '';
                    const perfM = perfText.match(/([1-5](?:-[1-5])+)/);
                    const perf = perfM ? perfM[1] : null;

                    const jockeyText = tds[3]?.innerText || '';
                    const jockey = clean(jockeyText.split('\\n')[0]);

                    if (num !== null) horses.push({ num, n: name, weight, perf, j: jockey });
                }
                if (horses.length) output[round] = horses;
            }
            return output;
        }""")
        return rows or {}
    except Exception as e:
        print("racecard table scrape failed:", repr(e))
        return {}

# ======================== تحلیل هر دور ========================

def _normalized_inverse_odds(horses, field="pishbar_odd"):
    values = [safe_float(h.get(field)) for h in horses]
    valid = [1.0 / x if x is not None and x > 1.0 else 0.0 for x in values]
    total = sum(valid)
    if total <= 0 or sum(x > 0 for x in valid) < 2:
        return [None] * len(horses)
    return [(x / total) if x > 0 else None for x in valid]

def _normalized_percentages(horses, field="survey_percent"):
    vals = [safe_float(h.get(field)) for h in horses]
    if sum(x is not None and x > 0 for x in vals) < 2:
        return [None] * len(horses)
    clean = [max(0.0, x) if x is not None else 0.0 for x in vals]
    total = sum(clean)
    if total <= 0:
        return [None] * len(horses)
    return [(x / total) if vals[i] is not None else None for i, x in enumerate(clean)]

def _has_stats_signal(horses):
    return any(safe_float(h.get("starts")) and safe_float(h.get("starts")) > 0 for h in horses)

def _history_score(horse):
    form = decayed_form(horse.get("perf"))
    starts = safe_float(horse.get("starts"))
    wins = safe_float(horse.get("p1"))
    seconds = safe_float(horse.get("p2"))
    thirds = safe_float(horse.get("p3"))
    career = 0.0
    if starts and starts > 0:
        career = (
            0.55 * ((wins or 0) + 1.0) / (starts + 4.0)
            + 0.30 * ((seconds or 0) + 1.0) / (starts + 4.0)
            + 0.15 * ((thirds or 0) + 1.0) / (starts + 4.0)
        )
    jockey = jockey_score(horse.get("j", "")) / 10.0
    return 0.58 * form + 0.27 * career + 0.15 * jockey

def _has_form_signal(horses):
    for h in horses:
        perf = str(h.get("perf") or "").strip()
        if perf and perf != "ناموجود" and re.search(r"(?:^|-)\s*[1-5](?:\s*-|$)", perf):
            return True
        if clean_text(h.get("j", "")) not in ("", "نامشخص", "ناموجود") and jockey_score(h.get("j", "")) > 0:
            return True
    return False

def analyze_horses(horses):
    if not horses:
        raise ValueError("فهرست اسب‌ها خالی است.")
    horses = [dict(h) for h in horses if not h.get("scratched")]
    if len(horses) < 2:
        raise ValueError("برای تحلیل حداقل دو اسب فعال لازم است.")

    raw_scores = [_history_score(h) for h in horses]
    has_form = _has_form_signal(horses)
    has_stats = _has_stats_signal(horses)

    market = _normalized_inverse_odds(horses, "pishbar_odd")
    survey = _normalized_percentages(horses, "survey_percent")
    has_market = any(x is not None and x > 0 for x in market)
    has_survey = any(x is not None and x > 0 for x in survey)

    if not (has_form or has_stats or has_market or has_survey):
        return {
            "horses": [], "w": None, "p": None, "s": None,
            "q": None, "q_candidates": [], "su": None, "qs": "N/A",
            "conf": "⚠️ پایین",
            "market_available": False, "survey_available": False,
            "model_signal": False, "sources": {}
        }

    if has_form or has_stats:
        base = power_probs([max(0.02, x) for x in raw_scores], power=1.65)
    else:
        base = [1.0 / len(horses)] * len(horses)

    if has_market and has_survey and (has_form or has_stats):
        final = [
            (0.58 * (market[i] or 0) + 0.14 * (survey[i] or 0) + 0.28 * base[i])
            for i in range(len(horses))
        ]
    elif has_market and (has_form or has_stats):
        final = [(0.68 * (market[i] or 0) + 0.32 * base[i]) for i in range(len(horses))]
    elif has_market and has_survey:
        final = [(0.82 * (market[i] or 0) + 0.18 * (survey[i] or 0)) for i in range(len(horses))]
    elif has_market:
        final = [(market[i] or 0) for i in range(len(horses))]
    elif has_survey and (has_form or has_stats):
        final = [(0.55 * (survey[i] or 0) + 0.45 * base[i]) for i in range(len(horses))]
    elif has_survey:
        final = [(survey[i] or 0) for i in range(len(horses))]
    else:
        final = base[:]

    total = sum(final) or 1.0
    final = [x / total for x in final]

    for i, h in enumerate(horses):
        h["market_prob"] = (market[i] or 0) * 100 if has_market else None
        h["survey_prob"] = (survey[i] or 0) * 100 if has_survey else None
        h["form_prob"] = base[i] * 100
        h["model_prob"] = final[i] * 100
        h["edge"] = h["form_prob"] - h["market_prob"] if h["market_prob"] is not None and (has_form or has_stats) else None
        h["win_fair_odd"] = round(1.0 / base[i], 2) if base[i] > 0 else None
        h["place_prob"] = place_probability(final, i, 3) * 100
        independent_place = place_probability(base, i, 3) * 100
        h["form_place_prob"] = independent_place
        h["place_fair_odd"] = round(100.0 / h["place_prob"], 2) if h["place_prob"] > 0 else None
        win_odd = safe_float(h.get("pishbar_odd"))
        place_odd = safe_float(h.get("paybar_odd"))
        h["win_ev"] = (base[i] * win_odd - 1.0) * 100 if win_odd and win_odd > 1 and (has_form or has_stats) else None
        h["place_ev"] = (independent_place / 100.0 * place_odd - 1.0) * 100 if place_odd and place_odd > 1 and (has_form or has_stats) else None

    ranked = sorted(horses, key=lambda x: x["model_prob"], reverse=True)

    if len(ranked) > 1 and abs(ranked[0]["model_prob"] - ranked[-1]["model_prob"]) < 0.01:
        return {
            "horses": [], "w": None, "p": None, "s": None,
            "q": None, "q_candidates": [], "su": None, "qs": "N/A",
            "conf": "⚠️ پایین",
            "market_available": has_market, "survey_available": has_survey,
            "model_signal": has_form or has_stats, "sources": {}
        }

    probs = [h["model_prob"] / 100.0 for h in ranked]
    q_candidates = []
    for i, j in itertools.combinations(range(len(ranked)), 2):
        qp = quinella_prob(probs, i, j)
        q_candidates.append({
            "h1": ranked[i], "h2": ranked[j],
            "prob": qp * 100,
            "fair_odd": round(1.0 / qp, 2) if qp > 0 else None,
        })
    q_candidates.sort(key=lambda x: x["prob"], reverse=True)

    outsiders = [h for h in ranked[2:] if h["model_prob"] >= 4.0]
    if not outsiders:
        outsiders = ranked[2:] or ranked[-1:]

    sources = {"market": has_market, "survey": has_survey, "form": has_form, "stats": has_stats}
    return {
        "horses": ranked, "w": ranked[0], "p": ranked[1], "s": ranked[2] if len(ranked) > 2 else ranked[1],
        "q": q_candidates[0] if q_candidates else None, "q_candidates": q_candidates,
        "su": outsiders[0],
        "qs": f"{outsiders[0]['num']}-{outsiders[0]['n']} + {outsiders[1]['num']}-{outsiders[1]['n']}" if len(outsiders) > 1 else "N/A",
        "conf": get_confidence_level(ranked, sources),
        "market_available": has_market, "survey_available": has_survey,
        "model_signal": has_form or has_stats, "sources": sources,
    }

async def save_to_history(res_dict, round_no):
    if not res_dict or not res_dict.get("w"):
        return
    raw = await get_github_var("BOT_HISTORY", "[]")
    try:
        history = json.loads(raw)
    except Exception:
        history = []
    q = res_dict.get("q")
    entry = {
        "date": datetime.now().strftime("%Y-%m-%d %H:%M"), "round": round_no,
        "win": f"{res_dict['w']['num']}-{res_dict['w']['n']}",
        "quinella": f"{q['h1']['num']}-{q['h1']['n']} + {q['h2']['num']}-{q['h2']['n']}" if q else "ناموجود",
        "confidence": res_dict["conf"],
    }
    history.insert(0, entry)
    await set_github_var("BOT_HISTORY", json.dumps(history[:5], ensure_ascii=False))

# ======================== منو و پنل مدیریت ========================

def get_main_menu(chat_id):
    keyboard = []
    if str(chat_id) == MY_ID:
        keyboard.append([InlineKeyboardButton("🟢 روشن", callback_data="on"), InlineKeyboardButton("🔴 خاموش", callback_data="off")])

    keyboard.extend([
        [InlineKeyboardButton("🏁 دور ۱", callback_data="r1"), InlineKeyboardButton("🏁 دور ۲", callback_data="r2"), InlineKeyboardButton("🏁 دور ۳", callback_data="r3")],
        [InlineKeyboardButton("🏁 دور ۴", callback_data="r4"), InlineKeyboardButton("🏁 دور ۵", callback_data="r5"), InlineKeyboardButton("🏁 دور ۶", callback_data="r6")],
        [InlineKeyboardButton("🏁 دور ۷", callback_data="r7"), InlineKeyboardButton("📊 تحلیل کل", callback_data="rall")],
        [InlineKeyboardButton("🟢 دوقلوی امن", callback_data="q_safe"), InlineKeyboardButton("💎 دوقلوی ارزش", callback_data="q_value"), InlineKeyboardButton("🍀 دوقلوی شانسی", callback_data="q_lucky")],
        [InlineKeyboardButton("💎 شکار ارزش", callback_data="value"), InlineKeyboardButton("📜 سابقه تحلیل‌ها", callback_data="history")],
        [InlineKeyboardButton("🎯 ۶ پره", callback_data="ml_6"), InlineKeyboardButton("🎯 ۵ پره", callback_data="ml_5")],
        [InlineKeyboardButton("🎯 ۳ پره اول", callback_data="ml_3a"), InlineKeyboardButton("🎯 ۳ پره دوم", callback_data="ml_3b")],
        [InlineKeyboardButton("🎲 اسب شگفتی", callback_data="sur_h"), InlineKeyboardButton("🔥 دوقلوی شگفتی", callback_data="sur_d")],
        [InlineKeyboardButton("💰 تعیین مبلغ شرط", callback_data="bet_set")],
        [InlineKeyboardButton("⏰ تنظیم یادآوری", callback_data="rem_start")],
        [InlineKeyboardButton("💳 خرید اشتراک / تمدید", callback_data="buy_sub"), InlineKeyboardButton("👤 وضعیت اشتراک من", callback_data="my_status")],
        [InlineKeyboardButton("🎁 دعوت از دوستان", callback_data="invite")],
        [InlineKeyboardButton("🌤 وضعیت هوا", callback_data="weather"), InlineKeyboardButton("📖 راهنمای نمادها", callback_data="help_symbols")],
        [InlineKeyboardButton("📞 ارتباط با مدیر", callback_data="admin_contact")],
    ])
    if str(chat_id) == MY_ID:
        keyboard.append([InlineKeyboardButton("👑 پنل مدیریت", callback_data="admin_help")])
    return InlineKeyboardMarkup(keyboard)

async def cmd_admin_panel(chat_id, c):
    enabled = await get_github_var("AUTO_UPDATE", "true")
    users = await get_allowed_users_dict()
    bet = c.user_data.get("bet_amount", 0)
    status = "🟢 روشن" if enabled.lower() == "true" else "🔴 خاموش"
    msg = f"👑 <b>پنل مدیریت</b>\n━━━━━━━━━━━━━━\n⚙️ وضعیت: {status}\n💰 سرمایه ثبت‌شده: {bet:,} تومان\n\n👥 <b>کاربران VIP:</b>"
    kb = [[InlineKeyboardButton("🔄 بروزرسانی", callback_data="admin_refresh")]]
    now = datetime.now()
    if not users:
        kb.append([InlineKeyboardButton("لیست خالی است", callback_data="ignore")])
    for uid, exp in users.items():
        try:
            dt = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S")
            left = (dt - now).days
            status_txt = f"{left} روز مانده" if left >= 0 else "منقضی"
        except Exception:
            status_txt = "نامشخص"
        name = str(uid)
        try:
            info = await c.bot.get_chat(int(uid))
            name = info.first_name or name
        except Exception:
            pass
        kb.append([InlineKeyboardButton(f"👤 {html.escape(str(name))} ({status_txt})", callback_data="ignore")])
        kb.append([
            InlineKeyboardButton("➕ تمدید ۳۰ روز", callback_data=f"adm_ren_{uid}_30"),
            InlineKeyboardButton("🚫 لغو", callback_data=f"adm_can_{uid}"),
            InlineKeyboardButton("❌ حذف", callback_data=f"adm_del_{uid}"),
        ])
    await c.bot.send_message(chat_id, msg, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

# ======================== اجرای تحلیل‌ها ========================

async def api_get_json(pg, path):
    url = API_BASE + path
    response = await pg.context.request.get(url, timeout=35000)
    if not response.ok:
        text = ""
        try: text = (await response.text())[:200]
        except Exception: pass
        raise RuntimeError(f"API {response.status}: {path} | {text}")
    try:
        payload = await response.json()
    except Exception as exc:
        text = ""
        try: text = (await response.text())[:200]
        except Exception: pass
        raise RuntimeError(f"پاسخ JSON نامعتبر از {path} | {text}") from exc
    if isinstance(payload, dict) and payload.get("success") is False:
        raise RuntimeError(f"API پاسخ success=false داد: {path}")
    return payload

def _api_data(payload):
    return payload.get("data", payload) if isinstance(payload, dict) else {}

def _odds_by_runner(odds_payload):
    data = _api_data(odds_payload)
    odds = data.get("odds", data)
    result = {}
    if not isinstance(odds, dict):
        return result
    for market_name in ("pishbar", "miyanbar", "paybar"):
        market = odds.get(market_name) or {}
        if not isinstance(market, dict):
            continue
        for key, item in market.items():
            if not isinstance(item, dict):
                continue
            runner = safe_int(item.get("runnerId", key))
            odd = safe_float(item.get("odd"))
            if runner is None or odd is None or odd <= 1:
                continue
            result.setdefault(runner, {})[market_name] = odd
    return result

def _survey_by_runner(survey_payload):
    data = _api_data(survey_payload)
    result = {}
    for item in data.get("statistics", []) if isinstance(data, dict) else []:
        if not isinstance(item, dict):
            continue
        num = safe_int(item.get("horse_num"))
        percent = safe_float(item.get("percent"))
        if num is not None and percent is not None:
            result[num] = percent
    return result

async def fetch_api_races(pg):
    debug_info = {}
    days_payload = await api_get_json(pg, "/races/days?limit=50&offset=0&has_races=true")
    days = _api_data(days_payload).get("race_days", [])
    if not days:
        days_payload = await api_get_json(pg, "/races/days?featured=true&limit=50")
        days = _api_data(days_payload).get("race_days", [])
    if not days:
        raise RuntimeError("روز مسابقه از API دریافت نشد")

    today = datetime.now().strftime("%Y-%m-%d")
    # همه روزهایی که مسابقه دارند یا featured هستند یا تاریخ >= امروز دارند
    candidates = [d for d in days if d.get("races") or d.get("featured")]
    if not candidates:
        candidates = days

    def day_key(d):
        date_s = str(d.get("date") or "")[:10]
        is_featured = 1 if d.get("featured") else 0
        is_future = 1 if date_s >= today else 0
        return (is_featured, is_future, date_s)

    # همه کاندیدها را به ترتیب اولویت امتحان کن تا اولین روزی که اسب دارد پیدا شود
    ordered = sorted(candidates, key=day_key, reverse=True)
    debug_info["days_total"] = len(days)
    debug_info["candidates"] = len(ordered)

    chosen_day = None
    chosen_code = None
    chosen_races = None
    for day in ordered:
        id_dict = day.get("id", {})
        code = safe_int(id_dict.get("code")) if isinstance(id_dict, dict) else None
        if code is None:
            continue
        try:
            race_payload = await api_get_json(pg, f"/races/racecard?day_id={code}")
            race_data = _api_data(race_payload)
            api_races = race_data.get("races", [])
            if api_races:
                chosen_day = day
                chosen_code = code
                chosen_races = api_races
                break
        except Exception as e:
            print(f"[DEBUG] racecard day {code} failed: {e}")
            continue

    if not chosen_day:
        raise RuntimeError(f"هیچ روزی جدول مسابقه نداشت (days={debug_info.get('days_total',0)})")

    id_dict = chosen_day.get("id", {})
    day_city = clean_text(id_dict.get("name")) if isinstance(id_dict, dict) else "نامشخص"
    day_date = clean_text(chosen_day.get("date", ""))

    global RACE_DAY_INFO
    RACE_DAY_INFO = {"city": day_city, "date": day_date}

    all_data = {}
    sem = asyncio.Semaphore(4)

    async def enrich(race):
        rid = safe_int(race.get("id"))
        rno = safe_int(race.get("number"))
        if rid is None or rno is None:
            return rno, []
        async with sem:
            odds_task = api_get_json(pg, f"/pools/race/{rid}/odds")
            survey_task = api_get_json(pg, f"/races/{rid}/survey-statistics")
            odds_payload, survey_payload = await asyncio.gather(odds_task, survey_task, return_exceptions=True)
        odds_map = _odds_by_runner(odds_payload) if not isinstance(odds_payload, Exception) else {}
        survey_map = _survey_by_runner(survey_payload) if not isinstance(survey_payload, Exception) else {}
        entries = []
        horses_list = race.get("race_horses") or race.get("horses") or race.get("runners") or race.get("entries") or []
        for runner in horses_list:
            num = safe_int(runner.get("number"))
            if num is None:
                continue
            runner_id = safe_int(runner.get("id"))
            horse_odds = odds_map.get(num) or odds_map.get(runner_id) or {}
            entries.append({
                "num": num, "n": clean_text(runner.get("horse_name") or runner.get("name") or f"اسب {num}"),
                "race_id": rid, "horse_id": runner_id,
                "external_id": clean_text(runner.get("external_id") or ""),
                "scratched": bool(runner.get("scratched")), "not_finished": bool(runner.get("not_finished")),
                "pishbar_odd": horse_odds.get("pishbar"), "miyanbar_odd": horse_odds.get("miyanbar"), "paybar_odd": horse_odds.get("paybar"),
                "survey_percent": survey_map.get(num),
                "weight": None, "ior": None, "perf": "ناموجود", "j": "نامشخص",
            })
        return rno, entries

    results = await asyncio.gather(*(enrich(r) for r in chosen_races))
    for rno, entries in results:
        if rno is not None and entries:
            all_data[rno] = entries
    return all_data

async def fetch_races_for_chat(chat_id, c):
    global SITE_WEATHER_CACHE, RACE_DAY_INFO
    SITE_WEATHER_CACHE = None
    RACE_DAY_INFO = {}
    if not all([A, D, U]):
        await c.bot.send_message(chat_id, "⚠️ اطلاعات ورود سایت در تنظیمات ربات کامل نیست.")
        return None
    
    browser = None
    try:
        async with ap() as p:
            browser, context = await make_browser_context(p)
            pg = await context.new_page()
            
            success = False
            last_error = None
            for attempt in range(3):
                try:
                    if attempt == 0:
                        await pg.goto(SITE_URL, timeout=60000, wait_until="domcontentloaded")
                    elif attempt == 1:
                        await pg.goto(SITE_URL, timeout=60000, wait_until="commit")
                    else:
                        await pg.goto(SITE_URL, timeout=75000, wait_until="load")
                    success = True
                    break
                except Exception as e:
                    last_error = e
                    print(f"Navigation attempt {attempt + 1} failed: {e}")
                    await asyncio.sleep(3)

            if not success:
                await c.bot.send_message(chat_id, f"❌ اتصال به سایت پس از ۳ تلاش ناموفق بود.\nخطا: <code>{html.escape(str(last_error)[:500])}</code>", parse_mode="HTML")
                return None
                
            await pg.wait_for_timeout(3000)
            body = clean_text(await pg.locator("body").inner_text())
            if "ورود" in body[:500] or "login" in body[:500].lower():
                await c.bot.send_message(chat_id, "⚠️ نشست ورود سایت منقضی شده است.")
                return None

            races = {}
            api_error_msg = None
            try:
                races = await fetch_api_races(pg)
                print(f"[DEBUG] API races count: {len(races)} -> {sorted(races.keys())}")
            except Exception as api_error:
                api_error_msg = str(api_error)
                print(f"[DEBUG] API failed, using fallback: {api_error}")

            # همیشه برای غنی‌سازی وزن/فرم از racecard table استفاده کن
            try:
                table_data = await fetch_racecard_table(pg)
                print(f"[DEBUG] racecard table rounds: {list(table_data.keys())}")
                if table_data:
                    for rno, horses in table_data.items():
                        if rno not in races or not races[rno]:
                            races[rno] = horses
                        else:
                            existing_by_num = {h['num']: h for h in races[rno]}
                            for th in horses:
                                if th['num'] in existing_by_num:
                                    existing_by_num[th['num']]['n'] = th.get('n') or existing_by_num[th['num']]['n']
                                    existing_by_num[th['num']]['weight'] = th.get('weight') or existing_by_num[th['num']]['weight']
                                    existing_by_num[th['num']]['perf'] = th.get('perf') or existing_by_num[th['num']]['perf']
                                    existing_by_num[th['num']]['j'] = th.get('j') or existing_by_num[th['num']]['j']
            except Exception as table_err:
                print("Racecard table enrichment skipped:", repr(table_err))

            if not races:
                try:
                    await pg.goto(SITE_URL, timeout=75000, wait_until="domcontentloaded")
                    await pg.wait_for_timeout(2000)
                    dom_races = await get_all_races(pg)
                    print(f"[DEBUG] DOM races count: {len(dom_races)} -> {sorted(dom_races.keys())}")
                    for rno, horses in dom_races.items():
                        if rno not in races or not races[rno]:
                            races[rno] = horses
                except Exception as dom_error:
                    print("DOM enrichment skipped:", repr(dom_error))

            if not races:
                msg = "⚠️ داده‌ای دریافت نشد."
                if api_error_msg:
                    msg += f"\nخطای API: <code>{html.escape(api_error_msg[:400])}</code>"
                msg += f"\nمتن صفحه: <code>{html.escape(body[:300])}</code>"
                await c.bot.send_message(chat_id, msg, parse_mode="HTML")
                return None

            return races
    except Exception as e:
        await c.bot.send_message(chat_id, f"❌ دریافت جدول ناموفق بود:\n<code>{html.escape(str(e)[:800])}</code>", parse_mode="HTML")
        return None
    finally:
        if browser:
            await browser.close()

def format_round_result(round_no, res, detailed=False):
    if not res.get("w"):
        return (
            f"\n🏁 <b>دور R{round_no}</b>\n"
            f"━━━━━━━━━━━━━━\n"
            f"⚠️ <b>داده‌های کافی برای تحلیل این دور وجود ندارد.</b>\n"
            f"ربات نمی‌تواند پیش‌بر، میان‌بر و پی‌بر را مشخص کند.\n"
            f"لطفاً کمی بعد مجدداً تلاش کنید.\n"
            f"━━━━━━━━━━━━━━\n"
        )
    
    w, p, s = res["w"], res["p"], res["s"]
    has_data = res.get("market_available") or res.get("survey_available") or res.get("model_signal")
    probs = [round(h["model_prob"], 1) for h in res["horses"]]
    
    if not has_data and not probs:
        return (
            f"\n🏁 <b>دور R{round_no}</b>\n"
            f"━━━━━━━━━━━━━━\n"
            f"⚠️ <b>داده‌های این دور هنوز کامل منتشر نشده است.</b>\n"
            f"ربات نمی‌تواند با اطمینان پیش‌بر، میان‌بر و پی‌بر را مشخص کند.\n"
            f"لطفاً کمی بعد مجدداً تلاش کنید.\n"
            f"━━━━━━━━━━━━━━\n"
        )

    msg = (
        f"\n🏁 <b>تحلیل دور R{round_no}</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"🥇 <b>پیش‌بر:</b>  <code>{w['num']}-{html.escape(str(w['n']))}</code>  <b>({w['model_prob']:.1f}٪)</b>\n"
        f"🥈 <b>میان‌بر:</b>  <code>{p['num']}-{html.escape(str(p['n']))}</code>  <b>({p['model_prob']:.1f}٪)</b>\n"
        f"🥉 <b>پی‌بر:</b>  <code>{s['num']}-{html.escape(str(s['n']))}</code>  <b>({s['model_prob']:.1f}٪)</b>\n"
        f"━━━━━━━━━━━━━━\n"
    )
    
    if res["q"]:
        q = res["q"]
        msg += f"👥 <b>دوقلوی اصلی:</b>  <code>{q['h1']['num']}-{html.escape(str(q['h1']['n']))} + {q['h2']['num']}-{html.escape(str(q['h2']['n']))}</code>  <b>({q['prob']:.1f}٪)</b>\n"
    else:
        msg += "👥 <b>دوقلوی اصلی:</b> ناموجود\n"
        
    msg += f"🎯 <b>اطمینان تحلیل:</b> {res['conf']}\n"
    
    if not res.get("model_signal"):
        msg += "ℹ️ <i>سابقه فرم/چابکسوار کامل نبود؛ احتمال‌ها ترکیبی از ضرایب و مشارکت هستند.</i>\n"
    if not res["market_available"]:
        msg += "ℹ️ <i>ضرایب پیش‌بر کامل دریافت نشد.</i>\n"
    
    if detailed:
        msg += "\n📊 <b>رتبه‌بندی اسب‌ها:</b>\n"
        msg += "━━━━━━━━━━━━━━\n"
        for rank, h in enumerate(res["horses"], 1):
            model_p = f"{h['model_prob']:.1f}%"
            odd_win = f"{safe_float(h.get('pishbar_odd')):.2f}" if safe_float(h.get('pishbar_odd')) else "—"
            odd_place = f"{safe_float(h.get('paybar_odd')):.2f}" if safe_float(h.get('paybar_odd')) else "—"
            ev_win = f"{h['win_ev']:+.1f}%" if h.get('win_ev') is not None else "—"
            form = html.escape(str(h.get('perf') or '—'))
            jockey = html.escape(str(h.get('j') or 'نامشخص'))
            jockey_display = "❓ نامشخص" if jockey == 'نامشخص' else f"🏇 {jockey}"
            
            msg += (
                f"\n<b>{rank}. شماره {h['num']} - {html.escape(str(h['n']))}</b>\n"
                f"   🎯 مدل: <code>{model_p}</code> | 📈 ارزش: <code>{ev_win}</code>\n"
                f"   💰 ضریب برد: <code>{odd_win}</code> | 💰 ضریب مکان: <code>{odd_place}</code>\n"
                f"   📜 فرم: <code>{form}</code> | ⚖️ وزن: {h.get('weight', '—')}\n"
                f"   {jockey_display}\n"
            )
            if h.get('ior') is not None and h.get('ior') != 0:
                msg += f"   📊 IOR: {h.get('ior')}\n"
            msg += "   ─────\n"
            
    return msg + "━━━━━━━━━━━━━━\n"

async def process_odds(chat_id, c, specific_round=None, all_rounds=False, bet_amount=None, is_reminder=False):
    if (await get_github_var("AUTO_UPDATE", "true")).lower() == "false" and not is_reminder:
        return await c.bot.send_message(chat_id, "🛑 ربات توسط مدیریت خاموش شده است.")
    if not is_reminder:
        await c.bot.send_message(chat_id, "⏳ در حال دریافت و تحلیل جدول مسابقات...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races:
        return
    available = sorted(races.keys())
    if specific_round is not None:
        selected = [specific_round] if specific_round in races else []
    elif all_rounds:
        selected = available
    else:
        selected = []

    if not selected:
        await c.bot.send_message(chat_id, "⚠️ دور درخواستی در جدول فعلی وجود ندارد.\n" f"دورهای موجود: {', '.join('R'+str(x) for x in available)}")
        return

    msg = ""
    if RACE_DAY_INFO.get("city"):
        full_date = format_full_date(RACE_DAY_INFO.get("date", ""))
        msg += f"📍 <b>میدان:</b> {RACE_DAY_INFO['city']}\n"
        msg += f"📅 <b>تاریخ:</b> {full_date}\n"
        msg += "━━━━━━━━━━━━━━━━━━━━\n"

    for r in selected:
        try:
            res = analyze_horses([dict(x) for x in races[r]])
            msg += format_round_result(r, res, detailed=(specific_round is not None))
            if specific_round is not None and res.get("w"):
                await save_to_history(res, r)
        except Exception as e:
            msg += f"\n🏁 دور R{r}: ⚠️ تحلیل نشد ({clean_text(e)})\n"
    msg += "\n⚠️ تحلیل آماری تضمین نتیجه نیست."
    await send_long_message(c, chat_id, msg)


async def process_quinellas(chat_id, c, variant_type):
    titles = {"q_safe": "🟢 دوقلوی با احتمال بالاتر", "q_value": "💎 دوقلوی ارزش (نیازمند ضریب واقعی)", "q_lucky": "🍀 دوقلوی پرریسک"}
    await c.bot.send_message(chat_id, "⏳ در حال بررسی دوقلوها...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races: return
    msg = f"<b>{titles[variant_type]}</b>\n━━━━━━━━━━━━━━\n"
    found = False
    for r in sorted(races):
        try:
            res = analyze_horses(races[r])
            if not res.get("w"): continue
            candidates = res["q_candidates"]
            if not candidates: continue
            chosen = candidates[0] if variant_type in ("q_safe", "q_value") else min([x for x in candidates if x["h1"]["model_prob"] < 35 or x["h2"]["model_prob"] < 35] or candidates[-1:], key=lambda x: x["prob"])
            found = True
            msg += f"\n🏁 <b>دور R{r}</b>\n👥 {chosen['h1']['num']}-{html.escape(str(chosen['h1']['n']))} + {chosen['h2']['num']}-{html.escape(str(chosen['h2']['n']))}\n📊 احتمال: {chosen['prob']:.1f}% | ضریب منصفانه: {chosen['fair_odd']}\n"
            if variant_type == "q_value": msg += "⚠️ ضریب پرداخت دوقلو تأیید نشده است.\n"
            msg += "━━━━━━━━━━━━━━\n"
        except Exception as e:
            msg += f"\n🏁 دور R{r}: قابل تحلیل نیست.\n"
    if not found: msg += "\nداده کافی وجود ندارد."
    await send_long_message(c, chat_id, msg)


async def process_multileg(chat_id, c, leg_type, bet_amount=None):
    await c.bot.send_message(chat_id, "⏳ در حال ساخت ترکیب پره‌ها...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races: return
    available = sorted(races)
    count = {"ml_6": 6, "ml_5": 5, "ml_3a": 3, "ml_3b": 3}.get(leg_type)
    if not count: return
    selected = available[:count] if leg_type == "ml_3a" else available[-count:]
    title = {"ml_6": "۶ پره", "ml_5": "۵ پره", "ml_3a": "۳ پره اول", "ml_3b": "۳ پره آخر"}[leg_type]
    if len(selected) < count: await c.bot.send_message(chat_id, f"⚠️ فقط {len(selected)} دور موجود است.")
    details, picks = [], []
    for r in selected:
        try:
            res = analyze_horses(races[r])
            if not res.get("w"):
                details.append(f"R{r}: داده کافی نیست")
                continue
            h = res["w"]
            picks.append(f"R{r}: {h['num']}-{h['n']}")
            details.append(f"R{r}: {h['num']}-{html.escape(str(h['n']))} ({h['model_prob']:.1f}%)")
        except Exception:
            details.append(f"R{r}: تحلیل نشد")
    msg = f"🎯 <b>ترکیب {title}</b>\n\n" + "\n".join(details) + ("\n\n<code>" + " | ".join(picks) + "</code>" if picks else "") + "\n\n⚠️ احتمال برد تضمینی نیست."
    await send_long_message(c, chat_id, msg)


async def process_surprises(chat_id, c, mode, bet_amount=None):
    await c.bot.send_message(chat_id, "⏳ در حال بررسی گزینه‌های شگفتی...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races: return
    title = "🎲 اسب شگفتی" if mode == "sur_h" else "🔥 دوقلوی شگفتی"
    msg = f"<b>{title}</b>\n━━━━━━━━━━━━━━\n"
    found = False
    for r in sorted(races):
        try:
            res = analyze_horses(races[r])
            if not res.get("w"): continue
            if mode == "sur_h":
                candidates = [h for h in res["horses"][2:] if h["model_prob"] >= 3.0] or res["horses"][2:]
                if not candidates: continue
                h = max(candidates, key=lambda x: (x.get("win_ev") or -999, x["model_prob"]))
                msg += f"\u200f\n🏁 دور R{r}: {h['num']}-{html.escape(str(h['n']))} ({h['model_prob']:.1f}%)" + (f" | EV {h['win_ev']:+.1f}%" if h.get("win_ev") is not None else "") + "\n"
            else:
                pair = res["q_candidates"][-1] if res["q_candidates"] else None
                if pair: 
                    msg += f"\u200f\n🏁 دور R{r}: {pair['h1']['num']}-{pair['h1']['n']} + {pair['h2']['num']}-{pair['h2']['n']} | احتمال {pair['prob']:.1f}%\n"
                else: continue
            found = True
        except Exception:
            pass
    if not found: msg += "\nداده کافی وجود ندارد."
    msg += "\n\n⚠️ گزینه‌های شگفتی پرریسک‌اند."
    await send_long_message(c, chat_id, msg)


async def process_value_bets(chat_id, c, bet_amount=None):
    if (await get_github_var("AUTO_UPDATE", "true")).lower() == "false": return await c.bot.send_message(chat_id, "🛑 ربات خاموش است.")
    await c.bot.send_message(chat_id, "⏳ در حال بررسی ارزش واقعی ضرایب...")
    races = await fetch_races_for_chat(chat_id, c)
    if not races: return
    msg = "💎 <b>شکار ارزش (EV)</b>\n━━━━━━━━━━━━━━\n"
    found = False
    for r in sorted(races):
        try:
            res = analyze_horses(races[r])
            if not res.get("w"): continue
            candidates = []
            for h in res["horses"]:
                if h.get("win_ev") is not None and h["win_ev"] >= 5: candidates.append(("برد", h, h["win_ev"], h.get("pishbar_odd")))
                if h.get("place_ev") is not None and h["place_ev"] >= 5: candidates.append(("مکان", h, h["place_ev"], h.get("paybar_odd")))
            if candidates:
                found = True
                msg += f"\n🏁 <b>دور R{r}</b>\n"
                for market_name, h, ev, odd in sorted(candidates, key=lambda x: x[2], reverse=True)[:5]:
                    msg += f"💎 {market_name}: {h['num']}-{html.escape(str(h['n']))} | ضریب {safe_float(odd):.2f} | EV {ev:+.1f}% | احتمال مستقل {h['form_prob']:.1f}%\n"
        except Exception:
            pass
    if not found: msg += "\n⚠️ گزینه‌ای با ارزش پیدا نشد."
    msg += "\n\nℹ️ EV برآوردی است و تضمین سود نیست."
    await send_long_message(c, chat_id, msg)


# ======================== تاریخچه و یادآوری ========================

async def cmd_history(chat_id, c):
    try: history = json.loads(await get_github_var("BOT_HISTORY", "[]"))
    except Exception: history = []
    if not history: return await c.bot.send_message(chat_id, "📜 تاریخچه‌ای ثبت نشده است.")
    msg = "📜 <b>۵ تحلیل آخر</b>\n\n"
    for item in history[:5]:
        msg += f"📅 {item.get('date','') } | دور {item.get('round','')}\n🥇 {html.escape(str(item.get('win','')))}\n👥 {html.escape(str(item.get('quinella','')))}\n🎯 {item.get('confidence','')}\n━━━━━━━━━━━━━━\n"
    await send_long_message(c, chat_id, msg)


async def check_expirations(bot):
    await asyncio.sleep(60)
    while True:
        try:
            users = await get_allowed_users_dict()
            now = datetime.now()
            for uid, exp in users.items():
                try:
                    dt = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S")
                    if 0 <= (dt - now).total_seconds() <= 48 * 3600: await bot.send_message(int(uid), "⚠️ اشتراک شما کمتر از دو روز دیگر منقضی می‌شود.")
                except Exception: pass
        except Exception as e: print("expiration check:", e)
        await asyncio.sleep(3600)


async def run_reminder(chat_id, c, round_no, delay_minutes):
    await asyncio.sleep(delay_minutes * 60)
    if not await is_premium(chat_id): return await c.bot.send_message(chat_id, "⏰ زمان یادآوری رسید، اما اشتراک فعال نیست.")
    await c.bot.send_message(chat_id, f"⏰ یادآوری تحلیل دور {round_no}")
    await process_odds(chat_id, c, specific_round=round_no, bet_amount=c.user_data.get("bet_amount"), is_reminder=True)


# ======================== دستورات مدیریت ========================

async def cmd_approve(u: Update, c: C):
    if str(u.effective_user.id if u.effective_user else u.effective_chat.id) != MY_ID: return
    try:
        _, target, days = u.message.text.split()[:3]
        days = int(days)
        expiry = await add_vip_days(target, days)
        await u.message.reply_text(f"✅ کاربر <code>{target}</code> برای {days} روز فعال شد.\nانقضا: <code>{expiry}</code>", parse_mode="HTML")
        try: await c.bot.send_message(int(target), f"🎉 اشتراک شما به مدت {days} روز فعال شد.\nانقضا: {expiry}")
        except Exception: pass
    except Exception: await u.message.reply_text("فرمت صحیح:\n<code>/approve 123456789 30</code>", parse_mode="HTML")


async def cmd_remove(u: Update, c: C):
    if str(u.effective_user.id if u.effective_user else u.effective_chat.id) != MY_ID: return
    try:
        target = u.message.text.split()[1]
        users = await get_allowed_users_dict()
        users.pop(target, None)
        ok = await set_github_var("ALLOWED_USERS", json.dumps(users, ensure_ascii=False))
        await u.message.reply_text("✅ حذف شد." if ok else "❌ ذخیره ناموفق بود.")
    except Exception: await u.message.reply_text("فرمت صحیح: /remove 123456789")


async def cmd_broadcast(u: Update, c: C):
    if str(u.effective_user.id if u.effective_user else u.effective_chat.id) != MY_ID: return
    if not c.args: return await u.message.reply_text("متن پیام را بعد از /broadcast بنویسید.")
    users = await get_allowed_users_dict()
    ok = fail = 0
    status = await u.message.reply_text(f"⏳ ارسال به {len(users)} کاربر...")
    for uid in users:
        try:
            await c.bot.send_message(int(uid), html.escape(" ".join(c.args)))
            ok += 1
            await asyncio.sleep(0.08)
        except Exception: fail += 1
    await status.edit_text(f"✅ پایان ارسال\nموفق: {ok}\nناموفق: {fail}")


async def cmd_debug(u: Update, c: C):
    if str(u.effective_user.id if u.effective_user else u.effective_chat.id) != MY_ID: return await u.message.reply_text("⛔ فقط ادمین.")
    browser = None
    try:
        await u.message.reply_text("⏳ در حال بررسی بخش‌های سایت...")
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
                    if req.resource_type not in ("xhr", "fetch"): return
                    headers = await response.all_headers()
                    ctype = headers.get("content-type", "")
                    entry = {"url": response.url, "method": req.method, "status": response.status, "resource_type": req.resource_type, "content_type": ctype}
                    network_log.append(entry)
                    if "json" in ctype.lower() or "text/" in ctype.lower():
                        body = await response.body()
                        if len(body) <= 2_000_000:
                            base = re.sub(r"[^a-zA-Z0-9._-]+", "_", response.url.split("?")[0].split("/")[-1])[:80] or "response"
                            fname = f"{len(network_log):03d}_{base}.txt"
                            with open(os.path.join(dump_dir, fname), "wb") as f: f.write(body)
                            entry["saved_body"] = fname
                except Exception as ex: network_log.append({"url": getattr(response, "url", ""), "error": str(ex)})

            pg.on("response", lambda response: tasks.append(asyncio.create_task(save_response(response))))
            pages = [("home", SITE_URL), ("odds", SITE_URL.rstrip("/") + "/odds"), ("dorei", SITE_URL.rstrip("/") + "/dorei"), ("bets", SITE_URL.rstrip("/") + "/bets"), ("wallet", SITE_URL.rstrip("/") + "/wallet"), ("racecards", RACECARDS_URL), ("live", "https://asbdavani.app/live")]
            for label, url in pages:
                try:
                    await pg.goto(url, timeout=75000, wait_until="domcontentloaded")
                    await pg.wait_for_timeout(3500)
                    with open(os.path.join(dump_dir, label + ".html"), "w", encoding="utf-8") as f: f.write(await pg.content())
                    try:
                        body_text = await pg.locator("body").inner_text(timeout=5000)
                        with open(os.path.join(dump_dir, label + ".txt"), "w", encoding="utf-8") as f: f.write(body_text)
                    except Exception: pass
                except Exception as ex:
                    with open(os.path.join(dump_dir, label + "_ERROR.txt"), "w", encoding="utf-8") as f: f.write(url + "\n" + str(ex))
            if tasks: await asyncio.gather(*tasks, return_exceptions=True)
            with open(os.path.join(dump_dir, "network_requests.json"), "w", encoding="utf-8") as f: json.dump(network_log, f, ensure_ascii=False, indent=2)
            try:
                await pg.goto(SITE_URL, timeout=75000, wait_until="domcontentloaded")
                await pg.wait_for_timeout(3000)
                races = await get_all_races(pg)
                summary = "\n".join(f"R{r}: {len(hs)} اسب - " + "، ".join(x["n"] for x in hs) for r, hs in races.items())
                if summary: await send_long_message(c, u.effective_chat.id, summary)
            except Exception as ex: await u.message.reply_text(f"⚠️ خلاصه جدول: {ex}")
            archive = "asbdavani_debug.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
                for name in os.listdir(dump_dir):
                    full = os.path.join(dump_dir, name)
                    if os.path.isfile(full): zf.write(full, arcname=name)
            with open(archive, "rb") as f: await c.bot.send_document(u.effective_chat.id, document=f, filename=archive, caption="گزارش صفحات سایت و پاسخ‌های fetch/XHR")
    except Exception as e: await u.message.reply_text(f"❌ خطای بررسی سایت: {e}")
    finally:
        if browser: await browser.close()


# ======================== ورودی‌ها و پرداخت ========================

async def handle_photo(u: Update, c: C):
    chat_id = u.effective_chat.id
    if str(chat_id) == MY_ID: return
    name = u.effective_chat.first_name or "کاربر"
    try: await c.bot.forward_message(chat_id=int(MY_ID), from_chat_id=chat_id, message_id=u.message.message_id)
    except Exception: await c.bot.send_message(int(MY_ID), f"⚠️ ارسال خودکار رسید ناموفق بود؛ شناسه کاربر: <code>{chat_id}</code>", parse_mode="HTML")
    await c.bot.send_message(int(MY_ID), f"🔔 رسید جدید\nنام: {name}\nآیدی: <code>{chat_id}</code>\nتأیید: <code>/approve {chat_id} 30</code>", parse_mode="HTML")
    await u.message.reply_text("✅ رسید دریافت شد. پس از بررسی اشتراک فعال می‌شود.")


async def handle_inputs(u: Update, c: C):
    if not u.message or not u.message.text: return
    if c.user_data.get("awaiting_bet"):
        c.user_data["awaiting_bet"] = False
        try:
            amount = int(re.sub(r"[^\d]", "", normalize_digits(u.message.text)))
            if amount < 1000: raise ValueError
            c.user_data["bet_amount"] = amount
            await u.message.reply_text(f"✅ سرمایه ثبت شد: <code>{amount:,}</code> تومان", parse_mode="HTML")
        except Exception: await u.message.reply_text("❌ مبلغ معتبر و حداقل ۱۰۰۰ تومان وارد کنید.")
        return
    if c.user_data.get("awaiting_rem_round"):
        try:
            round_no = int(re.sub(r"[^\d]", "", normalize_digits(u.message.text)))
            if round_no < 1 or round_no > 30: raise ValueError
            c.user_data["rem_round"] = round_no
            c.user_data["awaiting_rem_round"] = False
            c.user_data["awaiting_rem"] = True
            await u.message.reply_text("چند دقیقه دیگر یادآوری کنم؟ (۱ تا ۱۰۰۸۰ دقیقه)")
        except Exception: await u.message.reply_text("شماره دور معتبر نیست؛ عددی بین ۱ تا ۳۰ وارد کنید.")
        return
    if c.user_data.get("awaiting_rem"):
        c.user_data["awaiting_rem"] = False
        try:
            mins = int(re.sub(r"[^\d]", "", normalize_digits(u.message.text)))
            if mins < 1 or mins > 10080: raise ValueError
            round_no = c.user_data.get("rem_round", 1)
            asyncio.create_task(run_reminder(u.effective_chat.id, c, round_no, mins))
            await u.message.reply_text(f"✅ یادآوری برای {mins} دقیقه دیگر تنظیم شد.")
        except Exception: await u.message.reply_text("❌ عددی بین ۱ تا ۱۰۰۸۰ دقیقه وارد کنید.")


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
                try: await c.bot.send_message(int(referrer), f"🎁 دعوت موفق! {REF_REWARD_DAYS} روز هدیه اضافه شد.\n{expiry}")
                except Exception: pass

    users = await get_allowed_users_dict()
    is_new = chat_id != MY_ID and chat_id not in users
    if is_new:
        expiry = (datetime.now() + timedelta(days=TRIAL_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        saved = await set_github_var("ALLOWED_USERS", json.dumps({**users, chat_id: expiry}, ensure_ascii=False))
    
    welcome = (
        "🏇 <b>به ربات تحلیل مسابقات اسب‌دوانی خوش آمدید!</b> 🏇\n"
        "━━━━━━━━━━━━━━━━\n\n"
        "👇 <b>از منوی زیر، تحلیل مورد نظر خود را انتخاب کنید:</b>"
    )
    
    if is_new:
        if saved: welcome += "\n\n🎁 <b>یک روز اشتراک آزمایشی نیز برای شما فعال شد!</b>"
        else: welcome += "\n\n⚠️ ثبت اشتراک آزمایشی انجام نشد. لطفاً با پشتیبانی تماس بگیرید."

    await c.bot.send_message(u.effective_chat.id, welcome, reply_markup=get_main_menu(chat_id), parse_mode="HTML")


# ======================== دکمه‌ها ========================

async def button_callback(u: Update, c: C):
    query = u.callback_query
    await query.answer()
    chat_id = query.message.chat_id
    actor_id = u.effective_user.id if u.effective_user else chat_id
    data = query.data or ""

    premium_buttons = {"r1", "r2", "r3", "r4", "r5", "r6", "r7", "rall", "q_safe", "q_value", "q_lucky", "value", "ml_6", "ml_5", "ml_3a", "ml_3b", "sur_h", "sur_d"}
    if data in premium_buttons and not await is_premium(actor_id):
        return await query.message.reply_text("⛔ دسترسی ویژه مشترکین است. برای تهیه اشتراک از دکمه خرید استفاده کنید.")

    if data in ("on", "off") and str(actor_id) != MY_ID:
        return await query.answer("⛔ دسترسی ندارید.", show_alert=True)

    now = time.time()
    key = f"{chat_id}:{data}"
    if (now - _last_call.get(key, 0) < COOLDOWN and data not in ("bet_set", "admin_refresh", "help_symbols", "admin_contact") and not data.startswith(("rem_", "adm_"))):
        remain = int(COOLDOWN - (now - _last_call.get(key, 0)))
        return await query.answer(f"⏳ {remain} ثانیه صبر کنید.", show_alert=True)
    _last_call[key] = now

    if data == "buy_sub":
        if not CARD_NUMBER or not CARD_HOLDER: return await query.message.reply_text("⚠️ اطلاعات پرداخت هنوز تنظیم نشده است.")
        await query.message.reply_text(f"💳 اشتراک ویژه\nمبلغ: {html.escape(SUB_PRICE)} تومان\nشماره کارت: <code>{html.escape(CARD_NUMBER)}</code>\nبه نام: {html.escape(CARD_HOLDER)}\n\nپس از پرداخت، تصویر رسید را ارسال کنید.", parse_mode="HTML")
    elif data == "my_status":
        users = await get_allowed_users_dict()
        if await is_premium(chat_id): await query.message.reply_text(f"✅ اشتراک فعال\nانقضا: <code>{users.get(str(chat_id), 'مدیر')}</code>", parse_mode="HTML")
        else: await query.message.reply_text("❌ اشتراک شما فعال نیست.")
    elif data == "invite":
        info = await c.bot.get_me()
        link = f"https://t.me/{info.username}?start=ref_{chat_id}"
        refs = await get_referrals()
        count = len(refs.get(str(chat_id), []))
        await query.message.reply_text(f"🎁 لینک دعوت:\n<code>{link}</code>\nتعداد دعوت‌شده: {count}\nهدیه هر دعوت: {REF_REWARD_DAYS} روز", parse_mode="HTML")
    elif data == "on":
        ok = await set_github_var("AUTO_UPDATE", "true")
        await query.message.reply_text("✅ روشن شد." if ok else "❌ ذخیره وضعیت ناموفق بود.")
    elif data == "off":
        ok = await set_github_var("AUTO_UPDATE", "false")
        await query.message.reply_text("🛑 خاموش شد." if ok else "❌ ذخیره وضعیت ناموفق بود.")
    elif data == "help_symbols":
        help_text = (
            "📖 <b>راهنمای نمادها و اصطلاحات</b>\n"
            "━━━━━━━━━━━━━━\n\n"
            "🥇 <b>پیش‌بر:</b> اسبی که بالاترین شانس اول شدن را دارد.\n"
            "🥈 <b>میان‌بر:</b> اسبی که شانس دوم برد را دارد.\n"
            "🥉 <b>پی‌بر:</b> اسبی که شانس سوم برد را دارد.\n\n"
            "👥 <b>دوقلوی اصلی:</b> دو اسبی که با هم بهترین شانس برای برد دوتایی (کوئینلا) را دارند.\n\n"
            "🎯 <b>اطمینان تحلیل:</b> میزان اعتبار داده‌ها برای پیش‌بینی (🔥 بالا، ⚖️ متوسط، ⚠️ پایین).\n\n"
            "📊 <b>مدل:</b> درصد شانس برد اسب بر اساس محاسبات آماری ربات.\n\n"
            "📈 <b>ارزش (EV):</b> میزان سودآوری شرط در بلندمدت. عدد مثبت یعنی شرط ارزشمند است.\n\n"
            "💰 <b>ضریب برد:</b> ضریب پرداخت در صورت اول شدن اسب.\n"
            "💰 <b>ضریب مکان:</b> ضریب پرداخت در صورت قرار گرفتن اسب در ۳ نفر اول.\n\n"
            "📜 <b>فرم:</b> نتایج مسابقات قبلی اسب (مثلاً 5-4 یعنی مقام ۵ و سپس ۴).\n\n"
            "⚖️ <b>وزن:</b> وزن اسب در مسابقه (کیلوگرم).\n\n"
            "🏇 <b>چابک:</b> نام چابکسوار (اسب‌سوار).\n\n"
            "📊 <b>IOR:</b> امتیاز رسمی اسب در فدراسیون.\n\n"
            "━━━━━━━━━━━━━━\n"
            "💡 <b>نکته:</b> تحلیل‌ها بر اساس آمار و مدل‌های احتمالاتی است و تضمین قطعی برد نیست."
        )
        await query.message.reply_text(help_text, parse_mode="HTML")
    elif data == "admin_contact":
        await query.message.reply_text(ADMIN_CONTACT_INFO, parse_mode="HTML")
    elif data in ("admin_help", "admin_refresh"):
        if str(actor_id) == MY_ID:
            if data == "admin_refresh":
                try: await query.message.delete()
                except Exception: pass
            await cmd_admin_panel(chat_id, c)
    elif data.startswith("adm_"):
        if str(actor_id) != MY_ID: return await query.answer("⛔ دسترسی ندارید.", show_alert=True)
        parts = data.split("_")
        action, uid = parts[1], parts[2]
        users = await get_allowed_users_dict()
        if action == "ren":
            days = int(parts[3])
            expiry = await add_vip_days(uid, days)
            await query.message.reply_text(f"✅ تمدید شد: {expiry}")
        elif action == "can":
            users[uid] = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
            ok = await set_github_var("ALLOWED_USERS", json.dumps(users))
            await query.message.reply_text("🚫 لغو شد." if ok else "❌ خطا در ذخیره.")
        elif action == "del":
            users.pop(uid, None)
            ok = await set_github_var("ALLOWED_USERS", json.dumps(users))
            await query.message.reply_text("❌ کاربر حذف شد." if ok else "❌ خطا در ذخیره.")
        await cmd_admin_panel(chat_id, c)
    elif data == "history": await cmd_history(chat_id, c)
    elif data == "weather": await query.message.reply_text(await get_weather())
    elif data == "bet_set":
        c.user_data["awaiting_bet"] = True
        current = c.user_data.get("bet_amount", 0)
        await query.message.reply_text(f"سرمایه فعلی: {current:,} تومان\nمبلغ جدید را ارسال کنید.", reply_markup=ForceReply(selective=True))
    elif data == "rem_start":
        if not await is_premium(actor_id): return await query.answer("⛔ تنظیم یادآوری تحلیل برای مشترکین است.", show_alert=True)
        c.user_data["awaiting_rem_round"] = True
        await query.message.reply_text("شماره دور مسابقه را وارد کنید (مثلاً ۱):", reply_markup=ForceReply(selective=True))
    elif data.startswith("rem_set_"):
        if not await is_premium(actor_id): return await query.answer("⛔ تنظیم یادآوری تحلیل برای مشترکین است.", show_alert=True)
        try: c.user_data["rem_round"] = int(data.rsplit("_", 1)[1])
        except Exception: c.user_data["rem_round"] = 1
        c.user_data["awaiting_rem"] = True
        await query.message.reply_text("چند دقیقه دیگر یادآوری کنم؟", reply_markup=ForceReply(selective=True))
    elif data in ("q_safe", "q_value", "q_lucky"): await process_quinellas(chat_id, c, data)
    elif data == "value": await process_value_bets(chat_id, c, c.user_data.get("bet_amount"))
    elif data.startswith("r"):
        if data == "rall": await process_odds(chat_id, c, all_rounds=True)
        else:
            try: await process_odds(chat_id, c, specific_round=int(data[1:]), bet_amount=c.user_data.get("bet_amount"))
            except Exception: await query.message.reply_text("شماره دور نامعتبر است.")
    elif data.startswith("ml_"): await process_multileg(chat_id, c, data, c.user_data.get("bet_amount"))
    elif data in ("sur_h", "sur_d"): await process_surprises(chat_id, c, data, c.user_data.get("bet_amount"))


async def on_error(update, context):
    err = context.error
    print("Telegram handler error:", repr(err))
    try:
        if update and update.effective_message: await update.effective_message.reply_text("⚠️ خطای موقت رخ داد. دوباره تلاش کنید.")
    except Exception: pass


# ======================== اجرای اصلی ========================

async def main():
    if not T: raise RuntimeError("BOT_TOKEN تنظیم نشده است.")
    if not all([A, D, U]): print("WARNING: USER_TOKEN / USER_DEVICE_ID / USER_UDI ناقص است؛ استخراج جدول کار نخواهد کرد.")

    app = AB().token(T).build()
    app.add_handler(CH("start", cmd_start))
    app.add_handler(CH("approve", cmd_approve))
    app.add_handler(CH("remove", cmd_remove))
    app.add_handler(CH("broadcast", cmd_broadcast))
    app.add_handler(CH("debug", cmd_debug))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_inputs))
    app.add_error_handler(on_error)

    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)

    expiry_task = asyncio.create_task(check_expirations(app.bot))
    try:
        await asyncio.sleep(RUN_SECONDS)
    finally:
        expiry_task.cancel()
        try: await expiry_task
        except asyncio.CancelledError: pass
        await app.updater.stop()
        await app.stop()
        await app.shutdown()


if __name__ == "__main__":
    try: asyncio.run(main())
    except KeyboardInterrupt: pass
    except Exception as exc:
        print("CRITICAL ERROR:", repr(exc))
        sys.exit(1)
