
import os
import time
import json
import sqlite3
import requests

from datetime import datetime, timezone
from flask import Flask, jsonify, send_file

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "pump_hunter.db")

app = Flask(__name__)

PUMP_API = "https://frontend-api-v3.pump.fun/coins"
GROQ_API = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")

# Filtre ayarları
MIN_MARKET_CAP_USD = float(os.environ.get("MIN_MARKET_CAP_USD", "5000"))
MIN_OBSERVATION_SECONDS = int(os.environ.get("MIN_OBSERVATION_SECONDS", "60"))
MAX_INACTIVE_SECONDS = int(os.environ.get("MAX_INACTIVE_SECONDS", "180"))
STATIC_CAP_SECONDS = int(os.environ.get("STATIC_CAP_SECONDS", "120"))


# =====================================================
# DATABASE
# =====================================================

def get_db():
    return sqlite3.connect(DB_PATH, timeout=15)


def init_db():
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS observations (
                mint TEXT PRIMARY KEY,
                name TEXT,
                symbol TEXT,
                first_seen REAL,
                last_seen REAL,
                first_market_cap REAL,
                last_market_cap REAL,
                peak_market_cap REAL,
                observation_count INTEGER
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mint TEXT,
                sampled_at REAL,
                market_cap REAL
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_samples_mint_time
            ON samples(mint, sampled_at)
        """)

        db.commit()


init_db()


# =====================================================
# HELPERS
# =====================================================

def safe_number(value):
    try:
        number = float(value) if value is not None else None

        if number is None:
            return None

        if number != number or abs(number) == float("inf"):
            return None

        return number

    except (ValueError, TypeError):
        return None


def timestamp_seconds(value):
    number = safe_number(value)

    if number is None or number <= 0:
        return None

    if number > 100000000000:
        number /= 1000

    return number


def save_observation(coin):
    mint = coin.get("mint")

    if not mint:
        return

    now = time.time()
    cap = safe_number(coin.get("usd_market_cap"))

    with get_db() as db:

        db.execute("""
            INSERT OR IGNORE INTO observations
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            mint,
            coin.get("name"),
            coin.get("symbol"),
            now,
            now,
            cap,
            cap,
            cap,
            1
        ))

        db.execute("""
            UPDATE observations
            SET name = ?,
                symbol = ?,
                last_seen = ?,
                last_market_cap = ?,
                peak_market_cap = CASE
                    WHEN ? IS NULL THEN peak_market_cap
                    WHEN peak_market_cap IS NULL THEN ?
                    ELSE MAX(peak_market_cap, ?)
                END,
                observation_count = observation_count + 1
            WHERE mint = ?
        """, (
            coin.get("name"),
            coin.get("symbol"),
            now,
            cap,
            cap,
            cap,
            cap,
            mint
        ))

        if cap is not None and cap > 0:

            db.execute("""
                INSERT INTO samples
                (mint, sampled_at, market_cap)
                VALUES (?, ?, ?)
            """, (mint, now, cap))

        db.commit()


def get_history_and_activity(mint):

    with get_db() as db:

        rows = db.execute("""
            SELECT sampled_at, market_cap
            FROM samples
            WHERE mint = ?
            ORDER BY sampled_at DESC
            LIMIT 30
        """, (mint,)).fetchall()

    history = [
        round(float(row[1]), 2)
        for row in reversed(rows)
        if row[1] is not None
    ]

    if not rows:
        return history, None, 0

    newest_time = float(rows[0][0])
    newest_cap = safe_number(rows[0][1])

    last_change_time = None

    if newest_cap is not None:

        for sampled_at, cap_value in rows[1:]:

            old_cap = safe_number(cap_value)

            if old_cap is None:
                continue

            difference = abs(old_cap - newest_cap)

            threshold = max(
                0.01,
                abs(newest_cap) * 0.000001
            )

            if difference > threshold:
                last_change_time = newest_time
                break

    if last_change_time is None:
        last_change_time = float(rows[-1][0])

    inactive_seconds = max(
        0,
        int(time.time() - last_change_time)
    )

    return history, last_change_time, inactive_seconds


# =====================================================
# SCORING ENGINE
# =====================================================

