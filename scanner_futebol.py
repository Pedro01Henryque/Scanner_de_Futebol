"""
SCANNER +EV FUTEBOL 2.0
Modelo híbrido: Poisson + frequências históricas (janelas de 10 e 20 jogos).
Mantém The Odds API, Football-Data CSV (25/26 + 26/27), Gemini opcional e Telegram.
"""

from __future__ import annotations

import html
import math
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pandas as pd
import requests

try:
    from google import genai
except ImportError:
    genai = None


# =============================================================================
# CONFIGURAÇÕES
# =============================================================================

BRT = timezone(timedelta(hours=-3))
GEMINI_MODEL = "gemini-2.5-flash"

# Critérios de seleção. EV = P(modelo) * odd - 1.
MIN_EV = 0.02                 # EV mínimo de +2%
MIN_EDGE_PP = 0.02            # vantagem mínima de 2 p.p. sobre prob. sem margem do mercado
MIN_SAMPLE_10 = 6
MIN_SAMPLE_20 = 10
PRIOR_MATCHES = 5.0           # regularização das médias para a média da liga
WEIGHT_RECENT_10 = 0.60
WEIGHT_WINDOW_20 = 0.40
WEIGHT_POISSON = 0.65
WEIGHT_EMPIRICAL = 0.35
MAX_BACKTEST_MATCHES = 250

LEAGUES = [
    {
        "name": "Brasileirão Série A",
        "odds_key": "soccer_brazil_campeonato",
        "csv_urls": ["https://www.football-data.co.uk/new/BRA.csv"],
        "format": "new",
    },
    {
        "name": "MLS (EUA)",
        "odds_key": "soccer_usa_mls",
        "csv_urls": ["https://www.football-data.co.uk/new/USA.csv"],
        "format": "new",
    },
    {
        "name": "Premier League",
        "odds_key": "soccer_epl",
        "csv_urls": [
            "https://www.football-data.co.uk/mmz4281/2526/E0.csv",
            "https://www.football-data.co.uk/mmz4281/2627/E0.csv",
        ],
        "format": "old",
    },
    {
        "name": "La Liga",
        "odds_key": "soccer_spain_la_liga",
        "csv_urls": [
            "https://www.football-data.co.uk/mmz4281/2526/SP1.csv",
            "https://www.football-data.co.uk/mmz4281/2627/SP1.csv",
        ],
        "format": "old",
    },
    {
        "name": "Serie A (Itália)",
        "odds_key": "soccer_italy_serie_a",
        "csv_urls": [
            "https://www.football-data.co.uk/mmz4281/2526/I1.csv",
            "https://www.football-data.co.uk/mmz4281/2627/I1.csv",
        ],
        "format": "old",
    },
    {
        "name": "Bundesliga",
        "odds_key": "soccer_germany_bundesliga",
        "csv_urls": [
            "https://www.football-data.co.uk/mmz4281/2526/D1.csv",
            "https://www.football-data.co.uk/mmz4281/2627/D1.csv",
        ],
        "format": "old",
    },
    {
        "name": "Ligue 1 (França)",
        "odds_key": "soccer_france_ligue_one",
        "csv_urls": [
            "https://www.football-data.co.uk/mmz4281/2526/F1.csv",
            "https://www.football-data.co.uk/mmz4281/2627/F1.csv",
        ],
        "format": "old",
    },
    {
        "name": "UEFA Champions League",
        "odds_key": "soccer_uefa_champs_league",
        "csv_urls": [],  # Sem CSV histórico configurado: não estimar probabilidades.
        "format": None,
    },
]

