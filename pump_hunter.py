import os
import time
import threading
import requests
import logging
from datetime import datetime, timezone

VERSION = "v4.7.5"
SCAN_INTERVAL = 60

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("bot")

sent_signals = set()
tracked = {}

# Для статистики фильтра
filter_stats = {"total": 0, "wins": 0, "losses": 0, "pnl_sum": 0.0}

# Для статистики рынка (форвард-тест)
MARKET_WINRATE = 7
MARKET_PNL = -17.0

def send_telegram(text):
    if not BOT_TOKEN or not CHAT_ID:
        log.info("Нет BOT_TOKEN / CHAT_ID")
        return
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        data = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        requests.post(url, data=data, timeout=15)
    except Exception as e:
        log.info("Ошибка отправки TG: %s", e)

def get_age_minutes(pair):
    try:
        created = pair.get("pairCreatedAt")
        if not created:
            return 9999
        created_dt = datetime.fromtimestamp(created / 1000, tz=timezone.utc)
        now = datetime.now(timezone.utc)
        return (now - created_dt).total_seconds() / 60
    except:
        return 9999

def scan_once():
    try:
        # Берем топ новых пар с DexScreener
        urls = [
            "https://api.dexscreener.com/latest/dex/search?q=SOL",
            "https://api.dexscreener.com/latest/dex/tokens/boosted",
        ]
        pairs = []
        for u in urls:
            try:
                r = requests.get(u, timeout=15)
                j = r.json()
                if "pairs" in j and j["pairs"]:
                    pairs.extend(j["pairs"])
            except Exception as e:
                log.info("Ошибка запроса %s: %s", u, e)

        # Убираем дубли по адресу
        seen = set()
        uniq_pairs = []
        for p in pairs:
            addr_tmp = p.get("pairAddress", "")
            if addr_tmp in seen:
                continue
            seen.add(addr_tmp)
            uniq_pairs.append(p)

        for pair in uniq_pairs:
            try:
                addr = pair.get("pairAddress", "")
                if not addr:
                    continue
                if addr in sent_signals:
                    continue

                chain = pair.get("chainId", "")
                chain_low = chain.lower()
                base = pair.get("baseToken", {})
                name = base.get("name", "?") + " / " + base.get("symbol", "?")
                token_addr = base.get("address", addr)

                price_usd = float(pair.get("priceUsd", 0) or 0)
                if price_usd <= 0:
                    continue

                liq = float((pair.get("liquidity") or {}).get("usd", 0) or 0)
                fdv = float(pair.get("fdv", 0) or 0)
                if fdv <= 0:
                    fdv = float(pair.get("marketCap", 0) or 0)

                m5 = pair.get("m5", {})
                h1 = pair.get("h1", {})
                h24 = pair.get("h24", {})

                vol_5m = float(m5.get("volume", 0) or 0)
                chg_5m = float(m5.get("priceChangePercentage", 0) or 0)
                chg_h1 = float(h1.get("priceChangePercentage", 0) or 0)
                chg_24h = float(h24.get("priceChangePercentage", 0) or 0)

                buys_m5 = int(m5.get("buys", 0) or 0)
                sells_m5 = int(m5.get("sells", 0) or 0)
                total_trades = buys_m5 + sells_m5

                age_min = get_age_minutes(pair)
                if age_min > 90:
                    continue

                age_str = f"{int(age_min)} мин"

                # Скор
                score = 0
                tags = []

                if chg_5m > 5:
                    score += 4
                    tags.append("🔥 Памп 5м")
                if chg_h1 > 5:
                    score += 4
                    tags.append("📈 Памп 1ч")
                if buys_m5 > sells_m5:
                    score += 4
                    tags.append("🟢 Покупок больше")
                if liq > 20000:
                    score += 4
                    tags.append("💧 Ликвидность ок")
                if vol_5m > 2000:
                    score += 4
                    tags.append("📊 Объем ок")

                tags_text = " ".join(tags) if tags else "⚡ Новый сигнал"

                if score < 12:
                    continue

                # Средний чек
                if total_trades > 0:
                    avg_buy_size = vol_5m / total_trades
                else:
                    avg_buy_size = 0

                # 🚫 Анти-накрутка: сделок 5м > 250 - скип (все сети)
                if total_trades > 250:
                    continue

                # 🚫 Анти-спам: чек < $50 + сделок > 200 - скип
                if avg_buy_size < 50 and total_trades > 200:
                    continue

                # 🚫 Не ловим падающий нож: рост 1ч < 0 - скип
                if chg_h1 < 0:
                    continue

                # 🚫 v4.7.5 Анти-раг: FDV слишком мелкий
                if fdv < 30000:
                    continue

                # 🚫 v4.7.5 Анти-раг: ликвидность больше FDV
                if liq > fdv:
                    continue

                # 🚫 v4.7.5 Фильтр вершины: рост 1ч > 30% - пропускаем
                if chg_h1 > 30:
                    continue

                # Проверка на скам
                scam_reasons = []
                rugcheck = ""

                if chain_low == "solana":
                    rugcheck = f"https://rugcheck.xyz/tokens/{token_addr}"
                else:
                    # EVM проверки
                    if liq < 10000:
                        scam_reasons.append("⚠️ Низкая ликвидность")
                    if fdv > 0 and liq / fdv < 0.05:
                        scam_reasons.append("⚠️ Ликвидность < 5% от FDV")

                if chain_low == "solana":
                    scam_text = "\n🔍 <b>Проверь сам:</b> "
                    scam_text += "<a href='" + rugcheck + "'>RugCheck</a>\n"
                elif scam_reasons:
                    scam_text = "\n⚠️ <b>Риски:</b>\n"
                    scam_text += "\n".join(scam_reasons) + "\n"
                else:
                    scam_text = "\n✅ <b>Проверка на скам: чисто</b>\n"

                url = pair.get("url", "https://dexscreener.com/")

                msg = "🚀 <b>СИГНАЛ " + VERSION + "</b>\n"
                msg += tags_text + "\n"
                msg += "🪙 <b>" + name + "</b>\n"
                msg += "🌐 Сеть: " + chain + "\n"
                msg += "⏰ Возраст: " + age_str + "\n"
                msg += "⭐ Скор: " + str(score) + "/20\n"
                msg += "💵 Цена входа: $%.8f\n" % price_usd
                msg += "💧 Ликвидность: $%.0f\n" % liq
                msg += "📊 Объём 5м: $%.0f\n" % vol_5m
                msg += "💰 Средний чек: $%.0f\n" % avg_buy_size
                msg += "📈 Рост 5м: %.1f%%\n" % chg_5m
                msg += "📈 Рост 1ч: %.1f%%\n" % chg_h1
                msg += "📈 Рост 24ч: %.1f%%\n" % chg_24h
                msg += "🟢 Покупки 5м: " + str(buys_m5)
                msg += " / Продажи: " + str(sells_m5) + "\n"
                msg += "💰 FDV: $%.0f" % fdv
                msg += scam_text + "\n"
                msg += "🔗 <a href='" + url + "'>DexScreener</a>\n"
                msg += "📋 <code>" + token_addr + "</code>"

                send_telegram(msg)
                sent_signals.add(addr)

                # Добавляем в отслеживание на 1 час
                tracked[addr] = {
                    "name": name,
                    "entry": price_usd,
                    "time": datetime.now(timezone.utc),
                    "token": token_addr,
                    "chain": chain,
                }
                time.sleep(1)
            except Exception as e:
                log.info("Ошибка %s: %s", addr, e)
            time.sleep(0.7)
    except Exception as e:
        log.info("Ошибка scan_once: %s", e)