def calculate_score(mint, created):

    now = time.time()

    with get_db() as db:

        observation = db.execute("""
            SELECT first_seen, observation_count
            FROM observations
            WHERE mint = ?
        """, (mint,)).fetchone()

        samples = db.execute("""
            SELECT sampled_at, market_cap
            FROM samples
            WHERE mint = ?
            ORDER BY sampled_at DESC
            LIMIT 20
        """, (mint,)).fetchall()

    if not observation:
        return None

    first_seen, observation_count = observation

    observation_age = max(
        0,
        int(now - first_seen)
    )

    samples.reverse()

    caps = [
        row[1]
        for row in samples
        if row[1] is not None and row[1] > 0
    ]

    count = len(caps)

    growth_score = 0
    momentum_score = 0
    consistency_score = 0
    drawdown_score = 0

    growth_pct = 0
    momentum_pct = 0
    drawdown_pct = 0

    if count >= 2:

        first_cap = caps[0]
        last_cap = caps[-1]

        growth_pct = (
            (last_cap - first_cap) / first_cap
        ) * 100

        growth_score = min(
            25,
            max(0, growth_pct * 0.5)
        )

        previous_cap = caps[-2]

        momentum_pct = (
            (last_cap - previous_cap) / previous_cap
        ) * 100

        momentum_score = min(
            15,
            max(0, momentum_pct * 1.5)
        )

        positive_moves = sum(
            1 for i in range(1, count)
            if caps[i] > caps[i - 1]
        )

        consistency_score = (
            positive_moves / (count - 1)
        ) * 20

        peak_cap = max(caps)

        if peak_cap > 0:

            drawdown_pct = (
                (peak_cap - last_cap) / peak_cap
            ) * 100

            drawdown_score = max(
                0,
                20 * (1 - drawdown_pct / 30)
            )

    maturity_score = min(20, count * 2)

    score = int(round(
        growth_score
        + momentum_score
        + consistency_score
        + drawdown_score
        + maturity_score
    ))

    if count < 5 or observation_age < 60:
        score = min(score, 49)

    elif count < 10 or observation_age < 180:
        score = min(score, 69)

    score = max(0, min(100, score))

    coin_age = None

    created_seconds = timestamp_seconds(created)

    if created_seconds:
        coin_age = max(
            0,
            int(now - created_seconds)
        )

    if count < 3:
        status = "VERİ BEKLENİYOR"

    elif score >= 80:
        status = "GÜÇLÜ ADAY"

    elif score >= 65:
        status = "YAKIN TAKİP"

    elif growth_pct < -5:
        status = "ZAYIFLIYOR"

    else:
        status = "İZLENİYOR"

    return {
        "score": score,
        "growth_pct": round(growth_pct, 2),
        "momentum_pct": round(momentum_pct, 2),
        "drawdown_pct": round(drawdown_pct, 2),
        "observations": count,
        "age_seconds": observation_age,
        "coin_age_seconds": coin_age,
        "status": status
    }


# =====================================================
# QUALITY FILTER
# =====================================================

def filter_coin(coin, inactive_seconds):

    reasons = []

    cap = safe_number(coin.get("market_cap"))

    if cap is None or cap <= 0:

        reasons.append("Market cap verisi yok")

    elif cap < MIN_MARKET_CAP_USD:

        reasons.append(
            f"Market cap düşük (minimum ${MIN_MARKET_CAP_USD:,.0f})"
        )

    observation_age = int(
        coin.get("age_seconds") or 0
    )

    if observation_age < MIN_OBSERVATION_SECONDS:

        reasons.append(
            f"Yeterli gözlem yok ({observation_age}/{MIN_OBSERVATION_SECONDS} sn)"
        )

    last_trade = timestamp_seconds(
        coin.get("last_trade_timestamp")
    )

    if last_trade:

        trade_age = max(
            0,
            int(time.time() - last_trade)
        )

        coin["last_trade_age_seconds"] = trade_age

        if trade_age > MAX_INACTIVE_SECONDS:

            reasons.append(
                f"Son işlem eski ({trade_age} sn)"
            )

    else:

        coin["last_trade_age_seconds"] = None

        if (
            observation_age >= STATIC_CAP_SECONDS
            and inactive_seconds >= STATIC_CAP_SECONDS
        ):

            reasons.append(
                f"Market cap {inactive_seconds} sn değişmedi"
            )

    coin["inactive_seconds"] = inactive_seconds
    coin["filter_reason"] = " · ".join(reasons)

    return reasons


# =====================================================
# SCAN ENGINE
# =====================================================