ALIASES = {
    # Brasil
    "atletico mineiro": "atletico-mg",
    "athletico paranaense": "athletico-pr",
    "red bull bragantino": "bragantino",
    "vasco da gama": "vasco",
    # MLS (EUA)
    "inter miami cf": "inter miami",
    "los angeles fc": "los angeles fc",
    "la galaxy": "los angeles galaxy",
    "new york city fc": "new york city",
    "new york red bulls": "new york red bulls",
    "atlanta united fc": "atlanta utd",
    "orlando city sc": "orlando city",
    "columbus crew": "columbus crew",
    "fc cincinnati": "cincinnati",
    "seattle sounders fc": "seattle sounders",
    "minnesota united fc": "minnesota united",
    "real salt lake": "real salt lake",
    "houston dynamo fc": "houston dynamo",
    "vancouver whitecaps fc": "vancouver whitecaps",
    "charlotte fc": "charlotte",
    "cf montreal": "montreal",
    "toronto fc": "toronto fc",
    "philadelphia union": "philadelphia union",
    "dc united": "dc united",
    "chicago fire fc": "chicago fire",
    "new england revolution": "new england revolution",
    "nashville sc": "nashville sc",
    "sporting kansas city": "sporting kansas city",
    "st louis city sc": "st. louis city",
    "colorado rapids": "colorado rapids",
    "fc dallas": "fc dallas",
    "austin fc": "austin fc",
    "portland timbers": "portland timbers",
    "san jose earthquakes": "san jose earthquakes",
    # Inglaterra
    "manchester united": "man united",
    "manchester city": "man city",
    "nottingham forest": "nott'm forest",
    "newcastle united": "newcastle",
    "tottenham hotspur": "tottenham",
    "west ham united": "west ham",
    "wolverhampton wanderers": "wolves",
    "brighton and hove albion": "brighton",
    "leicester city": "leicester",
    "ipswich town": "ipswich",
    # Espanha
    "atletico madrid": "ath madrid",
    "athletic bilbao": "ath bilbao",
    "real betis": "betis",
    "real sociedad": "sociedad",
    "celta vigo": "celta",
    "rayo vallecano": "vallecano",
    "deportivo alaves": "alaves",
    # Itália
    "inter milan": "inter",
    "ac milan": "milan",
    "as roma": "roma",
    "ss lazio": "lazio",
    "hellas verona": "verona",
    # Alemanha
    "bayern munich": "bayern munich",
    "borussia dortmund": "dortmund",
    "bayer leverkusen": "leverkusen",
    "borussia monchengladbach": "m'gladbach",
    "eintracht frankfurt": "ein frankfurt",
    "rb leipzig": "rb leipzig",
    "vfb stuttgart": "stuttgart",
    "sc freiburg": "freiburg",
    "mainz 05": "mainz",
    # França
    "paris saint germain": "paris sg",
    "paris saint-germain": "paris sg",
    "olympique marseille": "marseille",
    "olympique lyonnais": "lyon",
    "as monaco": "monaco",
    "stade rennais": "rennes",
    "stade brestois": "brest",
    "rc lens": "lens",
    "losc lille": "lille",
    "ogc nice": "nice",
}


# =============================================================================
# DATAS, NOMES E COLETA
# =============================================================================

def normalize_team(name: Any) -> str:
    value = unicodedata.normalize("NFKD", str(name))
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r"[^a-z0-9\s'-]", "", value.lower()).strip()
    return ALIASES.get(value, value)


def tomorrow_window_brt() -> tuple[datetime, datetime, str]:
    now = datetime.now(BRT)
    start = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    end = start.replace(hour=23, minute=59, second=59)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc), start.strftime("%d/%m/%Y")


def parse_match_date(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors="coerce", dayfirst=True, utc=True)


def load_league_csvs(urls: list[str], fmt: str) -> pd.DataFrame:
    frames = []
    if fmt == "new":
        mapping = {
            "Date": "date", "Home": "home", "Away": "away",
            "HG": "home_goals", "AG": "away_goals",
        }
    else:
        mapping = {
            "Date": "date", "HomeTeam": "home", "AwayTeam": "away",
            "FTHG": "home_goals", "FTAG": "away_goals",
        }

    for url in urls:
        try:
            raw = pd.read_csv(url, on_bad_lines="skip")
        except Exception as exc:
            print(f"  [Aviso] Falha ao baixar CSV {url}: {exc}")
            continue

        missing = [col for col in mapping if col not in raw.columns]
        if missing:
            print(f"  [Aviso] CSV {url} sem colunas esperadas: {missing}")
            continue

        df_part = raw[list(mapping)].rename(columns=mapping).copy()
        frames.append(df_part)

    if not frames:
        raise RuntimeError(f"Nenhum CSV disponível para {urls}")

    df = pd.concat(frames, ignore_index=True)
    df["date"] = parse_match_date(df["date"])
    df["home_goals"] = pd.to_numeric(df["home_goals"], errors="coerce")
    df["away_goals"] = pd.to_numeric(df["away_goals"], errors="coerce")
    df = df.dropna(subset=["date", "home", "away", "home_goals", "away_goals"])
    df["home"] = df["home"].astype(str).map(normalize_team)
    df["away"] = df["away"].astype(str).map(normalize_team)
    df["home_goals"] = df["home_goals"].astype(int)
    df["away_goals"] = df["away_goals"].astype(int)
    df["total_goals"] = df["home_goals"] + df["away_goals"]
    df["over25"] = (df["total_goals"] >= 3).astype(int)
    df = df.drop_duplicates(subset=["date", "home", "away"])
    return df.sort_values("date").reset_index(drop=True)


