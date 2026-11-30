
import os
import time
import json
import sqlite3
import requests

from datetime import datetime
from flask import Flask, jsonify, send_file

# =========================================================
# PUMP HUNTER AI
# PAPER / OBSERVATION ONLY
# GERCEK ALIM-SATIM YAPMAZ
# =========================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "pump_hunter.db")

app = Flask(__name__)

PUMP_API = "https://frontend-api-v3.pump.fun/coins"
GROQ_API = "https://api.groq.com/openai/v1/chat/completions"

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")

# =========================================================
# FILTER SETTINGS
# =========================================================

MIN_MARKET_CAP_USD = float(
    os.environ.get("MIN_MARKET_CAP_USD", "1500")
)

MIN_OBSERVATION_SECONDS = int(
    os.environ.get("MIN_OBSERVATION_SECONDS", "20")
)

MAX_INACTIVE_SECONDS = int(
    os.environ.get("MAX_INACTIVE_SECONDS", "300")
)

STATIC_CAP_SECONDS = int(
    os.environ.get("STATIC_CAP_SECONDS", "90")
)

SCAN_LIMIT = 50

# =========================================================
# DATABASE
# =========================================================

def db_connection():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db_connection()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS hunter_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mint TEXT NOT NULL,
            market_cap REAL NOT NULL,
            created_at REAL NOT NULL
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_hunter_mint_time
        ON hunter_samples(mint, created_at)
    """)

    conn.commit()
    conn.close()


init_db()


# =========================================================
# HELPERS
# =========================================================

def safe_number(value, default=0):
    try:
        if value is None:
            return default

        result = float(value)

        if result != result:
            return default

        return result
    except (ValueError, TypeError):
        return default


def timestamp_seconds(value):
    if value is None:
        return None

    try:
        value = float(value)

        if value > 100000000000:
            value = value / 1000

        if value <= 0:
            return None

        return value
    except (ValueError, TypeError):
        return None


def get_market_cap(coin):
    return safe_number(
        coin.get("usd_market_cap")
        or coin.get("market_cap")
        or coin.get("marketCap")
        or 0
    )


def get_coin_created(coin):
    return timestamp_seconds(
        coin.get("created_timestamp")
        or coin.get("created")
        or coin.get("creation_timestamp")
    )


def get_last_trade_timestamp(coin):
    return timestamp_seconds(
        coin.get("last_trade_timestamp")
        or coin.get("last_trade_time")
        or coin.get("lastTradeTimestamp")
    )


def get_mint(coin):
    return (
        coin.get("mint")
        or coin.get("address")
        or coin.get("id")
        or ""
    )


# =========================================================
# PUMP.FUN DATA
# =========================================================

def fetch_pump_coins():
    params = {
        "offset": 0,
        "limit": SCAN_LIMIT,
        "sort": "created_timestamp",
        "order": "DESC",
        "includeNsfw": "false"
    }

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json"
    }

    response = requests.get(
        PUMP_API,
        params=params,
        headers=headers,
        timeout=20
    )

    response.raise_for_status()

    data = response.json()

    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        if isinstance(data.get("coins"), list):
            return data["coins"]

        if isinstance(data.get("data"), list):
            return data["data"]

    return []


# =========================================================
# SAVE OBSERVATION
# =========================================================

def save_observation(mint, market_cap):
    now = time.time()

    conn = db_connection()

    conn.execute("""
        INSERT INTO hunter_samples
        (mint, market_cap, created_at)
        VALUES (?, ?, ?)
    """, (mint, market_cap, now))

    # Eski kayıtları sınırla
    conn.execute("""
        DELETE FROM hunter_samples
        WHERE created_at < ?
    """, (now - 86400 * 3,))

    conn.commit()
    conn.close()


# =========================================================
# HISTORY AND ACTIVITY
# =========================================================

def get_history_and_activity(mint):
    conn = db_connection()

    rows = conn.execute("""
        SELECT market_cap, created_at
        FROM hunter_samples
        WHERE mint = ?
        ORDER BY created_at ASC
    """, (mint,)).fetchall()

    conn.close()

    if not rows:
        return {
            "history": [],
            "observation_age_seconds": 0,
            "inactive_seconds": 0,
            "growth_pct": 0,
            "momentum_pct": 0,
            "drawdown_pct": 0,
            "consistency": 0
        }

    now = time.time()

    values = [safe_number(row["market_cap"]) for row in rows]
    times = [safe_number(row["created_at"]) for row in rows]

    first_time = times[0]
    last_time = times[-1]

    observation_age = max(0, now - first_time)

    # Son market cap değişiminin yaklaşık zamanı
    last_change_time = first_time

    for i in range(1, len(values)):
        previous = values[i - 1]
        current = values[i]

        if previous > 0:
            difference = abs(current - previous) / previous

            if difference >= 0.001:
                last_change_time = times[i]

    inactive_seconds = max(0, now - last_change_time)

    first_cap = values[0]
    latest_cap = values[-1]

    growth = 0

    if first_cap > 0:
        growth = ((latest_cap - first_cap) / first_cap) * 100

    momentum = 0

    if len(values) >= 2 and values[-2] > 0:
        momentum = (
            (values[-1] - values[-2]) / values[-2]
        ) * 100

    highest = max(values) if values else 0
    drawdown = 0

    if highest > 0:
        drawdown = ((latest_cap - highest) / highest) * 100

    positive_changes = 0
    total_changes = 0

    for i in range(1, len(values)):
        total_changes += 1

        if values[i] > values[i - 1]:
            positive_changes += 1

    consistency = 0

    if total_changes > 0:
        consistency = (
            positive_changes / total_changes
        ) * 100

    return {
        "history": values[-30:],
        "observation_age_seconds": round(observation_age),
        "inactive_seconds": round(inactive_seconds),
        "growth_pct": round(growth, 2),
        "momentum_pct": round(momentum, 2),
        "drawdown_pct": round(drawdown, 2),
        "consistency": round(consistency, 2)
    }


# =========================================================
# SCORING
# =========================================================

def calculate_score(coin, metrics):
    growth = metrics["growth_pct"]
    momentum = metrics["momentum_pct"]
    drawdown = metrics["drawdown_pct"]
    consistency = metrics["consistency"]

    score = 50

    if growth > 0:
        score += min(growth * 0.35, 15)
    else:
        score += max(growth * 0.25, -15)

    if momentum > 0:
        score += min(momentum * 0.5, 15)
    else:
        score += max(momentum * 0.3, -15)

    score += consistency * 0.10

    score += max(drawdown * 0.25, -15)

    market_cap = get_market_cap(coin)

    if market_cap >= 10000:
        score += 3

    if market_cap >= 50000:
        score += 2

    score = max(0, min(100, score))

    return round(score, 1)


# =========================================================
# FILTER
# =========================================================

def filter_coin(coin, metrics):
    market_cap = get_market_cap(coin)

    observation_age = metrics["observation_age_seconds"]
    inactive_seconds = metrics["inactive_seconds"]

    if market_cap <= 0:
        return False, "Market cap verisi yok"

    if market_cap < MIN_MARKET_CAP_USD:
        return False, "Market cap minimum sınırın altında"

    if observation_age < MIN_OBSERVATION_SECONDS:
        return False, "Gözlem süresi henüz yeterli değil"

    last_trade = get_last_trade_timestamp(coin)

    if last_trade is not None:
        trade_age = max(0, time.time() - last_trade)

        if trade_age > MAX_INACTIVE_SECONDS:
            return False, "Son işlem zamanı çok eski"

    else:
        # Gerçek işlem zamanı API'den gelmiyorsa
        # yalnızca market cap değişimini takip ederiz.
        # Bu, gerçek işlem hacmi veya işlem tespiti değildir.
        if inactive_seconds >= STATIC_CAP_SECONDS:
            return False, "Market cap uzun süredir değişmiyor"

    return True, ""


# =========================================================
# BUILD COIN
# =========================================================

def build_coin(coin):
    mint = get_mint(coin)

    if not mint:
        return None

    market_cap = get_market_cap(coin)

    if market_cap <= 0:
        return None

    save_observation(mint, market_cap)

    metrics = get_history_and_activity(mint)

    score = calculate_score(coin, metrics)

    passed, reason = filter_coin(coin, metrics)

    created = get_coin_created(coin)

    age_seconds = None

    if created is not None:
        age_seconds = max(0, round(time.time() - created))

    last_trade = get_last_trade_timestamp(coin)

    last_trade_age = None

    if last_trade is not None:
        last_trade_age = max(
            0,
            round(time.time() - last_trade)
        )

    if score >= 80:
        status = "HIGH SCORE"
    elif score >= 65:
        status = "WATCHING"
    else:
        status = "OBSERVING"

    return {
        "mint": mint,
        "name": coin.get("name") or "Unknown",
        "symbol": coin.get("symbol") or "UNKNOWN",
        "market_cap": round(market_cap, 2),

        "created": created,
        "age_seconds": age_seconds,

        "growth_pct": metrics["growth_pct"],
        "momentum_pct": metrics["momentum_pct"],
        "drawdown_pct": metrics["drawdown_pct"],
        "consistency": metrics["consistency"],

        "score": score,
        "status": status,

        "history": metrics["history"],
        "observation_age_seconds":
            metrics["observation_age_seconds"],

        "inactive_seconds":
            metrics["inactive_seconds"],

        "last_trade_age_seconds": last_trade_age,

        "eligible": passed,
        "filter_reason": reason
    }


# =========================================================
# SCAN
# =========================================================

def perform_scan():
    raw_coins = fetch_pump_coins()

    eligible_coins = []
    filtered_coins = []

    seen = set()

    for raw_coin in raw_coins:
        try:
            mint = get_mint(raw_coin)

            if not mint or mint in seen:
                continue

            seen.add(mint)

            coin = build_coin(raw_coin)

            if coin is None:
                continue

            if coin["eligible"]:
                eligible_coins.append(coin)
            else:
                filtered_coins.append(coin)

        except Exception as error:
            print("COIN PROCESS ERROR:", str(error))

    eligible_coins.sort(
        key=lambda x: x["score"],
        reverse=True
    )

    filtered_coins.sort(
        key=lambda x: x["market_cap"],
        reverse=True
    )

    return {
        "total": len(eligible_coins),
        "scanned_total": len(raw_coins),
        "filtered_count": len(filtered_coins),

        "top_candidates": eligible_coins[:20],
        "coins": eligible_coins,
        "filtered_coins": filtered_coins,

        "filter_settings": {
            "min_market_cap_usd": MIN_MARKET_CAP_USD,
            "min_observation_seconds": MIN_OBSERVATION_SECONDS,
            "max_inactive_seconds": MAX_INACTIVE_SECONDS,
            "static_cap_seconds": STATIC_CAP_SECONDS
        },

        "updated_at": datetime.now().isoformat()
    }


# =========================================================
# ROUTES
# =========================================================

@app.route("/")
def home():
    return send_file(
        os.path.join(BASE_DIR, "index.html")
    )


@app.route("/health")
def health():
    return jsonify({
        "status": "ONLINE",
        "groq_configured": bool(GROQ_API_KEY),
        "groq_model": GROQ_MODEL,
        "mode": "PAPER / OBSERVATION ONLY",
        "filter_settings": {
            "min_market_cap_usd": MIN_MARKET_CAP_USD,
            "min_observation_seconds": MIN_OBSERVATION_SECONDS,
            "max_inactive_seconds": MAX_INACTIVE_SECONDS,
            "static_cap_seconds": STATIC_CAP_SECONDS
        }
    })


@app.route("/scan")
def scan():
    try:
        result = perform_scan()
        return jsonify(result)

    except Exception as error:
        print("SCAN ERROR:", str(error))

        return jsonify({
            "error": str(error),
            "coins": [],
            "filtered_coins": [],
            "total": 0,
            "filtered_count": 0,
            "scanned_total": 0
        }), 500


# =========================================================
# GROQ AI
# =========================================================

def call_groq(coins):
    if not GROQ_API_KEY:
        raise Exception("GROQ_API_KEY Render ortam değişkeninde bulunamadı")

    if not coins:
        return []

    compact_coins = []

    for coin in coins[:5]:
        compact_coins.append({
            "name": coin["name"],
            "symbol": coin["symbol"],
            "market_cap": coin["market_cap"],
            "growth_pct": coin["growth_pct"],
            "momentum_pct": coin["momentum_pct"],
            "drawdown_pct": coin["drawdown_pct"],
            "score": coin["score"],
            "observation_age_seconds":
                coin["observation_age_seconds"],
            "inactive_seconds": coin["inactive_seconds"]
        })

    system_prompt = """
