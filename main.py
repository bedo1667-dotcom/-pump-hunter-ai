
import os
import time
import requests
from datetime import datetime
from flask import Flask, jsonify

app = Flask(__name__)

PUMP_API = "https://frontend-api-v3.pump.fun/coins"

def scan_coins():
    try:
        response = requests.get(
            PUMP_API,
            params={
                "offset": 0,
                "limit": 30,
                "sort": "created_timestamp",
                "order": "DESC",
                "includeNsfw": "false"
            },
            timeout=15
        )
        response.raise_for_status()
        coins = response.json()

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

        return results

    except Exception as error:
        return {"error": str(error)}

@app.route("/")
def home():
    return jsonify({
        "bot": "PUMP HUNTER AI",
        "status": "ONLINE",
        "time": datetime.utcnow().isoformat()
    })

@app.route("/scan")
def scan():
    return jsonify(scan_coins())

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8080))
    )
