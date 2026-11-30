
import os
import time
import sqlite3
import requests

from datetime import datetime, timezone
from flask import Flask, jsonify, send_file

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "pump_hunter.db")

app = Flask(__name__)

PUMP_API = "https://frontend-api-v3.pump.fun/coins"
OBSERVATION_SECONDS = 300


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
        db.commit()


init_db()


# =====================================================
# MARKET CAP
# =====================================================

def safe_number(value):
    try:
        if value is None:
            return None
        return float(value)
    except (ValueError, TypeError):
        return None


def save_observation(coin):
    mint = coin.get("mint")

    if not mint:
        return

    now = time.time()
    market_cap = safe_number(coin.get("usd_market_cap"))

    with get_db() as db:
        old = db.execute(
            "SELECT mint FROM observations WHERE mint = ?",
            (mint,)
        ).fetchone()

        if old is None:
            db.execute("""
                INSERT INTO observations (
                    mint, name, symbol,
                    first_seen, last_seen,
                    first_market_cap, last_market_cap,
                    peak_market_cap, observation_count
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                mint,
                coin.get("name"),
                coin.get("symbol"),
                now,
                now,
                market_cap,
                market_cap,
                market_cap,
                1
            ))

        else:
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
                market_cap,
                market_cap,
                market_cap,
                market_cap,
                mint
            ))

        db.commit()


# =====================================================
# SCORING ENGINE
# =====================================================

def calculate_score(row):
    (
        mint, name, symbol,
        first_seen, last_seen,
        first_cap, last_cap,
        peak_cap, count
    ) = row

    now = time.time()
    age = max(0, int(now - first_seen))

    change_pct = 0

    if first_cap and last_cap is not None and first_cap > 0:
        change_pct = ((last_cap - first_cap) / first_cap) * 100

    score = 0

    # Pozitif market cap hareketi
    score += min(45, max(0, change_pct * 3))

    # Yeterli gözlem yapılması
    score += min(25, count * 5)

    # İlk beş dakikalık gözlem penceresi
    if age <= OBSERVATION_SECONDS:
        score += 20

    score = min(100, int(score))

    if age > OBSERVATION_SECONDS:
        status = "SÜRE TAMAMLANDI"
    elif count < 3:
        status = "İLK GÖZLEM"
    elif change_pct >= 10:
        status = "GÜÇLENİYOR"
    elif change_pct <= -10:
        status = "ZAYIFLIYOR"
    else:
        status = "İZLENİYOR"

    return {
        "age_seconds": age,
        "change_pct": round(change_pct, 2),
        "observations": count,
        "score": score,
        "status": status
    }


# =====================================================
# HOME
# =====================================================

@app.route("/")
def home():
    index_path = os.path.join(BASE_DIR, "index.html")

    if not os.path.isfile(index_path):
        return "HATA: index.html bulunamadi.", 500

    return send_file(index_path)


# =====================================================
# HEALTH
# =====================================================

@app.route("/health")
def health():
    return jsonify({
        "bot": "PUMP HUNTER AI",
        "status": "ONLINE",
        "mode": "PAPER ONLY",
        "time": datetime.now(timezone.utc).isoformat()
    })


# =====================================================
# SCAN + OBSERVATION
# =====================================================

@app.route("/scan")
def scan():
    try:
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
            return jsonify({
                "error": "Pump.fun beklenmeyen veri döndürdü"
            }), 502

        results = []

        for coin in coins:
            save_observation(coin)

            with get_db() as db:
                row = db.execute("""
                    SELECT *
                    FROM observations
                    WHERE mint = ?
                """, (coin.get("mint"),)).fetchone()

            if not row:
                continue

            metrics = calculate_score(row)

            results.append({
                "name": coin.get("name"),
                "symbol": coin.get("symbol"),
                "mint": coin.get("mint"),
                "market_cap": safe_number(
                    coin.get("usd_market_cap")
                ),
                "created": coin.get("created_timestamp"),
                **metrics
            })

        results.sort(
            key=lambda item: item["score"],
            reverse=True
        )

        return jsonify(results)

    except requests.RequestException as error:
        return jsonify({"error": str(error)}), 502

    except Exception as error:
        app.logger.exception("Scan error")
        return jsonify({"error": str(error)}), 500


# =====================================================
# START
# =====================================================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8080))
    )