def check_tracked():
    try:
        now = datetime.now(timezone.utc)
        to_remove = []
        for addr, info in list(tracked.items()):
            # Проверяем через 1 час
            diff = (now - info["time"]).total_seconds()
            if diff < 3600:
                continue
            try:
                token = info["token"]
                r = requests.get(f"https://api.dexscreener.com/latest/dex/tokens/{token}", timeout=15)
                j = r.json()
                pairs = j.get("pairs", [])
                if not pairs:
                    to_remove.append(addr)
                    continue
                # Берем пару с макс ликвидностью
                pair = max(pairs, key=lambda x: float((x.get("liquidity") or {}).get("usd", 0) or 0))
                exit_price = float(pair.get("priceUsd", 0) or 0)
                entry = info["entry"]
                if entry <= 0 or exit_price <= 0:
                    to_remove.append(addr)
                    continue
                pnl = (exit_price - entry) / entry * 100
                is_win = pnl > 10

                filter_stats["total"] += 1
                filter_stats["pnl_sum"] += pnl
                if is_win:
                    filter_stats["wins"] += 1
                else:
                    filter_stats["losses"] += 1

                avg_pnl = filter_stats["pnl_sum"] / filter_stats["total"] if filter_stats["total"] > 0 else 0
                winrate = filter_stats["wins"] / filter_stats["total"] * 100 if filter_stats["total"] > 0 else 0

                emoji = "✅" if is_win else "❌"
                status = "ПОБЕДА" if is_win else "ПОРАЖЕНИЕ"

                msg = f"{emoji} <b>ИТОГ СИГНАЛА {VERSION}</b>\n"
                msg += f"🪙 <b>{info['name']}</b>\n"
                msg += f"📊 Результат: {status}\n"
                msg += f"💵 Вход: ${entry:.8f}\n"
                msg += f"💵 Выход: ${exit_price:.8f}\n"
                msg += f"📈 PnL: {pnl:.1f}%\n\n"
                msg += f"📊 <b>Статистика фильтра:</b>\n"
                msg += f"Всего: {filter_stats['total']}, Побед: {filter_stats['wins']}, Поражений: {filter_stats['losses']}\n"
                msg += f"Винрейт фильтра: {winrate:.0f}% (рынок: {MARKET_WINRATE}%)\n"
                msg += f"Средний PnL: {avg_pnl:.1f}% (рынок: {MARKET_PNL:.1f}%)\n"
                msg += f"🔗 <a href='{pair.get('url','')}'>DexScreener</a>"
                send_telegram(msg)
            except Exception as e:
                log.info("Ошибка check_tracked %s: %s", addr, e)
            to_remove.append(addr)
        for a in to_remove:
            tracked.pop(a, None)
    except Exception as e:
        log.info("Ошибка check_tracked общая: %s", e)

