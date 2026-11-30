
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
        return float(value) if value is not None else None
    except (ValueError, TypeError):
        return None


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
                INSERT INTO samples (mint, sampled_at, market_cap)
                VALUES (?, ?, ?)
            """, (mint, now, cap))

        db.commit()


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
    observation_age = max(0, int(now - first_seen))

    samples.reverse()

    caps = [
        row[1] for row in samples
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

        growth_score = min(25, max(0, growth_pct * 0.5))

        previous_cap = caps[-2]

        momentum_pct = (
            (last_cap - previous_cap) / previous_cap
        ) * 100

        momentum_score = min(15, max(0, momentum_pct * 1.5))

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

    try:
        if created:
            timestamp = float(created)

            if timestamp > 100000000000:
                timestamp /= 1000

            coin_age = max(0, int(now - timestamp))
    except (ValueError, TypeError):
        pass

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
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=20
    )

    response.raise_for_status()
    coins = response.json()

    if not isinstance(coins, list):
        raise ValueError("Pump.fun beklenmeyen veri döndürdü")

    results = []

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

        with get_db() as db:
            history_rows = db.execute("""
                SELECT market_cap
                FROM samples
                WHERE mint = ?
                ORDER BY sampled_at DESC
                LIMIT 20
            """, (mint,)).fetchall()

        history = [
            round(float(row[0]), 2)
            for row in reversed(history_rows)
            if row[0] is not None
        ]

        results.append({
            "name": coin.get("name") or "İsimsiz Token",
            "symbol": coin.get("symbol") or "N/A",
            "mint": mint,
            "market_cap": safe_number(
                coin.get("usd_market_cap")
            ),
            "created": coin.get("created_timestamp"),
            "history": history,
            **metrics
        })

    results.sort(
        key=lambda x: x["score"],
        reverse=True
    )

    for index, coin in enumerate(results):
        coin["rank"] = index + 1
        coin["top_candidate"] = index < 5

    return {
        "total": len(results),
        "top_candidates": results[:5],
        "coins": results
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
            "status": coin.get("status"),
            "history": coin.get("history", [])
        })

    system_prompt = """
Sen PUMP HUNTER AI isimli Solana token analiz motorusun.

GÖREVİN:
Sana verilen coinleri tek tek analiz et.
Her coin için kendi verilerine göre değerlendirme yap.

ÇOK ÖNEMLİ KURALLAR:

1. Bir coinin ismini veya projesini tanımıyor olman,
onu analiz edemeyeceğin anlamına GELMEZ.

2. Hiçbir coine sırf yeni, bilinmeyen veya popüler
olmayan bir isim taşıdığı için "bilinmeyen coin" deme.

3. Proje hakkında harici bilgiye sahip değilsen bunu
analizin merkezine koyma. Elindeki sayısal verileri kullan.

4. Market cap, growth_pct, momentum_pct, drawdown_pct,
score, observations ve history değerlerini birlikte değerlendir.

5. Growth pozitifse büyümeyi, momentum pozitifse son
hareketin hızlandığını dikkate al.

6. Drawdown yüksekse zirveden düşüş riskini dikkate al.

7. Veri sayısı azsa erken aşama ve yetersiz veri riskini belirt.
Yetersiz veri olması coini otomatik olarak AVOID yapmaz.

8. Yüksek puan kesin yükseliş anlamına gelmez.
Kesin kazanç, garanti veya fiyat tahmini verme.

9. Sadece verilen verilere dayan. Olmayan bilgileri uydurma.

10. Her coin için verilen mint adresini aynen geri döndür.
Mint adresini değiştirme, kısaltma veya başka coinle eşleştirme.

11. Her coin için ayrı ve gerçek verilere dayalı açıklama yaz.
Bütün coinlere aynı açıklamayı verme.

12. Alım veya satım emri verme.
Bu sistem yalnızca gözlem ve PAPER analiz içindir.