You are a cautious Pump.fun token observation analyst.

Analyze only the supplied data.
Do not invent holder counts, volume, buyers, sellers,
transactions, liquidity, or other unavailable metrics.

Do not claim that a token will rise or guarantee profits.
Explain risks clearly.
This system is PAPER / OBSERVATION ONLY.
Do not suggest executing real trades.

Return valid JSON only, in this exact structure:

{
  "results": [
    {
      "symbol": "TOKEN",
      "ai_score": 0,
      "analysis": "Short analysis in Turkish"
    }
  ]
}
"""

    user_prompt = (
        "Aşağıdaki Pump.fun coinlerini Türkçe analiz et. "
        "Her coin için puan ve kısa risk değerlendirmesi ver. "
        "Verilmeyen bilgileri uydurma.\n\n"
        + json.dumps(compact_coins, ensure_ascii=False)
    )

    payload = {
        "model": GROQ_MODEL,
        "temperature": 0.2,
        "max_tokens": 1500,
        "messages": [
            {
                "role": "system",
                "content": system_prompt
            },
            {
                "role": "user",
                "content": user_prompt
            }
        ]
    }

    headers = {
        "Authorization": "Bearer " + GROQ_API_KEY,
        "Content-Type": "application/json"
    }

    response = requests.post(
        GROQ_API,
        headers=headers,
        json=payload,
        timeout=45
    )

    if response.status_code != 200:
        print("GROQ HTTP ERROR:", response.status_code, response.text)
        raise Exception(
            "Groq API hatası: HTTP " + str(response.status_code)
        )

    data = response.json()

    content = (
        data.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
    )

    content = content.strip()

    if content.startswith("```"):
        content = content.replace("```json", "", 1)
        content = content.replace("```", "")
        content = content.strip()

    parsed = json.loads(content)

    results = parsed.get("results", [])

    if not isinstance(results, list):
        return []

    return results


@app.route("/ai-analysis")
def ai_analysis():
    try:
        scan_data = perform_scan()

        candidates = scan_data["top_candidates"][:5]

        if not candidates:
            return jsonify({
                "results": [],
                "message": "Filtreyi geçen coin bulunamadı."
            })

        ai_results = call_groq(candidates)

        # AI sonuçlarını mint bilgisiyle eşleştir
        for result in ai_results:
            symbol = str(result.get("symbol", "")).upper()

            match = next(
                (
                    coin for coin in candidates
                    if coin["symbol"].upper() == symbol
                ),
                None
            )

            if match:
                result["mint"] = match["mint"]
                result["name"] = match["name"]

        return jsonify({
            "results": ai_results,
            "analyzed_count": len(candidates),
            "mode": "PAPER / OBSERVATION ONLY"
        })

    except Exception as error:
        print("AI ANALYSIS ERROR:", str(error))

        return jsonify({
            "error": str(error),
            "results": []
        }), 500


# =========================================================
# START
# =========================================================

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))

    app.run(
        host="0.0.0.0",
        port=port
    )