def get_scan_data():

    response = requests.get(
        PUMP_API,
        params={
            "offset": 0,
            "limit": 50,
            "sort": "created_timestamp",
            "order": "DESC",
            "includeNsfw": "false"
        },
        headers={
            "User-Agent": "Mozilla/5.0"
        },
        timeout=20
    )

    response.raise_for_status()

    coins = response.json()

    if not isinstance(coins, list):
        raise ValueError(
            "Pump.fun beklenmeyen veri döndürdü"
        )

    eligible = []
    filtered = []

    for coin in coins:

        mint = coin.get("mint")

        if not mint:
            continue

        save_observation(coin)

        metrics = calculate_score(
            mint,
            coin.get("created_timestamp")
        )

        if metrics is None:
            continue

        history, last_change_time, inactive_seconds = (
            get_history_and_activity(mint)
        )

        item = {
            "name": coin.get("name") or "İsimsiz Token",
            "symbol": coin.get("symbol") or "N/A",
            "mint": mint,
            "market_cap": safe_number(
                coin.get("usd_market_cap")
            ),
            "created": coin.get("created_timestamp"),
            "last_trade_timestamp": coin.get(
                "last_trade_timestamp"
            ),
            "history": history,
            **metrics
        }

        reasons = filter_coin(
            item,
            inactive_seconds
        )

        if reasons:

            item["status"] = "FİLTRELENDİ"
            filtered.append(item)

        else:

            eligible.append(item)

    eligible.sort(
        key=lambda x: x["score"],
        reverse=True
    )

    filtered.sort(
        key=lambda x: x.get("market_cap") or 0,
        reverse=True
    )

    for index, coin in enumerate(eligible):

        coin["rank"] = index + 1
        coin["top_candidate"] = index < 5

    for index, coin in enumerate(filtered):
        coin["rank"] = index + 1

    return {
        "total": len(eligible),
        "scanned_total": len(eligible) + len(filtered),
        "filtered_count": len(filtered),

        "filter_settings": {
            "min_market_cap_usd": MIN_MARKET_CAP_USD,
            "min_observation_seconds": MIN_OBSERVATION_SECONDS,
            "max_inactive_seconds": MAX_INACTIVE_SECONDS,
            "static_cap_seconds": STATIC_CAP_SECONDS
        },

        "top_candidates": eligible[:5],
        "coins": eligible,
        "filtered_coins": filtered
    }


# =====================================================
# GROQ AI
# =====================================================

def analyze_with_groq(candidates):

    api_key = os.environ.get("GROQ_API_KEY")

    if not api_key:
        raise ValueError("GROQ_API_KEY bulunamadı.")

    compact_candidates = []

    for coin in candidates:

        compact_candidates.append({
            "name": coin.get("name"),
            "symbol": coin.get("symbol"),
            "mint": coin.get("mint"),
            "market_cap": coin.get("market_cap"),
            "score": coin.get("score"),
            "growth_pct": coin.get("growth_pct"),
            "momentum_pct": coin.get("momentum_pct"),
            "drawdown_pct": coin.get("drawdown_pct"),
            "observations": coin.get("observations"),
            "age_seconds": coin.get("age_seconds"),
            "coin_age_seconds": coin.get("coin_age_seconds"),
            "inactive_seconds": coin.get("inactive_seconds"),
            "last_trade_age_seconds": coin.get("last_trade_age_seconds"),
            "status": coin.get("status"),
            "history": coin.get("history", [])
        })

    system_prompt = """
Sen PUMP HUNTER AI isimli Solana token analiz motorusun.

Coinleri sayısal verilerine göre ayrı ayrı değerlendir.

Market cap, büyüme, momentum, düşüş,
gözlem sayısı ve hareketsizlik süresini birlikte incele.

Veri azsa bunu risk olarak belirt.

Olmayan holder, hacim veya işlem sayısı bilgisi uydurma.

Kesin yükseliş, garanti veya fiyat tahmini verme.

Alım veya satım emri verme.
Sistem yalnızca PAPER / OBSERVATION modundadır.

Her coin için mint adresini aynen döndür.

Sadece geçerli JSON döndür.
Markdown kullanma.

{
  "summary": "Genel değerlendirme",
  "coins": [
    {
      "mint": "mint adresi",
      "ai_score": 50,
      "verdict": "WATCH",
      "reason": "Veriye dayalı açıklama",
      "risks": ["Risk 1"]
    }
  ]
}

ai_score 0-100 tam sayı.
verdict yalnızca WATCH, CAUTION veya AVOID.
Her coin sonuç listesinde bulunmalı.
"""

    user_prompt = (
        "Aşağıdaki filtrelerden geçmiş adayları ayrı ayrı analiz et. "
        "Veri olmayan alanları uydurma ve mint adreslerini aynen koru:\n\n"
        + json.dumps(
            compact_candidates,
            ensure_ascii=False
        )
    )

    response = requests.post(
        GROQ_API,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        },
        json={
            "model": GROQ_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt
                },
                {
                    "role": "user",
                    "content": user_prompt
                }
            ],
            "temperature": 0.2,
            "max_completion_tokens": 2500,
            "response_format": {
                "type": "json_object"
            }
        },
        timeout=60
    )

    if not response.ok:

        raise RuntimeError(
            f"Groq HTTP {response.status_code}: "
            f"{response.text[:500]}"
        )

    result = response.json()

    content = result["choices"][0]["message"]["content"]

    analysis = json.loads(content)

    if not isinstance(analysis, dict):
        raise ValueError("Groq geçersiz JSON döndürdü.")

    ai_coins = analysis.get("coins", [])

    if not isinstance(ai_coins, list):
        ai_coins = []

    ai_by_mint = {}

    for item in ai_coins:

        if not isinstance(item, dict):
            continue

        mint = item.get("mint")

        if mint:
            ai_by_mint[str(mint)] = item

    final_coins = []

    for coin in candidates:

        mint = coin.get("mint")

        ai = ai_by_mint.get(str(mint), {})

        try:

            ai_score = int(
                ai.get(
                    "ai_score",
                    coin.get("score", 0)
                )
            )

        except (ValueError, TypeError):

            ai_score = int(
                coin.get("score", 0)
            )

        ai_score = max(
            0,
            min(100, ai_score)
        )

        verdict = str(
            ai.get("verdict", "WATCH")
        ).upper()

        if verdict not in (
            "WATCH",
            "CAUTION",
            "AVOID"
        ):
            verdict = "WATCH"

        risks = ai.get("risks", [])

        if not isinstance(risks, list):
            risks = [
                "AI risk değerlendirmesi alınamadı."
            ]

        final_coins.append({

            "name": coin.get("name"),
            "symbol": coin.get("symbol"),
            "mint": mint,

            "ai_score": ai_score,
            "verdict": verdict,

            "reason": str(
                ai.get("reason") or
                "AI açıklaması alınamadı."
            ),

            "risks": risks,

            "market_cap": coin.get("market_cap"),
            "score": coin.get("score"),
            "growth_pct": coin.get("growth_pct"),
            "momentum_pct": coin.get("momentum_pct"),
            "drawdown_pct": coin.get("drawdown_pct"),
            "observations": coin.get("observations"),
            "status": coin.get("status")
        })

    analysis["coins"] = final_coins

    return analysis