VERDİCT:
WATCH = Takip edilmeye değer.
CAUTION = Riskleri yüksek, dikkatli izlenmeli.
AVOID = Mevcut veriler zayıf veya riskler belirgin.

Sadece geçerli JSON döndür. Markdown kullanma.

JSON biçimi:

{
  "summary": "Genel değerlendirme",
  "coins": [
    {
      "mint": "verilen mint adresi",
      "ai_score": 50,
      "verdict": "WATCH",
      "reason": "Sayısal verilere dayalı açıklama",
      "risks": ["Risk 1", "Risk 2"]
    }
  ]
}

Kurallar:
- Her coin mutlaka sonuç listesinde bulunmalı.
- ai_score 0-100 arasında tam sayı olmalı.
- verdict sadece WATCH, CAUTION veya AVOID olabilir.
- Bilinmeyen coin şeklinde genel cevap verme.
- JSON dışında hiçbir metin yazma.
"""

    user_prompt = (
        "Aşağıdaki coinlerin tamamını ayrı ayrı analiz et. "
        "İsimlerini tanımaman analiz yapmana engel değildir. "
        "Sayısal verilere göre değerlendir ve her mint adresini "
        "aynen koru:\n\n"
        + json.dumps(compact_candidates, ensure_ascii=False)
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
            f"Groq HTTP {response.status_code}: {response.text[:500]}"
        )

    result = response.json()
    content = result["choices"][0]["message"]["content"]
    analysis = json.loads(content)

    if not isinstance(analysis, dict):
        raise ValueError("Groq geçersiz JSON döndürdü.")

    ai_coins = analysis.get("coins", [])

    if not isinstance(ai_coins, list):
        ai_coins = []

    # Grok sonuçlarını mint adresine göre eşleştir.
    ai_by_mint = {}

    for item in ai_coins:
        if not isinstance(item, dict):
            continue

        mint = item.get("mint")

        if mint:
            ai_by_mint[str(mint)] = item

    # Her adayın sonuçta bulunmasını garanti et.
    final_coins = []

    for coin in candidates:
        mint = coin.get("mint")
        ai = ai_by_mint.get(str(mint), {})

        try:
            ai_score = int(ai.get("ai_score", coin.get("score", 0)))
        except (ValueError, TypeError):
            ai_score = int(coin.get("score", 0))

        ai_score = max(0, min(100, ai_score))

        verdict = str(ai.get("verdict", "WATCH")).upper()

        if verdict not in ("WATCH", "CAUTION", "AVOID"):
            verdict = "WATCH"

        reason = ai.get("reason")

        if not reason:
            reason = (
                f"Market cap: {coin.get('market_cap')}, "
                f"büyüme: %{coin.get('growth_pct')}, "
                f"momentum: %{coin.get('momentum_pct')}. "
                "AI açıklaması alınamadı; sayısal veriler gösteriliyor."
            )

        risks = ai.get("risks", [])

        if not isinstance(risks, list):
            risks = ["AI risk değerlendirmesi alınamadı."]

        final_coins.append({
            "name": coin.get("name"),
            "symbol": coin.get("symbol"),
            "mint": mint,
            "ai_score": ai_score,
            "verdict": verdict,
            "reason": str(reason),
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
    index_path = os.path.join(BASE_DIR, "index.html")

    if not os.path.isfile(index_path):
        return "HATA: index.html bulunamadi.", 500

    return send_file(index_path)


@app.route("/health")
def health():
    return jsonify({
        "bot": "PUMP HUNTER AI",
        "status": "ONLINE",
        "mode": "PAPER ONLY",
        "groq_configured": bool(os.environ.get("GROQ_API_KEY")),
        "time": datetime.now(timezone.utc).isoformat()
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
        candidates = scan_data.get("top_candidates", [])

        if not candidates:
            return jsonify({
                "error": "Analiz için aday bulunamadı."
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
        return jsonify({"error": str(error)}), 502

    except Exception as error:
        app.logger.exception("AI analysis error")
        return jsonify({"error": str(error)}), 500


# =====================================================
# START
# =====================================================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8080))
    )
