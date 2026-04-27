"""
╔══════════════════════════════════════════════════════════════╗
║       POLYMARKET SPORTS LATE-VALUE SCANNER v4               ║
║                                                              ║
║  Detecta juegos con resultado ya claro donde Polymarket      ║
║  todavía no actualizó el precio → edge real disponible       ║
║                                                              ║
║  Fuentes: ESPN (scores) + Polymarket Gamma API (precios)     ║
╚══════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

import aiohttp
from dotenv import load_dotenv

load_dotenv()

# ── Config ────────────────────────────────────────────────────
TRADING_MODE    = os.getenv("TRADING_MODE", "paper")
MIN_EDGE        = float(os.getenv("MIN_EDGE", "0.02"))
MIN_PRICE_CONF  = float(os.getenv("MIN_PRICE_CONFIDENCE", "0.85"))
BET_SIZE_USDC   = float(os.getenv("BET_SIZE_USDC", "2.0"))
SCAN_INTERVAL_S = int(os.getenv("SCAN_INTERVAL_S", "30"))

# ── APIs ──────────────────────────────────────────────────────
GAMMA_URL = "https://gamma-api.polymarket.com"
ESPN_URLS = {
    "NBA": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
    "NHL": "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard",
    "MLB": "https://site.api.espn.com/apis/site/v2/sports/baseball/mlb/scoreboard",
}

LOG_PATH    = Path(__file__).parent / "opportunities.log"
TRADES_PATH = Path(__file__).parent / "trades.log"

entered_ids:      set[str] = set()   # market_id_side ya ingresados
logged_expired:   set[str] = set()   # market_ids de expirados ya logueados
stats = {"scans": 0, "opportunities": 0, "entered": 0}


# ── PID lock ──────────────────────────────────────────────────
PID_FILE = Path("/tmp/scanner_bot.pid")

def acquire_pid_lock() -> None:
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text().strip())
            # Verificar si el proceso aún está corriendo
            os.kill(old_pid, 0)
            print(f"[ERROR] Ya hay un scanner corriendo (PID {old_pid}). Saliendo.")
            sys.exit(1)
        except (ProcessLookupError, ValueError):
            pass  # Proceso muerto o PID inválido — limpiar y continuar
    PID_FILE.write_text(str(os.getpid()))

def release_pid_lock() -> None:
    try:
        PID_FILE.unlink()
    except Exception:
        pass


def log(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"{ts} | {msg}")


# ═══════════════════════════════════════════════════════════════
# Utilidades de texto
# ═══════════════════════════════════════════════════════════════

def normalize_text(text: str) -> str:
    """Normaliza texto: minúsculas + quita tildes/diacríticos."""
    nfkd = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def word_set(text: str) -> set[str]:
    """Extrae palabras de 4+ letras como conjunto (texto ya normalizado)."""
    return set(re.findall(r"\b[a-z]{4,}\b", normalize_text(text)))


# ═══════════════════════════════════════════════════════════════
# ESPN: obtener juegos y sus estados
# ═══════════════════════════════════════════════════════════════

async def get_games(session: aiohttp.ClientSession) -> list[dict]:
    """Obtiene todos los juegos activos/terminados de ESPN."""
    all_games = []

    for sport, url in ESPN_URLS.items():
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status != 200:
                    continue
                data = await r.json()

            for event in data.get("events", []):
                status      = event.get("status", {})
                state       = status.get("type", {}).get("state", "")
                completed   = status.get("type", {}).get("completed", False)
                period      = status.get("period", 0)
                clock       = status.get("displayClock", "0:00")

                if state not in ("in", "post"):
                    continue

                comp        = (event.get("competitions") or [{}])[0]
                competitors = comp.get("competitors", [])

                teams = {}
                for c in competitors:
                    side  = c.get("homeAway", "away")
                    name  = c.get("team", {}).get("displayName", "?")
                    score = int(c.get("score", 0) or 0)
                    teams[side] = {"name": name, "score": score}

                home = teams.get("home", {})
                away = teams.get("away", {})

                if not home or not away:
                    continue

                home_score = home["score"]
                away_score = away["score"]
                diff       = abs(home_score - away_score)

                # Determinar certeza del resultado
                certainty = None

                if completed:
                    certainty = "FINAL"
                elif sport == "NBA":
                    if period == 4 and diff >= 20:
                        mins = _clock_to_mins(clock)
                        if mins <= 2:
                            certainty = "BLOWOUT"
                    elif period >= 5:  # OT
                        if diff >= 5:
                            certainty = "OT_SAFE"
                elif sport == "NHL":
                    if period >= 4 and diff >= 2:
                        certainty = "OT_SAFE"
                elif sport == "MLB":
                    if period >= 8 and diff >= 5:
                        certainty = "LOPSIDED"
                    elif period >= 9 and diff >= 3:
                        certainty = "LOPSIDED"

                if not certainty:
                    continue

                winner = home["name"] if home_score > away_score else away["name"]
                loser  = away["name"] if home_score > away_score else home["name"]

                all_games.append({
                    "sport":      sport,
                    "home":       home["name"],
                    "away":       away["name"],
                    "home_score": home_score,
                    "away_score": away_score,
                    "winner":     winner,
                    "loser":      loser,
                    "diff":       diff,
                    "total":      home_score + away_score,
                    "period":     period,
                    "clock":      clock,
                    "certainty":  certainty,
                    "completed":  completed,
                })

        except Exception as e:
            log(f"[ESPN/{sport}] {e}")

    return all_games


def _clock_to_mins(clock: str) -> float:
    try:
        p = clock.split(":")
        return int(p[0]) + int(p[1]) / 60
    except Exception:
        return 99.0


# ═══════════════════════════════════════════════════════════════
# Matching: juego ESPN ↔ mercado Polymarket
# ═══════════════════════════════════════════════════════════════

def both_teams_in_question(home: str, away: str, question: str) -> bool:
    """
    True si AMBOS equipos aparecen en la pregunta del mercado Y la pregunta
    es un matchup real (contiene "vs").

    Estrategia de 2 niveles:
    1. La pregunta debe contener "vs" → filtra preguntas tipo "Will X win?"
       que no son matchups directos (eliminando el falso positivo
       "Will Atlético Nacional win?" ≠ "Atlanta Hawks vs Knicks").
    2. El nickname (última palabra) de cada equipo debe aparecer como
       palabra completa en la pregunta normalizada.
       Ejemplo: "Wild vs. Stars" → ["wild", "stars"]
                Hawks  → "hawks" NOT IN ["wild", "stars"] → no match ✓
    """
    q_norm = normalize_text(question)

    # 1. La pregunta debe ser un matchup ("vs" obligatorio)
    if "vs" not in q_norm:
        return False

    q_words = word_set(question)

    # 2. Usar el nickname del equipo (última palabra) — es la más distintiva
    def nickname(team: str) -> str:
        parts = team.strip().split()
        return normalize_text(parts[-1]) if parts else ""

    home_nick = nickname(home)  # "New York Knicks" → "knicks"
    away_nick = nickname(away)  # "Atlanta Hawks"   → "hawks"

    # Nicknames de 3+ letras deben aparecer como palabras exactas en la pregunta
    if len(home_nick) >= 3 and len(away_nick) >= 3:
        return home_nick in q_words and away_nick in q_words

    # Fallback (equipos con nombres cortos): coincidencia de cualquier palabra
    def any_word_matches(team: str) -> bool:
        return bool(word_set(team) & q_words)

    return any_word_matches(home) and any_word_matches(away)


def winner_side(question: str, winner: str, outcomes: list) -> str | None:
    """
    Determina si el ganador corresponde a YES o NO.
    Retorna "YES", "NO", o None si no se puede determinar.
    """
    q_words     = word_set(question)
    winner_words = word_set(winner)

    # ¿El ganador aparece en la pregunta?
    if not (winner_words & q_words):
        return None

    # ¿El ganador aparece antes del "vs" (primer equipo)?
    q_norm = normalize_text(question)
    split  = q_norm.split(" vs") if " vs" in q_norm else q_norm.split(" v ")
    before_vs = split[0] if len(split) > 1 else q_norm[: len(q_norm) // 2]
    before_words = word_set(before_vs)

    winner_is_first = bool(winner_words & before_words)

    # El primer equipo normalmente es outcomes[0] = YES
    return "YES" if winner_is_first else "NO"


# ═══════════════════════════════════════════════════════════════
# Buscar oportunidades deportivas
# ═══════════════════════════════════════════════════════════════

async def find_opportunities(
    session: aiohttp.ClientSession,
    games:   list[dict],
    markets: list[dict],
) -> list[dict]:
    opps = []

    for game in games:
        home   = game["home"]
        away   = game["away"]
        winner = game["winner"]

        for m in markets:
            question = m.get("question") or m.get("title") or ""
            if not both_teams_in_question(home, away, question):
                continue

            # Parsear precios
            try:
                pr = m.get("outcomePrices", "[0.5,0.5]")
                prices = json.loads(pr) if isinstance(pr, str) else pr
                yes_p  = float(prices[0])
                no_p   = float(prices[1])
                raw_oc = m.get("outcomes", '["Yes","No"]')
                outcomes = json.loads(raw_oc) if isinstance(raw_oc, str) else raw_oc
            except Exception:
                continue

            liq = float(m.get("liquidity", 0) or 0)
            if liq < 1000:
                continue

            side = winner_side(question, winner, outcomes)
            if side is None:
                continue

            best_price = yes_p if side == "YES" else no_p

            if best_price < MIN_PRICE_CONF:
                continue

            edge = round(1.0 - best_price, 4)
            if edge < MIN_EDGE:
                continue

            opps.append({
                "type":        "SPORTS_LIVE",
                "sport":       game["sport"],
                "game":        f"{away} vs {home}",
                "score":       f"{game['away_score']}-{game['home_score']}",
                "winner":      winner,
                "certainty":   game["certainty"],
                "period":      game["period"],
                "question":    question[:70],
                "market_id":   m.get("conditionId") or m.get("id", ""),
                "side":        side,
                "token_price": best_price,
                "edge":        edge,
                "liquidity":   round(liq, 0),
            })

    return opps


# ═══════════════════════════════════════════════════════════════
# Mercados expirados sin resolver
# ═══════════════════════════════════════════════════════════════

async def find_expired(session: aiohttp.ClientSession) -> list[dict]:
    """
    Detecta mercados que ya expiraron pero aún no resolvieron.
    Solo loguea cada market_id UNA VEZ para no repetir en cada scan.
    """
    opps = []
    now  = time.time()
    try:
        async with session.get(
            f"{GAMMA_URL}/markets",
            params={"active": "true", "closed": "false", "limit": "500",
                    "order": "endDateIso", "ascending": "true"},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as r:
            if r.status != 200:
                return []
            data = await r.json()

        for m in data:
            end_str = m.get("endDateIso") or m.get("endDate") or ""
            try:
                end_ts = datetime.fromisoformat(end_str.replace("Z", "+00:00")).timestamp()
            except Exception:
                continue

            if end_ts >= now or (now - end_ts) > 48 * 3600:
                continue

            market_id = m.get("conditionId") or m.get("id", "")

            try:
                pr     = m.get("outcomePrices", "[0.5,0.5]")
                prices = json.loads(pr) if isinstance(pr, str) else pr
                yes_p  = float(prices[0])
                no_p   = float(prices[1])
            except Exception:
                continue

            liq = float(m.get("liquidity", 0) or 0)
            if liq < 500:
                continue

            for side, price in [("YES", yes_p), ("NO", no_p)]:
                edge = 1.0 - price
                if MIN_PRICE_CONF <= price < 0.995 and edge >= MIN_EDGE:
                    mkey = f"{market_id}_{side}"
                    hrs_overdue = (now - end_ts) / 3600
                    new_entry   = mkey not in logged_expired
                    logged_expired.add(mkey)
                    opps.append({
                        "type":         "EXPIRED_LAG",
                        "question":     (m.get("question") or "")[:70],
                        "market_id":    market_id,
                        "side":         side,
                        "token_price":  price,
                        "edge":         round(edge, 4),
                        "liquidity":    round(liq, 0),
                        "hrs_overdue":  round(hrs_overdue, 1),
                        "needs_verify": True,
                        "_new":         new_entry,   # solo para deduplicar prints
                    })
    except Exception as e:
        log(f"[EXPIRED] {e}")

    return opps


# ═══════════════════════════════════════════════════════════════
# Obtener mercados de Polymarket con cobertura deportiva
# ═══════════════════════════════════════════════════════════════

async def fetch_polymarket_markets(session: aiohttp.ClientSession) -> list[dict]:
    """
    Busca mercados por volumen (top 500) para detectar deportes en vivo.
    Los mercados deportivos con juego activo suelen tener volumen reciente.
    """
    try:
        async with session.get(
            f"{GAMMA_URL}/markets",
            params={"active": "true", "closed": "false",
                    "limit": "500", "order": "volume24hr", "ascending": "false"},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as r:
            if r.status == 200:
                return await r.json()
    except Exception as e:
        log(f"[ERROR] Polymarket: {e}")
    return []


# ═══════════════════════════════════════════════════════════════
# LOOP PRINCIPAL
# ═══════════════════════════════════════════════════════════════

async def run() -> None:
    log("=" * 60)
    log("  POLYMARKET SPORTS LATE-VALUE SCANNER v4")
    log(f"  modo={TRADING_MODE} | min_edge={MIN_EDGE:.0%} | "
        f"min_confianza={MIN_PRICE_CONF:.0%}")
    log(f"  scan cada {SCAN_INTERVAL_S}s | apuesta=${BET_SIZE_USDC}")
    log("=" * 60)

    async with aiohttp.ClientSession() as session:
        while True:
            stats["scans"] += 1
            log(f"[SCAN #{stats['scans']}] {datetime.now().strftime('%H:%M:%S')}")

            markets = await fetch_polymarket_markets(session)
            games   = await get_games(session)

            if games:
                log(f"[ESPN] {len(games)} juego(s) con resultado claro:")
                for g in games:
                    log(f"  [{g['sport']}] {g['away']} {g['away_score']} - "
                        f"{g['home_score']} {g['home']} "
                        f"| {g['certainty']} P{g['period']} {g['clock']}")
            else:
                log("[ESPN] Sin juegos con resultado claro ahora")

            sport_opps   = await find_opportunities(session, games, markets)
            expired_opps = await find_expired(session)

            # Filtrar expirados: solo mostrar los nuevos (no duplicar cada 30s)
            new_expired  = [o for o in expired_opps if o.pop("_new", False)]
            all_opps     = sport_opps + new_expired

            if all_opps:
                log(f"\n{'━'*20} {len(all_opps)} OPORTUNIDADES {'━'*20}")
                for opp in sorted(all_opps, key=lambda x: -x["edge"]):
                    icon = {"NBA": "🏀", "NHL": "🏒", "MLB": "⚾"}.get(opp.get("sport", ""), "⏰")
                    if opp["type"] == "SPORTS_LIVE":
                        log(f"  {icon} {opp['game']} {opp['score']} [{opp['certainty']}]")
                        log(f"     → {opp['question']}")
                        log(f"     → Comprar {opp['side']} a {opp['token_price']:.3f} | "
                            f"Edge {opp['edge']:.1%} | Liq ${opp['liquidity']:,.0f}")
                    else:
                        log(f"  ⏰ [EXPIRADO hace {opp['hrs_overdue']:.1f}h] {opp['question']}")
                        log(f"     → {opp['side']}={opp['token_price']:.3f} "
                            f"edge={opp['edge']:.1%} liq=${opp['liquidity']:,.0f} "
                            f"⚠️  VERIFICAR MANUALMENTE")

                    # Guardar en log
                    with open(LOG_PATH, "a") as f:
                        f.write(json.dumps({**opp, "ts": datetime.now().isoformat()}) + "\n")
                    stats["opportunities"] += 1

                    # Entrar automáticamente en sports (paper)
                    mkey = f"{opp['market_id']}_{opp['side']}"
                    if (opp["type"] == "SPORTS_LIVE"
                            and mkey not in entered_ids
                            and not opp.get("needs_verify")):
                        entered_ids.add(mkey)
                        trade = {
                            "entry_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "mode":       TRADING_MODE,
                            "size_usdc":  BET_SIZE_USDC,
                            **opp,
                        }
                        with open(TRADES_PATH, "a") as f:
                            f.write(json.dumps(trade) + "\n")
                        log(f"  ✅ [{TRADING_MODE.upper()}] ENTRÓ → {opp['side']} "
                            f"${BET_SIZE_USDC} | esperado: +${BET_SIZE_USDC * opp['edge']:.2f}")
                        stats["entered"] += 1

                log("━" * 55)
            else:
                log(f"  Sin oportunidades — próximo scan en {SCAN_INTERVAL_S}s")

            log(f"[STATS] scans={stats['scans']} opps={stats['opportunities']} "
                f"entradas={stats['entered']}")
            await asyncio.sleep(SCAN_INTERVAL_S)


if __name__ == "__main__":
    acquire_pid_lock()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        log("Detenido.")
    finally:
        release_pid_lock()