# =====================================================
# ROUTES
# =====================================================

@app.route("/")
def home():

    index_path = os.path.join(
        BASE_DIR,
        "index.html"
    )

    if not os.path.isfile(index_path):
        return "HATA: index.html bulunamadi.", 500

    return send_file(index_path)


@app.route("/health")
def health():

    return jsonify({

        "bot": "PUMP HUNTER AI",
        "status": "ONLINE",
        "mode": "PAPER ONLY",

        "groq_configured": bool(
            os.environ.get("GROQ_API_KEY")
        ),

        "filters": {
            "min_market_cap_usd": MIN_MARKET_CAP_USD,
            "min_observation_seconds": MIN_OBSERVATION_SECONDS,
            "max_inactive_seconds": MAX_INACTIVE_SECONDS,
            "static_cap_seconds": STATIC_CAP_SECONDS
        },

        "time": datetime.now(
            timezone.utc
        ).isoformat()
    })


@app.route("/scan")
def scan():

    try:
        return jsonify(get_scan_data())

    except requests.RequestException as error:
        return jsonify({"error": str(error)}), 502

    except Exception as error:
        app.logger.exception("Scan error")
        return jsonify({"error": str(error)}), 500


@app.route("/ai-analysis", methods=["POST"])
def ai_analysis():

    try:

        scan_data = get_scan_data()

        candidates = scan_data.get(
            "top_candidates",
            []
        )

        if not candidates:

            return jsonify({
                "error": "Filtrelerden geçen analiz adayı bulunamadı."
            }), 404

        analysis = analyze_with_groq(candidates)

        return jsonify({

            "status": "success",
            "model": GROQ_MODEL,
            "analyzed_count": len(candidates),
            "analysis": analysis
        })

    except requests.RequestException as error:

        app.logger.exception("AI request error")

        return jsonify({
            "error": str(error)
        }), 502

    except Exception as error:

        app.logger.exception("AI analysis error")

        return jsonify({
            "error": str(error)
        }), 500


# =====================================================
# START
# =====================================================

if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=int(
            os.environ.get("PORT", 8080)
        )
    )