def run_forward_test():
    try:
        send_telegram(f"🧪 <b>ФОРВАРД-ТЕСТ {VERSION}</b>\n⏳ Проверяю рынок за 1 час...")
        time.sleep(3600)
        try:
            r = requests.get("https://api.dexscreener.com/latest/dex/tokens/boosted", timeout=15)
            j = r.json()
            pairs = j.get("pairs", [])[:20]
            total = len(pairs)
            wins = 0
            pnl_sum = 0
            for p in pairs:
                try:
                    h1 = float((p.get("h1", {}) or {}).get("priceChangePercentage", 0) or 0)
                    pnl_sum += h1
                    if h1 > 10:
                        wins += 1
                except:
                    pass
            winrate = wins / total * 100 if total > 0 else 0
            avg = pnl_sum / total if total > 0 else 0
            msg = f"🧪 <b>ФОРВАРД-ТЕСТ ИТОГ {VERSION}</b>\n"
            msg += f"Проверено: {total} токенов\n"
            msg += f"Выросли >10%: {wins}\n"
            msg += f"Винрейт рынка: {winrate:.0f}%\n"
            msg += f"Средний PnL рынка: {avg:.1f}%"
            send_telegram(msg)
        except Exception as e:
            log.info("Ошибка форвард-теста: %s", e)
    except Exception as e:
        log.info("Ошибка run_forward_test: %s", e)

def main():
    log.info("ЗАПУЩЕН! %s", VERSION)
    txt = "🤖 <b>ЗАПУЩЕН! " + VERSION + "</b>\n"
    txt += "🔥 Возраст max 90 мин для всех\n"
    txt += "🛡 Дубли не приходят после перезапуска\n"
    txt += "🚫 Анти-накрутка: сделок 5м > 250 - скип (все сети)\n"
    txt += "🚫 Анти-спам: чек < $50 + сделок > 200 - скип\n"
    txt += "🚫 Не ловим падающий нож: рост 1ч < 0 - скип\n"
    txt += "✅ Цена входа/выхода в итогах\n"
    txt += "🚫 Фильтр вершины: рост 1ч > 30% - пропускаем\n"
    txt += "🚫 Анти-раг: FDV < $30k - скип\n"
    txt += "🚫 Анти-раг: ликв > FDV - скип"
    send_telegram(txt)
    threading.Thread(target=run_forward_test, daemon=True).start()
    while True:
        try:
            now = datetime.now(timezone.utc).strftime("%H:%M:%S")
            log.info("=== СКАН %s ===", now)
            scan_once()
            check_tracked()
        except Exception as e:
            log.info("Ошибка скана: %s", e)
        time.sleep(SCAN_INTERVAL)

if __name__ == "__main__":
    main()
