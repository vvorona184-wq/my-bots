import os
import time
import json
import requests
import statistics
import threading
from datetime import datetime, timezone, timedelta
from flask import Flask

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
ODDS_KEY = os.getenv("ODDS_API_KEY")
PORT = int(os.getenv("PORT", 10000))

if not all([TELEGRAM_TOKEN, CHAT_ID, ODDS_KEY]):
    raise SystemExit("❌ Нужны TELEGRAM_TOKEN, TELEGRAM_CHAT_ID и ODDS_API_KEY")

# --- ВЕБ-СЕРВИС ДЛЯ RENDER FREE ---
app = Flask(__name__)

@app.route("/")
def home():
    return "OK - Sport Bot v7 (regions + h2h/spreads/totals) is running! ✅", 200

@app.route("/health")
def health():
    return "OK", 200

def run_web():
    app.run(host="0.0.0.0", port=PORT)

threading.Thread(target=run_web, daemon=True).start()

SPORTS = [
    "icehockey_nhl", "icehockey_khl", "basketball_nba",
    "soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a",
    "soccer_germany_bundesliga", "soccer_france_ligue_one",
    "soccer_uefa_champs_league", "soccer_uefa_europa_league",
    "tennis_atp", "tennis_wta",
]

SPORT_NAMES = {
    "icehockey_nhl": "🏒 НХЛ",
    "icehockey_khl": "🏒 КХЛ",
    "basketball_nba": "🏀 НБА",
    "soccer_epl": "⚽ Англия",
    "soccer_spain_la_liga": "⚽ Испания",
    "soccer_italy_serie_a": "⚽ Италия",
    "soccer_germany_bundesliga": "⚽ Германия",
    "soccer_france_ligue_one": "⚽ Франция",
    "soccer_uefa_champs_league": "⚽ ЛЧ",
    "soccer_uefa_europa_league": "⚽ ЛЕ",
    "tennis_atp": "🎾 ATP",
    "tennis_wta": "🎾 WTA",
}

BETS_FILE = "bets.json"
HISTORY_FILE = "odds_history.json"
UPDATE_OFFSET_FILE = "update_offset.json"
SIGNAL_COOLDOWN_HOURS = 2
HISTORY_KEEP_DAYS = 3

# --- Утилиты ---
def load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default if default is not None else ([] if "bets" in path else {})

