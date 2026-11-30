
import os
import requests
from datetime import datetime, timezone
from flask import Flask, jsonify, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)

PUMP_API = "https://frontend-api-v3.pump.fun/coins"


# ANA SAYFA - TEK HOME FONKSİYONU
@app.route("/")
def home():
    return send_from_directory(BASE_DIR, "index.html")


# SUNUCU KONTROLÜ
@app.route("/health")
def health():
    return jsonify({
        "bot": "PUMP HUNTER AI",
        "status": "ONLINE",
        "time": datetime.now(timezone.utc).isoformat()
    })


# PUMP.FUN COIN TARAMA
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
            results.append({
                "name": coin.get("name"),
                "symbol": coin.get("symbol"),
                "mint": coin.get("mint"),
                "market_cap": coin.get("usd_market_cap"),
                "created": coin.get("created_timestamp"),
                "status": "OBSERVING"
            })

        return jsonify(results)

    except requests.RequestException as error:
        return jsonify({
            "error": str(error)
        }), 502

    except Exception as error:
        app.logger.exception("Scan error")

        return jsonify({
            "error": str(error)
        }), 500


# UYGULAMAYI BAŞLAT
if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8080))
    )