def fetch_odds(api_key: str, league_key: str, start: datetime, end: datetime) -> list[dict]:
    url = f"https://api.the-odds-api.com/v4/sports/{league_key}/odds"
    params = {
        "apiKey": api_key,
        "regions": "eu,uk,us",
        "markets": "totals",
        "oddsFormat": "decimal",
        "commenceTimeFrom": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commenceTimeTo": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    response = requests.get(url, params=params, timeout=30)
    if response.status_code == 404:
        return []
    response.raise_for_status()
    return response.json()


# =============================================================================
# ODDS: MELHOR PREÇO, CASA E PROBABILIDADE DE MERCADO SEM MARGEM
# =============================================================================

def extract_totals_odds(event: dict) -> dict:
    best_over = None
    best_over_bookie = None
    best_under = None
    best_under_bookie = None
    paired_market_probs = []

    for bookmaker in event.get("bookmakers", []):
        bookie_title = bookmaker.get("title", bookmaker.get("key", ""))
        book_over = None
        book_under = None

        for market in bookmaker.get("markets", []):
            if market.get("key") != "totals":
                continue
            for outcome in market.get("outcomes", []):
                try:
                    point = float(outcome.get("point"))
                    price = float(outcome.get("price"))
                except (TypeError, ValueError):
                    continue
                if abs(point - 2.5) > 1e-9 or price <= 1:
                    continue

                name = str(outcome.get("name", "")).lower()
                if name == "over":
                    book_over = price if book_over is None else max(book_over, price)
                    if best_over is None or price > best_over:
                        best_over = price
                        best_over_bookie = bookie_title
                elif name == "under":
                    book_under = price if book_under is None else max(book_under, price)
                    if best_under is None or price > best_under:
                        best_under = price
                        best_under_bookie = bookie_title

        if book_over and book_under:
            inv_over = 1 / book_over
            inv_under = 1 / book_under
            total = inv_over + inv_under
            paired_market_probs.append({
                "over": inv_over / total,
                "under": inv_under / total,
            })

    market_over = (
        sum(x["over"] for x in paired_market_probs) / len(paired_market_probs)
        if paired_market_probs else None
    )
    market_under = (
        sum(x["under"] for x in paired_market_probs) / len(paired_market_probs)
        if paired_market_probs else None
    )

    return {
        "odd_over": best_over,
        "bookie_over": best_over_bookie,
        "odd_under": best_under,
        "bookie_under": best_under_bookie,
        "market_over_novig": market_over,
        "market_under_novig": market_under,
        "bookmakers_paired": len(paired_market_probs),
    }


# =============================================================================
# MODELO HÍBRIDO: FREQUÊNCIA EMPÍRICA + POISSON, JANELAS 10 E 20
# =============================================================================

@dataclass
class TeamWindowStats:
    n_home: int
    n_away: int
    home_scored: float
    home_conceded: float
    away_scored: float
    away_conceded: float
    home_over_rate: float
    away_over_rate: float


def poisson_pmf(k: int, lam: float) -> float:
    if lam < 0:
        return 0.0
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def poisson_total_under25(lambda_home: float, lambda_away: float) -> float:
    # P(total gols <= 2) = soma de P(H=i) * P(A=j) para i + j <= 2
    probability = 0.0
    for home_goals in range(3):
        for away_goals in range(3 - home_goals):
            probability += (
                poisson_pmf(home_goals, lambda_home)
                * poisson_pmf(away_goals, lambda_away)
            )
    return min(1.0, max(0.0, probability))


def league_baselines(history: pd.DataFrame) -> dict:
    if history.empty:
        raise ValueError("Histórico vazio.")
    return {
        "home_goals": max(0.5, float(history["home_goals"].mean())),
        "away_goals": max(0.5, float(history["away_goals"].mean())),
        "over_rate": float(history["over25"].mean()),
    }


def shrink_mean(sample_mean: float, n: int, prior_mean: float) -> float:
    return (sample_mean * n + prior_mean * PRIOR_MATCHES) / (n + PRIOR_MATCHES)


def get_team_window_stats(
    history: pd.DataFrame,
    home_team: str,
    away_team: str,
    window: int,
    baselines: dict,
) -> Optional[tuple[TeamWindowStats, float, float]]:
    home_matches = history[history["home"] == home_team].tail(window)
    away_matches = history[history["away"] == away_team].tail(window)

    n_home = len(home_matches)
    n_away = len(away_matches)
    min_required = MIN_SAMPLE_10 if window == 10 else MIN_SAMPLE_20
    if n_home < min_required or n_away < min_required:
        return None

    home_scored = shrink_mean(
        float(home_matches["home_goals"].mean()), n_home, baselines["home_goals"]
    )
    home_conceded = shrink_mean(
        float(home_matches["away_goals"].mean()), n_home, baselines["away_goals"]
    )
    away_scored = shrink_mean(
        float(away_matches["away_goals"].mean()), n_away, baselines["away_goals"]
    )
    away_conceded = shrink_mean(
        float(away_matches["home_goals"].mean()), n_away, baselines["home_goals"]
    )

    home_over = shrink_mean(
        float(home_matches["over25"].mean()), n_home, baselines["over_rate"]
    )
    away_over = shrink_mean(
        float(away_matches["over25"].mean()), n_away, baselines["over_rate"]
    )

    stats = TeamWindowStats(
        n_home=n_home,
        n_away=n_away,
        home_scored=home_scored,
        home_conceded=home_conceded,
        away_scored=away_scored,
        away_conceded=away_conceded,
        home_over_rate=home_over,
        away_over_rate=away_over,
    )

    # Modelo multiplicativo de forças relativas à média da liga (Dixon-Coles base)
    lambda_home = max(0.05, (home_scored * away_conceded) / baselines["home_goals"])
    lambda_away = max(0.05, (away_scored * home_conceded) / baselines["away_goals"])
    return stats, lambda_home, lambda_away


def estimate_window(
    history: pd.DataFrame,
    home_team: str,
    away_team: str,
    window: int,
) -> Optional[dict]:
    if len(history) < 20:
        return None
    baselines = league_baselines(history)
    result = get_team_window_stats(
        history, home_team, away_team, window, baselines
    )
    if result is None:
        return None

    stats, lambda_home, lambda_away = result
    p_under_poisson = poisson_total_under25(lambda_home, lambda_away)
    p_over_poisson = 1 - p_under_poisson

    p_over_empirical = (stats.home_over_rate + stats.away_over_rate) / 2
    p_over = (
        WEIGHT_POISSON * p_over_poisson
        + WEIGHT_EMPIRICAL * p_over_empirical
    )
    p_over = min(0.99, max(0.01, p_over))
    return {
        "p_over": p_over,
        "p_under": 1 - p_over,
        "lambda_home": lambda_home,
        "lambda_away": lambda_away,
        "total_lambda": lambda_home + lambda_away,
        "n_home": stats.n_home,
        "n_away": stats.n_away,
        "p_over_poisson": p_over_poisson,
        "p_over_empirical": p_over_empirical,
    }


def estimate_match_probability(
    all_history: pd.DataFrame,
    home_team: str,
    away_team: str,
    kickoff: datetime,
) -> Optional[dict]:
    history = all_history[all_history["date"] < pd.Timestamp(kickoff)].copy()
    if len(history) < 30:
        return None

    result10 = estimate_window(history, home_team, away_team, 10)
    result20 = estimate_window(history, home_team, away_team, 20)

    if result10 is None and result20 is None:
        return None
    if result10 is None:
        result10 = result20
        weight10, weight20 = 0.0, 1.0
    elif result20 is None:
        result20 = result10
        weight10, weight20 = 1.0, 0.0
    else:
        weight10, weight20 = WEIGHT_RECENT_10, WEIGHT_WINDOW_20

    p_over = weight10 * result10["p_over"] + weight20 * result20["p_over"]
    lambda_home = (
        weight10 * result10["lambda_home"] + weight20 * result20["lambda_home"]
    )
    lambda_away = (
        weight10 * result10["lambda_away"] + weight20 * result20["lambda_away"]
    )

    n_home = min(result10["n_home"], result20["n_home"])
    n_away = min(result10["n_away"], result20["n_away"])
    divergence = abs(result10["p_over"] - result20["p_over"])

    sample_score = min(1.0, min(n_home, n_away) / 15)
    agreement_score = max(0.0, 1 - divergence)
    confidence_index = round(100 * sample_score * agreement_score, 1)

    return {
        "p_over": p_over,
        "p_under": 1 - p_over,
        "lambda_home": lambda_home,
        "lambda_away": lambda_away,
        "total_lambda": lambda_home + lambda_away,
        "p_over_10": result10["p_over"],
        "p_over_20": result20["p_over"],
        "n_home": n_home,
        "n_away": n_away,
        "divergence_10_20_pp": divergence * 100,
        "confidence_index": confidence_index,
    }


# =============================================================================
# ANÁLISE DE OPORTUNIDADES
# =============================================================================

def analyze_event(
    event: dict,
    league_name: str,
    history: pd.DataFrame,
) -> Optional[dict]:
    home_raw = event.get("home_team", "")
    away_raw = event.get("away_team", "")
    home = normalize_team(home_raw)
    away = normalize_team(away_raw)

    kickoff = datetime.fromisoformat(
        event["commence_time"].replace("Z", "+00:00")
    )
    kickoff_brt = kickoff.astimezone(BRT)

    model = estimate_match_probability(history, home, away, kickoff)
    if model is None:
        return None

    odds = extract_totals_odds(event)
    candidates = []

    for market, probability_key, odd_key, bookie_key, market_prob_key in [
        ("Over 2.5", "p_over", "odd_over", "bookie_over", "market_over_novig"),
        ("Under 2.5", "p_under", "odd_under", "bookie_under", "market_under_novig"),
    ]:
        probability = model[probability_key]
        odd = odds[odd_key]
        market_probability = odds[market_prob_key]

        if odd is None or market_probability is None:
            continue

        ev = probability * odd - 1
        edge_pp = probability - market_probability
        fair_odd = 1 / probability if probability > 0 else None

        # Quarter-Kelly com teto de 2.0% da banca para gestão de risco
        kelly_full = ev / (odd - 1) if odd > 1 else 0.0
        quarter_kelly_pct = min(2.0, max(0.0, kelly_full * 0.25 * 100))

        candidates.append({
            "market": market,
            "probability": probability,
            "odd": odd,
            "bookie": odds[bookie_key] or "Mercado",
            "fair_odd": fair_odd,
            "ev": ev,
            "edge_pp": edge_pp,
            "market_probability": market_probability,
            "quarter_kelly_pct": quarter_kelly_pct,
        })

    if not candidates:
        return None

    best = max(candidates, key=lambda x: x["ev"])
    if best["ev"] < MIN_EV or best["edge_pp"] < MIN_EDGE_PP:
        return None

    return {
        "league": league_name,
        "kickoff_brt": kickoff_brt.strftime("%d/%m %H:%M"),
        "home": home_raw,
        "away": away_raw,
        "fixture": f"{home_raw} x {away_raw}",
        "market": best["market"],
        "odd": best["odd"],
        "bookie": best["bookie"],
        "model_probability": best["probability"],
        "market_probability_novig": best["market_probability"],
        "fair_odd": best["fair_odd"],
        "edge_pp": best["edge_pp"] * 100,
        "ev_pct": best["ev"] * 100,
        "quarter_kelly_pct": best["quarter_kelly_pct"],
        "lambda_home": model["lambda_home"],
        "lambda_away": model["lambda_away"],
        "projected_goals": model["total_lambda"],
        "prob_over_10": model["p_over_10"],
        "prob_over_20": model["p_over_20"],
        "sample_home": model["n_home"],
        "sample_away": model["n_away"],
        "divergence_10_20_pp": model["divergence_10_20_pp"],
        "confidence_index": model["confidence_index"],
        "paired_bookmakers": odds["bookmakers_paired"],
    }


def scan_tomorrow(odds_api_key: str) -> tuple[pd.DataFrame, int]:
    start, end, target_date = tomorrow_window_brt()
    rows = []
    total_events = 0

    for league in LEAGUES:
        print(f"[Liga] {league['name']}")
        events = fetch_odds(odds_api_key, league["odds_key"], start, end)
        total_events += len(events)
        if not events:
            continue

        if not league["csv_urls"]:
            print("  Sem histórico configurado; eventos ignorados.")
            continue

        try:
            history = load_league_csvs(league["csv_urls"], league["format"])
        except Exception as exc:
            print(f"  Histórico indisponível: {exc}")
            continue

        for event in events:
            kickoff = datetime.fromisoformat(
                event["commence_time"].replace("Z", "+00:00")
            ).astimezone(BRT)
            if kickoff.strftime("%d/%m/%Y") != target_date:
                continue
            try:
                row = analyze_event(event, league["name"], history)
                if row:
                    rows.append(row)
            except Exception as exc:
                print(f"  Erro em {event.get('home_team')} x {event.get('away_team')}: {exc}")

    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values(
            ["ev_pct", "confidence_index"], ascending=[False, False]
        ).reset_index(drop=True)
    return df, total_events


# =============================================================================
# BACKTESTING ROLLING-ORIGIN (SEM USAR O FUTURO)
# =============================================================================

def backtest_league(history: pd.DataFrame, league_name: str) -> dict:
    data = history.sort_values("date").tail(MAX_BACKTEST_MATCHES).reset_index(drop=True)
    predictions = []

    for _, match in data.iterrows():
        prior = history[history["date"] < match["date"]].copy()
        if len(prior) < 40:
            continue

        kickoff = match["date"].to_pydatetime()
        estimate = estimate_match_probability(
            prior, match["home"], match["away"], kickoff
        )
        if estimate is None:
            continue

        actual_over = int(match["total_goals"] >= 3)
        p = min(0.999, max(0.001, estimate["p_over"]))
        predictions.append({
            "p_over": p,
            "actual_over": actual_over,
            "brier": (p - actual_over) ** 2,
            "log_loss": -(
                actual_over * math.log(p)
                + (1 - actual_over) * math.log(1 - p)
            ),
            "correct_class": int((p >= 0.5) == bool(actual_over)),
        })

    if not predictions:
        return {"league": league_name, "n": 0}

    pred = pd.DataFrame(predictions)
    return {
        "league": league_name,
        "n": len(pred),
        "brier_score": float(pred["brier"].mean()),
        "log_loss": float(pred["log_loss"].mean()),
        "classification_accuracy": float(pred["correct_class"].mean()),
        "observed_over_rate": float(pred["actual_over"].mean()),
        "mean_predicted_over": float(pred["p_over"].mean()),
    }


def run_backtests() -> pd.DataFrame:
    results = []
    for league in LEAGUES:
        if not league["csv_urls"]:
            continue
        try:
            history = load_league_csvs(league["csv_urls"], league["format"])
            results.append(backtest_league(history, league["name"]))
        except Exception as exc:
            print(f"[Backtest] {league['name']}: {exc}")
    return pd.DataFrame(results)


# =============================================================================
# RELATÓRIO E INTEGRAÇÃO TELEGRAM / GEMINI
# =============================================================================

def send_telegram(token: str, chat_id: str, message: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = []
    current = ""
    for paragraph in message.split("\n\n"):
        candidate = (current + "\n\n" + paragraph).strip()
        if len(candidate) > 3800 and current:
            chunks.append(current)
            current = paragraph
        else:
            current = candidate
    if current:
        chunks.append(current)

    for chunk in chunks:
        response = requests.post(
            url,
            json={
                "chat_id": chat_id,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=25,
        )
        response.raise_for_status()


def gemini_commentary(df: pd.DataFrame, api_key: str) -> str:
    if genai is None:
        return "Gemini não instalado; relatório estatístico mantido."
    client = genai.Client(api_key=api_key)
    view = df.head(10)[[
        "fixture", "market", "odd", "model_probability",
        "market_probability_novig", "ev_pct", "projected_goals",
        "confidence_index", "divergence_10_20_pp"
    ]].to_string(index=False)

    prompt = f"""
Você é um revisor de um relatório estatístico de futebol.
Não invente informações, escalações, notícias ou estatísticas externas.
Não trate EV estimado como lucro garantido.
Aponte divergências e limitações da amostra. Não recomende aumentar apostas.
Escreva em texto simples com tópicos iniciados por "• " em português, sem usar asteriscos (**) ou cerquilhas (#).

{view}
"""
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
    )
    return response.text.strip() if response and response.text else ""


def build_telegram_message(df: pd.DataFrame, total_events: int, target_date: str) -> str:
    header = (
        f"⚽ <b>SCANNER +EV 2.0 — {target_date}</b>\n"
        f"<i>{len(df)} oportunidade(s) filtrada(s) de {total_events} evento(s) retornado(s)</i>"
    )
    blocks = [header]

    if df.empty:
        blocks.append("📭 Nenhuma oportunidade passou pelos filtros de EV e edge.")
        return "\n\n".join(blocks)

    for _, row in df.head(15).iterrows():
        blocks.append(
            f"🏟️ <b>{html.escape(row['fixture'])}</b>\n"
            f"🏆 {html.escape(row['league'])} • ⏰ <code>{row['kickoff_brt']}</code>\n"
            f"🎯 {html.escape(row['market'])} @ <b>{row['odd']:.2f}</b> ({html.escape(row['bookie'])})\n"
            f"📊 Prob. modelo: <b>{row['model_probability']:.1%}</b> | "
            f"Mercado s/margem: {row['market_probability_novig']:.1%}\n"
            f"💹 EV: <b>{row['ev_pct']:+.1f}%</b> | "
            f"Edge: {row['edge_pp']:+.1f} p.p. | Odd justa: {row['fair_odd']:.2f}\n"
            f"⚽ Gols projetados: {row['projected_goals']:.2f} "
            f"({row['lambda_home']:.2f} x {row['lambda_away']:.2f}) | "
            f"Kelly 1/4: <b>{row['quarter_kelly_pct']:.2f}%</b>\n"
            f"🧪 Amostra: {row['sample_home']} casa / {row['sample_away']} fora | "
            f"Consistência: {row['confidence_index']:.0f}/100 | "
            f"Div. 10/20: {row['divergence_10_20_pp']:.1f} p.p."
        )
    return "\n\n".join(blocks)


def main() -> None:
    odds_key = os.getenv("ODDS_API_KEY")
    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN")
    telegram_chat = os.getenv("TELEGRAM_CHAT_ID")
    gemini_key = os.getenv("GEMINI_API_KEY")

    if not odds_key:
        raise EnvironmentError("Defina ODDS_API_KEY nas variáveis de ambiente/secrets.")

    if os.getenv("RUN_BACKTEST", "false").lower() == "true":
        bt = run_backtests()
        if not bt.empty:
            bt.to_csv("backtest_scanner_v2.csv", index=False)
            print("\n=== BACKTEST ===")
            print(bt.to_string(index=False))

    _, _, target_date = tomorrow_window_brt()
    df, total_events = scan_tomorrow(odds_key)

    if not df.empty:
        df.to_csv("scanner_v2_oportunidades.csv", index=False)

    message = build_telegram_message(df, total_events, target_date)

    if gemini_key and not df.empty:
        try:
            commentary = gemini_commentary(df, gemini_key)
            if commentary:
                message += "\n\n🧠 <b>Revisão IA (não substitui o modelo):</b>\n"
                message += html.escape(commentary)
        except Exception as exc:
            print(f"[Gemini] Falha na revisão: {exc}")

    if telegram_token and telegram_chat:
        send_telegram(telegram_token, telegram_chat, message)
    else:
        print(message)

    print(f"\n[Concluído] {len(df)} oportunidade(s) selecionada(s).")


if __name__ == "__main__":
    main()