def save_json(path, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Save error {path}: {e}")

def send(msg: str):
    try:
        if len(msg) > 4000:
            msg = msg[:3990] + "…"
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": msg,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
    except Exception as e:
        print(f"TG error: {e}")

def get_last_update_id() -> int:
    data = load_json(UPDATE_OFFSET_FILE, {"id": 0})
    return int(data.get("id", 0))

def set_last_update_id(uid: int):
    save_json(UPDATE_OFFSET_FILE, {"id": uid})

# --- УЧЁТ СТАВОК ---
def handle_command(text: str):
    bets = load_json(BETS_FILE, [])
    if not isinstance(bets, list):
        bets = []

    parts = text.strip().split()
    if not parts:
        return
    cmd = parts[0].lower()

    if cmd == "/add":
        try:
            if len(parts) < 5:
                raise ValueError
            league = parts[1]
            stake = float(parts[-1])
            coef = float(parts[-2])
            team = " ".join(parts[2:-2])
            if not team:
                raise ValueError

            next_id = max((b.get("id", 0) for b in bets), default=0) + 1
            bets.append({
                "id": next_id,
                "league": league,
                "team": team,
                "coef": coef,
                "stake": stake,
                "result": "open",
                "date": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            })
            save_json(BETS_FILE, bets)
            send(
                f"✅ Ставка #{next_id} записана\n"
                f"{league} | {team} | Кэф {coef} | Сумма {stake}\n"
                f"После матча: /win {next_id} или /lose {next_id}"
            )
        except Exception:
            send("❌ Формат:\n/add НХЛ Boston Bruins 2.45 200\n"
                 "/add НБА Over 225.5 1.91 300\n"
                 "/add НХЛ Colorado -1.5 1.95 200")

    elif cmd in ("/win", "/lose"):
        try:
            bet_id = int(parts[1])
            for b in bets:
                if b["id"] == bet_id and b["result"] == "open":
                    b["result"] = "win" if cmd == "/win" else "lose"
                    b["profit"] = (b["coef"] - 1) * b["stake"] if cmd == "/win" else -b["stake"]
                    save_json(BETS_FILE, bets)
                    emoji = "🟢 Выигрыш" if cmd == "/win" else "🔴 Проигрыш"
                    send(f"{emoji} #{bet_id}\nПрибыль: {b['profit']:+.0f}")
                    return
            send("Ставка не найдена или уже закрыта")
        except Exception:
            send("Формат: /win 1  или  /lose 1")

    elif cmd == "/stats":
        closed = [b for b in bets if b.get("result") != "open"]
        if not closed:
            send("Пока нет закрытых ставок")
            return
        total_stake = sum(b["stake"] for b in closed)
        total_profit = sum(b.get("profit", 0) for b in closed)
        wins = sum(1 for b in closed if b["result"] == "win")
        roi = (total_profit / total_stake * 100) if total_stake else 0
        send(
            f"📊 <b>СТАТИСТИКА</b>\n"
            f"Всего: {len(closed)} | Выиграно: {wins}\n"
            f"Винрейт: {wins / len(closed) * 100:.1f}%\n"
            f"Оборот: {total_stake:.0f}\n"
            f"Прибыль: {total_profit:+.0f}\n"
            f"ROI: {roi:+.2f}%"
        )

    elif cmd == "/open":
        open_bets = [b for b in bets if b.get("result") == "open"]
        if not open_bets:
            send("Нет открытых ставок")
            return
        lines = ["📋 <b>Открытые:</b>"]
        for b in open_bets:
            lines.append(f"#{b['id']} {b['league']} {b['team']} {b['coef']} × {b['stake']}")
            send("\n".join(lines))

    elif cmd == "/help":
        send(
            "📖 <b>Команды</b>\n"
            "/add НХЛ Boston Bruins 2.45 200\n"
            "/add НБА Over 225.5 1.91 300\n"
            "/add НХЛ Colorado -1.5 1.95 200\n"
            "/win 1  |  /lose 1\n"
            "/open  |  /stats\n"
            "/help"
        )

def check_updates():
    try:
        last_id = get_last_update_id()
        r = requests.get(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates",
            params={"offset": last_id + 1, "timeout": 5},
            timeout=12,
        )
        data = r.json()
        for upd in data.get("result", []):
            uid = upd["update_id"]
            set_last_update_id(uid)
            text = upd.get("message", {}).get("text", "")
            if text.startswith("/"):
                handle_command(text)
    except Exception as e:
        print(f"Updates error: {e}")

# --- ГЛАВНЫЙ ФИЛЬТР v7 ---
def process_outcome(
    sport: str,
    g: dict,
    market_key: str,
    selection: str,
    point,
    plist: list,
    pinnacle: dict,
    betfair: dict,
    history: dict,
    sent_signals: dict,
    now: datetime,
    game_signals: set,
):
    if len(plist) < 3:
        return

    best = max(plist)
    avg = statistics.mean(plist)

    pin_price = pinnacle.get(selection)
    bet_price = betfair.get(selection)

    # Pinnacle обязателен
    if not pin_price:
        return

    # Value относительно Pinnacle
    value_vs_pin = (best / pin_price - 1) * 100

    if value_vs_pin < 6.0:
        return

    if not (1.55 <= best <= 4.50):
        return

    # Soft не должен быть слишком далеко от sharp
    if best > pin_price * 1.25:
        return

    if bet_price and abs(bet_price - best) / best > 0.15:
        return

    point_str = f"_{point}" if point is not None else ""
    hist_key = f"{g['id']}_{market_key}_{selection}{point_str}"

    prev = history.get(hist_key, {})
    prev_best = prev.get("best")
    drop = 0.0
    if prev_best:
        drop = (prev_best - best) / prev_best * 100

    history[hist_key] = {
        "best": best,
        "pin": pin_price,
        "time": now.isoformat(timespec="minutes"),
    }

    if prev_best is None:
        return

    strong_pin = pin_price <= avg * 0.97
    if drop < 1.5 and not strong_pin:
        return

    try:
        start = datetime.fromisoformat(g.get("commence_time", "").replace("Z", "+00:00"))
        hours_left = (start - now).total_seconds() / 3600
        if hours_left < 0.7 or hours_left > 36:
            return
    except Exception:
        hours_left = 99.0

    last_sent = sent_signals.get(hist_key)
    if last_sent:
        try:
            last_dt = datetime.fromisoformat(last_sent)
            if (now - last_dt).total_seconds() < SIGNAL_COOLDOWN_HOURS * 3600:
                return
        except Exception:
            pass

    # Не сигналим обе стороны одного матча
    game_side_key = f"{g['id']}_{market_key}"
    if game_side_key in game_signals:
        return
    game_signals.add(game_side_key)

    league = SPORT_NAMES.get(sport, sport)
    home = g.get("home_team", "")
    away = g.get("away_team", "")
    game_time = g.get("commence_time", "")[:16].replace("T", " ")
    search = f"{home} {away}".replace(" ", "+")

    if market_key == "h2h":
        market_label = "1X2 / Победа"
        bet_display = selection
        add_suggestion = f"/add {league.split()[-1]} {selection} {best} 200"
    elif market_key == "spreads":
        market_label = "Фора"
        sign = "+" if point and point > 0 else ""
        bet_display = f"{selection} {sign}{point}"
        add_suggestion = f"/add {league.split()[-1]} {selection} {sign}{point} {best} 200"
    else:
        market_label = "Тотал"
        bet_display = f"{selection} {point}"
        add_suggestion = f"/add {league.split()[-1]} {selection} {point} {best} 200"

    send(
        f"🎯 <b>VALUE +{value_vs_pin:.1f}% vs Pinnacle | {market_label}</b>\n"
        f"{league}\n"
        f"🏟 {home} vs {away}\n"
        f"Ставка: <b>{bet_display}</b>\n"
        f"Кэф: <b>{best}</b> | Pinnacle: <b>{pin_price}</b> | Средний: {avg:.2f}\n"
        f"📌 Betfair: {bet_price if bet_price else '—'}\n"
        f"📉 Падение кэфа: {drop:.1f}%\n"
        f"🕐 Начало: {game_time} | До матча: {hours_left:.1f}ч\n"
        f"⚠️ Проверь состав:\n"
        f"https://www.flashscore.com/search/?q={search}\n"
        f"Записать: {add_suggestion}"
    )

    sent_signals[hist_key] = now.isoformat(timespec="minutes")
    time.sleep(0.6)

def check_sport(sport: str, history: dict, sent_signals: dict):
    try:
        r = requests.get(
            f"https://api.the-odds-api.com/v4/sports/{sport}/odds",
            params={
                "apiKey": ODDS_KEY,
                "regions": "eu,uk,us",              # ← Вариант 1: все букмекеры из этих регионов
                "markets": "h2h,spreads,totals",
                "oddsFormat": "decimal",
            },
            timeout=30,
        )
        if r.status_code != 200:
            print(f"{sport} → {r.status_code}")
            return

        # Можно смотреть оставшиеся кредиты
        remaining = r.headers.get("x-requests-remaining")
        if remaining:
            print(f"{sport} | credits left: {remaining}")

        games = r.json()
        now = datetime.now(timezone.utc)

        for g in games:
            market_data = {"h2h": {}, "spreads": {}, "totals": {}}
            pinnacle = {"h2h": {}, "spreads": {}, "totals": {}}
            betfair = {"h2h": {}, "spreads": {}, "totals": {}}

            for book in g.get("bookmakers", []):
                key = book.get("key", "").lower()
                is_pinnacle = "pinnacle" in key
                is_betfair = "betfair" in key

                for market in book.get("markets", []):
                    mkey = market.get("key")
                    if mkey not in ("h2h", "spreads", "totals"):
                        continue

                    for o in market.get("outcomes", []):
                        name = o["name"]
                        price = o["price"]
                        point = o.get("point")

                        if mkey == "h2h":
                            sel = name
                            if name.lower() in ("draw", "ничья", "x"):
                                continue
                        else:
                            sel = f"{name}_{point}" if point is not None else name

                        market_data[mkey].setdefault(sel, []).append(price)

                        if is_pinnacle:
                            pinnacle[mkey][sel] = price
                        if is_betfair:
                            betfair[mkey][sel] = price

            game_signals = set()

            for mkey, outcomes in market_data.items():
                for sel, plist in outcomes.items():
                    if mkey == "h2h":
                        selection = sel
                        point = None
                    else:
                        if "_" in sel:
                            parts = sel.rsplit("_", 1)
                            selection = parts[0]
                            try:
                                point = float(parts[1])
                            except ValueError:
                                point = None
                        else:
                            selection = sel
                            point = None

                    process_outcome(
                        sport=sport,
                        g=g,
                        market_key=mkey,
                        selection=selection,
                        point=point,
                        plist=plist,
                        pinnacle=pinnacle[mkey],
                        betfair=betfair[mkey],
                        history=history,
                        sent_signals=sent_signals,
                        now=now,
                        game_signals=game_signals,
                    )

    except Exception as e:
        print(f"Error {sport}: {e}")

def prune_history(history: dict) -> dict:
    cutoff = datetime.now(timezone.utc) - timedelta(days=HISTORY_KEEP_DAYS)
    cleaned = {}
    for k, v in history.items():
        try:
            t = datetime.fromisoformat(v.get("time", "2000-01-01"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            if t >= cutoff:
                cleaned[k] = v
        except Exception:
            continue
    return cleaned

def main():
    send(
        "✅ <b>Спорт-бот v7 запущен</b>\n"
        "🌐 Веб-сервис активен\n"
        "🔍 Рынки: <b>1X2 + Фора + Тотал</b>\n"
        "📚 Источники: <b>все букмекеры EU + UK + US</b>\n"
        "Фильтры: Value vs Pinnacle + Steam + Cooldown\n"
        "🏒 НХЛ | КХЛ | 🏀 НБА | ⚽ Топ-лиги | 🎾 Теннис\n\n"
        "⚠️ Первый цикл только запоминает кэфы.\n"
        "Сигналы появятся со 2-го цикла (\~15 мин)."
    )

    last_check = 0
    sent_signals = {}

    while True:
        check_updates()

        if time.time() - last_check > 900:  # каждые 15 минут
            history = load_json(HISTORY_FILE, {})
            history = prune_history(history)

            for sport in SPORTS:
                check_sport(sport, history, sent_signals)
                time.sleep(2.0)

            save_json(HISTORY_FILE, history)
            last_check = time.time()
            print(f"Цикл завершён: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC")

        time.sleep(4)

if __name__ == "__main__":
    main()
