
import os
import requests
from datetime import datetime, timezone
from flask import Flask, jsonify, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)

PUMP_API = "https://frontend-api-v3.pump.fun/coins"


@app.route("/")
def home():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/health")
def health():
    return jsonify({
        "bot": "PUMP HUNTER AI",
        "status": "ONLINE",
        "time": datetime.now(timezone.utc).isoformat()
    })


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
            timeout=20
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

        return jsonify(results)

    except Exception as error:
        return jsonify({
            "error": str(error)
        }), 502


@app.route("/")
def home():
    return """
    <!DOCTYPE html>
    <html lang="tr">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>PUMP HUNTER AI</title>
    </head>
    <body style="background:#080d18;color:white;font-family:Arial;text-align:center;padding:50px">
        <h1>⚡ PUMP HUNTER AI</h1>
        <h2>SİSTEM ÇALIŞIYOR</h2>
        <p>Backend bağlantısı başarılı.</p>
        <p><a style="color:#39d98a" href="/scan">Coin listesini görüntüle</a></p>
    </body>
    </html>
    """
