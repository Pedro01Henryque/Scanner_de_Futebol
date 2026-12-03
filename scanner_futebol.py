"""
SCANNER +EV FUTEBOL 2.2
Modelo híbrido: Poisson (com correção Dixon-Coles) + frequências históricas
(janelas de 10 e 20 jogos), AGORA combinado com a probabilidade do mercado.
"""

from __future__ import annotations

import difflib
import html
import math
import os
import re
import statistics
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import numpy as np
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

# --- Filtros de seleção (EV = P_final * odd - 1) ---
MIN_EV = 0.05                 # EV mínimo de +5% (antes 2%, abaixo do ruído do modelo)
MIN_EDGE = 0.015              # vantagem mínima de P_final sobre o mercado sem margem (1,5 p.p.)
MIN_CONFIDENCE = 50           # índice de consistência mínimo (0-100)
MIN_BOOKMAKERS_PAIRED = 3     # mínimo de casas com Over e Under pareados
MAX_ODD_PREMIUM = 0.08        # melhor odd no máx. 8% acima da mediana das casas
MAX_MODEL_MARKET_GAP = 0.15   # se modelo e mercado divergem > 15 p.p., provável erro do modelo

# --- Blend com o mercado ---
W_MODEL = 0.40                # peso do modelo; (1 - W_MODEL) vai para o mercado sem margem

# --- Modelo ---
MIN_SAMPLE_10 = 6
MIN_SAMPLE_20 = 10
PRIOR_MATCHES = 5.0           # regularização das médias de gols
PRIOR_MATCHES_OVER = 8.0      # regularização da taxa de Over (variância diferente)
WEIGHT_RECENT_10 = 0.60
WEIGHT_WINDOW_20 = 0.40
WEIGHT_POISSON = 0.65
WEIGHT_EMPIRICAL = 0.35
DC_RHO = -0.08                # correção Dixon-Coles (placares 0-0, 1-0, 0-1, 1-1)

# --- Backtest ---
MAX_BACKTEST_MATCHES = 300
MIN_BACKTEST_HISTORY = 40

LEAGUES = [
    {
        "name": "Brasileirão Série A",
        "odds_key": "soccer_brazil_campeonato",
        "csv_urls": ["https://www.football-data.co.uk/new/BRA.csv"],
        "format": "new",
        "calendar_year": True,   # temporada = ano-calendário
    },
    {
        "name": "MLS (EUA)",
        "odds_key": "soccer_usa_mls",
        "csv_urls": ["https://www.football-data.co.uk/new/USA.csv"],
        "format": "new",
        "calendar_year": True,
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
        "name": "Süper Lig (Turquia)",
        "odds_key": "soccer_turkey_super_league",
        "csv_urls": [
            "https://www.football-data.co.uk/mmz4281/2526/T1.csv",
            "https://www.football-data.co.uk/mmz4281/2627/T1.csv",
        ],
        "format": "old",
    },
    {
        "name": "Primeira Liga (Portugal)",
        "odds_key": "soccer_portugal_primeira_liga",
        "csv_urls": [
            "https://www.football-data.co.uk/mmz4281/2526/P1.csv",
            "https://www.football-data.co.uk/mmz4281/2627/P1.csv",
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

# Colunas opcionais de odds Over/Under 2.5 nos CSVs do football-data (formato "old").
# "Abertura" = odds coletadas antes do jogo; "fechamento" = odds de fechamento.
OPEN_ODDS_PAIRS = [("Avg>2.5", "Avg<2.5"), ("B365>2.5", "B365<2.5")]
CLOSE_ODDS_PAIRS = [("AvgC>2.5", "AvgC<2.5"), ("PC>2.5", "PC<2.5"), ("B365C>2.5", "B365C<2.5")]

ALIASES = {
    # Brasil
    "atletico mineiro": "atletico-mg",
    "athletico paranaense": "athletico-pr",
    "red bull bragantino": "bragantino",
    "vasco da gama": "vasco",
    # MLS (EUA)
    "inter miami cf": "inter miami",
    "la galaxy": "los angeles galaxy",
    "new york city fc": "new york city",
    "atlanta united fc": "atlanta utd",
    "orlando city sc": "orlando city",
    "fc cincinnati": "cincinnati",
    "seattle sounders fc": "seattle sounders",
    "minnesota united fc": "minnesota united",
    "houston dynamo fc": "houston dynamo",
    "vancouver whitecaps fc": "vancouver whitecaps",
    "charlotte fc": "charlotte",
    "cf montreal": "montreal",
    "chicago fire fc": "chicago fire",
    "st louis city sc": "st. louis city",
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
    "borussia dortmund": "dortmund",
    "bayer leverkusen": "leverkusen",
    "borussia monchengladbach": "m'gladbach",
    "eintracht frankfurt": "ein frankfurt",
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
    # Turquia (nomes do football-data.co.uk). Clubes recém-promovidos podem precisar de ajuste:
    # confira o log "Times sem correspondência".
    "istanbul basaksehir": "buyuksehyr",
    "basaksehir": "buyuksehyr",
    "caykur rizespor": "rizespor",
    "gaziantep fk": "gaziantep",
    "bodrum fk": "bodrum",
    "fenerbahce sk": "fenerbahce",
    "besiktas jk": "besiktas",
    "eyupspor": "eyupspor",
    "genclerbirligi sk": "genclerbirligi",
    "adana demirspor": "adana demirspor",
    "corum belediyespor": "corum",
    "amed sk": "amed",
    # Portugal
    "sporting cp": "sp lisbon",
    "sporting lisbon": "sp lisbon",
    "sporting clube de portugal": "sp lisbon",
    "sl benfica": "benfica",
    "fc porto": "porto",
    "sc braga": "sp braga",
    "sporting braga": "sp braga",
    "vitoria sc": "guimaraes",
    "vitoria guimaraes": "guimaraes",
    "vitoria de guimaraes": "guimaraes",
    "fc famalicao": "famalicao",
    "casa pia ac": "casa pia",
    "rio ave fc": "rio ave",
    "moreirense fc": "moreirense",
    "gd estoril praia": "estoril",
    "estoril praia": "estoril",
    "gil vicente fc": "gil vicente",
    "fc arouca": "arouca",
    "cd santa clara": "santa clara",
    "cd nacional": "nacional",
    "estrela da amadora": "estrela",
    "estrela amadora": "estrela",
    "cf estrela da amadora": "estrela",
    "avs futebol sad": "avs",
    "fc alverca": "alverca",
    "cd tondela": "tondela",
    "boavista fc": "boavista",
    "fc farense": "farense",
    "sc farense": "farense",
    # Correções vindas do log "Times sem correspondência"
    "cs maritimo": "maritimo",
    "espanyol": "espanol",
    "rcd espanyol": "espanol",
    "sc paderborn": "paderborn",
    "sc paderborn 07": "paderborn",
    # Outros nomes da Odds API que costumam divergir do football-data
    "1 fc koln": "fc koln",
    "hamburger sv": "hamburg",
    "1 fc union berlin": "union berlin",
    "1 fc heidenheim": "heidenheim",
    "fc st pauli": "st pauli",
    "fc augsburg": "augsburg",
    "tsg hoffenheim": "hoffenheim",
    "vfl wolfsburg": "wolfsburg",
    "sv werder bremen": "werder bremen",
    "real oviedo": "oviedo",
    "elche cf": "elche",
    "levante ud": "levante",
    "rcd mallorca": "mallorca",
    "ca osasuna": "osasuna",
    "girona fc": "girona",
    "fc barcelona": "barcelona",
    "afc bournemouth": "bournemouth",
    "leeds united": "leeds",
    "angers sco": "angers",
    "aj auxerre": "auxerre",
    "le havre ac": "le havre",
    "fc lorient": "lorient",
    "fc metz": "metz",
    "fc nantes": "nantes",
    "toulouse fc": "toulouse",
}


# =============================================================================
# DATAS, NOMES E COLETA
# =============================================================================

class OddsAuthError(RuntimeError):
    """Chave inválida ou sem permissão na The Odds API (aborta o scan)."""


TRANSLIT = str.maketrans({"ı": "i", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "ß": "ss", "æ": "ae", "œ": "oe"})


def normalize_team(name: Any) -> str:
    value = str(name).lower().translate(TRANSLIT)
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r"[^a-z0-9\s'-]", "", value).strip()
    value = re.sub(r"\s+", " ", value)
    return ALIASES.get(value, value)


def tomorrow_window_brt() -> tuple[datetime, datetime, str]:
    now = datetime.now(BRT)
    start = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    end = start.replace(hour=23, minute=59, second=59)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc), start.strftime("%d/%m/%Y")


def parse_match_date(series: pd.Series) -> pd.Series:
    """Converte datas com formato explícito (sem dayfirst, que inverte datas ISO ambíguas)."""
    text = series.astype(str).str.strip()
    parsed = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns, UTC]")
    patterns = [
        (r"^\d{1,2}/\d{1,2}/\d{4}$", "%d/%m/%Y", False),
        (r"^\d{1,2}/\d{1,2}/\d{2}$", "%d/%m/%y", False),
        (r"^\d{4}-\d{2}-\d{2}", "%Y-%m-%d", True),
    ]
    for pattern, fmt, iso in patterns:
        mask = text.str.match(pattern)
        if not mask.any():
            continue
        values = text[mask].str[:10] if iso else text[mask]
        parsed.loc[mask] = pd.to_datetime(values, format=fmt, errors="coerce", utc=True)
    return parsed


def pick_odds_pair(raw: pd.DataFrame, pairs: list[tuple[str, str]]) -> tuple[pd.Series, pd.Series]:
    """Primeiro par de colunas Over/Under disponível, linha a linha."""
    over = pd.Series(np.nan, index=raw.index, dtype=float)
    under = pd.Series(np.nan, index=raw.index, dtype=float)
    for col_over, col_under in pairs:
        if col_over not in raw.columns or col_under not in raw.columns:
            continue
        o = pd.to_numeric(raw[col_over], errors="coerce")
        u = pd.to_numeric(raw[col_under], errors="coerce")
        fill = over.isna() & o.notna() & u.notna() & (o > 1) & (u > 1)
        over = over.where(~fill, o)
        under = under.where(~fill, u)
    return over, under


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
        df_part["date"] = parse_match_date(df_part["date"])  # por arquivo: formatos podem diferir
        df_part["open_over"], df_part["open_under"] = pick_odds_pair(raw, OPEN_ODDS_PAIRS)
        df_part["close_over"], df_part["close_under"] = pick_odds_pair(raw, CLOSE_ODDS_PAIRS)
        frames.append(df_part)

    if not frames:
        raise RuntimeError(f"Nenhum CSV disponível para {urls}")

    df = pd.concat(frames, ignore_index=True)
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
    response = None
    for attempt in range(2):
        response = requests.get(url, params=params, timeout=30)
        if response.status_code == 404:
            return []
        if response.status_code in (401, 403):
            raise OddsAuthError(
                f"The Odds API recusou a chave (HTTP {response.status_code}). "
                "Verifique ODDS_API_KEY e a cota do plano."
            )
        if response.status_code == 429 and attempt == 0:
            print("  [Aviso] Rate limit da Odds API (429); nova tentativa em 3s.")
            time.sleep(3)
            continue
        break

    response.raise_for_status()
    remaining = response.headers.get("x-requests-remaining")
    if remaining is not None:
        print(f"  [Odds API] Requisições restantes: {remaining}")
    return response.json()


# =============================================================================
# ODDS: MELHOR PREÇO, MEDIANA E PROBABILIDADE DE MERCADO SEM MARGEM
# =============================================================================

def extract_totals_odds(event: dict) -> dict:
    best_over = None
    best_over_bookie = None
    best_under = None
    best_under_bookie = None
    over_prices: list[float] = []
    under_prices: list[float] = []
    paired_over_probs: list[float] = []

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

        if book_over:
            over_prices.append(book_over)
        if book_under:
            under_prices.append(book_under)
        if book_over and book_under:
            inv_over = 1 / book_over
            inv_under = 1 / book_under
            paired_over_probs.append(inv_over / (inv_over + inv_under))

    # Mediana (robusta a casas com odds fora da curva); under = 1 - over mantém soma = 1.
    market_over = statistics.median(paired_over_probs) if paired_over_probs else None
    market_under = (1 - market_over) if market_over is not None else None

    return {
        "odd_over": best_over,
        "bookie_over": best_over_bookie,
        "odd_under": best_under,
        "bookie_under": best_under_bookie,
        "median_odd_over": statistics.median(over_prices) if over_prices else None,
        "median_odd_under": statistics.median(under_prices) if under_prices else None,
        "market_over_novig": market_over,
        "market_under_novig": market_under,
        "bookmakers_paired": len(paired_over_probs),
    }


# =============================================================================
# MODELO HÍBRIDO: FREQUÊNCIA EMPÍRICA + POISSON (DIXON-COLES), JANELAS 10 E 20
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


def dc_tau(i: int, j: int, lam_home: float, lam_away: float, rho: float) -> float:
    """Fator de correção Dixon-Coles para placares baixos (preserva a soma = 1)."""
    if i == 0 and j == 0:
        tau = 1 - lam_home * lam_away * rho
    elif i == 0 and j == 1:
        tau = 1 + lam_home * rho
    elif i == 1 and j == 0:
        tau = 1 + lam_away * rho
    elif i == 1 and j == 1:
        tau = 1 - rho
    else:
        tau = 1.0
    return max(0.0, tau)


def poisson_total_under25(lambda_home: float, lambda_away: float, rho: float = DC_RHO) -> float:
    # P(total gols <= 2) = soma de P(H=i) * P(A=j) * tau(i, j) para i + j <= 2
    probability = 0.0
    for home_goals in range(3):
        for away_goals in range(3 - home_goals):
            probability += (
                poisson_pmf(home_goals, lambda_home)
                * poisson_pmf(away_goals, lambda_away)
                * dc_tau(home_goals, away_goals, lambda_home, lambda_away, rho)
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


def shrink_mean(sample_mean: float, n: int, prior_mean: float, prior_n: float = PRIOR_MATCHES) -> float:
    return (sample_mean * n + prior_mean * prior_n) / (n + prior_n)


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
        float(home_matches["over25"].mean()), n_home, baselines["over_rate"], PRIOR_MATCHES_OVER
    )
    away_over = shrink_mean(
        float(away_matches["over25"].mean()), n_away, baselines["over_rate"], PRIOR_MATCHES_OVER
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

    # Forças relativas à média da liga (ataque x defesa adversária)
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
    result = get_team_window_stats(history, home_team, away_team, window, baselines)
    if result is None:
        return None

    stats, lambda_home, lambda_away = result
    p_under_poisson = poisson_total_under25(lambda_home, lambda_away)
    p_over_poisson = 1 - p_under_poisson

    p_over_empirical = (stats.home_over_rate + stats.away_over_rate) / 2
    p_over = WEIGHT_POISSON * p_over_poisson + WEIGHT_EMPIRICAL * p_over_empirical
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
    prefiltered: bool = False,
) -> Optional[dict]:
    """Probabilidade do modelo puro (sem mercado). `prefiltered=True` pula o filtro de data."""
    if prefiltered:
        history = all_history
    else:
        history = all_history[all_history["date"] < pd.Timestamp(kickoff)]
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
    lambda_home = weight10 * result10["lambda_home"] + weight20 * result20["lambda_home"]
    lambda_away = weight10 * result10["lambda_away"] + weight20 * result20["lambda_away"]

    # Tamanho efetivo da amostra = maior janela disponível (a de 20 jogos).
    # (Na 2.0 usava-se o mínimo entre janelas, o que travava o índice em ~67.)
    n_home = max(result10["n_home"], result20["n_home"])
    n_away = max(result10["n_away"], result20["n_away"])
    divergence = abs(result10["p_over"] - result20["p_over"])

    sample_score = min(1.0, min(n_home, n_away) / 20)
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
# SELEÇÃO DE OPORTUNIDADES (compartilhada entre scanner e backtest)
# =============================================================================

SIDES = (
    ("Over 2.5", "p_over", "odd_over", "bookie_over", "market_over_novig", "median_odd_over"),
    ("Under 2.5", "p_under", "odd_under", "bookie_under", "market_under_novig", "median_odd_under"),
)


def select_opportunity(
    model: dict,
    odds: dict,
    check_books: bool = True,
) -> tuple[Optional[dict], str]:
    """
    Aplica blend modelo x mercado e todos os filtros.
    Retorna (melhor candidato ou None, motivo do descarte).
    `check_books=False` desliga as checagens que dependem de várias casas (backtest).
    """
    if model["confidence_index"] < MIN_CONFIDENCE:
        return None, "baixa_confianca"

    paired = odds.get("bookmakers_paired")
    if check_books and (paired or 0) < MIN_BOOKMAKERS_PAIRED:
        return None, "poucas_casas"

    valid: list[dict] = []
    rejected: list[tuple[float, str]] = []  # (edge bruto do modelo, motivo)

    for market, prob_key, odd_key, bookie_key, market_prob_key, median_key in SIDES:
        odd = odds.get(odd_key)
        market_prob = odds.get(market_prob_key)
        if odd is None or market_prob is None or odd <= 1:
            rejected.append((-math.inf, "sem_odds"))
            continue

        p_model = model[prob_key]
        raw_edge = p_model - market_prob

        if abs(raw_edge) > MAX_MODEL_MARKET_GAP:
            rejected.append((raw_edge, "modelo_vs_mercado"))
            continue

        median_odd = odds.get(median_key)
        premium = (odd / median_odd - 1) if median_odd else None
        if check_books and premium is not None and premium > MAX_ODD_PREMIUM:
            rejected.append((raw_edge, "odd_outlier"))
            continue

        p_final = W_MODEL * p_model + (1 - W_MODEL) * market_prob
        ev = p_final * odd - 1
        edge = p_final - market_prob

        if edge < MIN_EDGE:
            rejected.append((raw_edge, "edge_baixo"))
            continue
        if ev < MIN_EV:
            rejected.append((raw_edge, "ev_baixo"))
            continue

        kelly_full = ev / (odd - 1)
        quarter_kelly_pct = min(2.0, max(0.0, kelly_full * 0.25 * 100))

        valid.append({
            "market": market,
            "model_probability": p_model,
            "final_probability": p_final,
            "market_probability": market_prob,
            "odd": odd,
            "bookie": odds.get(bookie_key) or "Mercado",
            "fair_odd": 1 / p_final,
            "ev": ev,
            "edge_pp": edge,
            "odd_premium_pct": (premium * 100) if premium is not None else None,
            "quarter_kelly_pct": quarter_kelly_pct,
        })

    if not valid:
        reason = max(rejected)[1] if rejected else "sem_odds"
        return None, reason
    return max(valid, key=lambda x: x["ev"]), "ok"


# =============================================================================
# ANÁLISE DE EVENTOS E SCANNER
# =============================================================================

HISTORY_WINDOWS = (10, 20)


def season_start(kickoff: datetime, calendar_year: bool) -> pd.Timestamp:
    """Início da temporada atual: 1º de janeiro (BR/MLS) ou 1º de julho (ligas europeias)."""
    k = kickoff.astimezone(timezone.utc)
    if calendar_year:
        return pd.Timestamp(year=k.year, month=1, day=1, tz="UTC")
    year = k.year if k.month >= 7 else k.year - 1
    return pd.Timestamp(year=year, month=7, day=1, tz="UTC")


def team_season_history(
    history: pd.DataFrame,
    team: str,
    kickoff: datetime,
    calendar_year: bool,
    window: int,
) -> Optional[dict]:
    """Últimos `window` jogos do time (casa + fora) dentro da temporada atual, antes do jogo."""
    mask = (
        ((history["home"] == team) | (history["away"] == team))
        & (history["date"] < pd.Timestamp(kickoff))
        & (history["date"] >= season_start(kickoff, calendar_year))
    )
    games = history[mask].tail(window)
    if games.empty:
        return None
    is_home = games["home"] == team
    goals_for = games["home_goals"].where(is_home, games["away_goals"])
    goals_against = games["away_goals"].where(is_home, games["home_goals"])
    form = "".join(
        "V" if gf > ga else "E" if gf == ga else "D"
        for gf, ga in zip(goals_for, goals_against)
    )
    return {
        "n": len(games),
        "over_rate": float(games["over25"].mean()),
        "gf": float(goals_for.mean()),
        "ga": float(goals_against.mean()),
        "form": form,
    }


def season_history_fields(
    history: pd.DataFrame,
    team: str,
    side: str,
    kickoff: datetime,
    calendar_year: bool,
) -> dict:
    fields: dict = {}
    for window in HISTORY_WINDOWS:
        info = team_season_history(history, team, kickoff, calendar_year, window)
        fields[f"{side}_n_{window}"] = info["n"] if info else 0
        fields[f"{side}_over_{window}"] = info["over_rate"] if info else float("nan")
        fields[f"{side}_gf_{window}"] = info["gf"] if info else float("nan")
        fields[f"{side}_ga_{window}"] = info["ga"] if info else float("nan")
        fields[f"{side}_form_{window}"] = info["form"] if info else ""
    return fields


def format_history_block(row: Any) -> str:
    """Linhas do Telegram com o histórico (últimos 10 e 20 jogos da temporada atual)."""
    lines = []
    for side in ("home", "away"):
        name = html.escape(str(row[side]))
        for window in HISTORY_WINDOWS:
            n = row.get(f"{side}_n_{window}", 0)
            if n is None or pd.isna(n) or int(n) == 0:
                continue
            n = int(n)
            sample = f" ({n}j)" if n < window else ""
            lines.append(
                f"📈 {name} · últ.{window}{sample}: "
                f"Over {row[f'{side}_over_{window}']:.0%} | "
                f"{row[f'{side}_gf_{window}']:.1f}x{row[f'{side}_ga_{window}']:.1f} gols | "
                f"<code>{row[f'{side}_form_{window}']}</code>"
            )
    return ("\n" + "\n".join(lines)) if lines else ""


def analyze_event(
    event: dict,
    league_name: str,
    history: pd.DataFrame,
    calendar_year: bool = False,
) -> tuple[Optional[dict], str]:
    home_raw = event.get("home_team", "")
    away_raw = event.get("away_team", "")
    home = normalize_team(home_raw)
    away = normalize_team(away_raw)

    kickoff = datetime.fromisoformat(event["commence_time"].replace("Z", "+00:00"))
    kickoff_brt = kickoff.astimezone(BRT)

    model = estimate_match_probability(history, home, away, kickoff)
    if model is None:
        known = set(history["home"]) | set(history["away"])
        if home not in known or away not in known:
            return None, "time_sem_historico"      # nome não casou com o CSV (ajustar ALIASES)
        return None, "amostra_insuficiente"        # time existe, mas com poucos jogos em casa/fora

    odds = extract_totals_odds(event)
    best, reason = select_opportunity(model, odds, check_books=True)
    if best is None:
        return None, reason

    row = {
        "league": league_name,
        "kickoff_brt": kickoff_brt.strftime("%d/%m %H:%M"),
        "home": home_raw,
        "away": away_raw,
        "fixture": f"{home_raw} x {away_raw}",
        "market": best["market"],
        "odd": best["odd"],
        "bookie": best["bookie"],
        "model_probability": best["model_probability"],
        "final_probability": best["final_probability"],
        "market_probability_novig": best["market_probability"],
        "fair_odd": best["fair_odd"],
        "edge_pp": best["edge_pp"] * 100,
        "ev_pct": best["ev"] * 100,
        "odd_premium_pct": best["odd_premium_pct"],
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
    row.update(season_history_fields(history, home, "home", kickoff, calendar_year))
    row.update(season_history_fields(history, away, "away", kickoff, calendar_year))
    return row, "ok"


def scan_tomorrow(odds_api_key: str) -> tuple[pd.DataFrame, int, dict]:
    start, end, target_date = tomorrow_window_brt()
    rows = []
    total_events = 0
    rejections: Counter = Counter()
    unmatched: set[str] = set()

    for league in LEAGUES:
        print(f"[Liga] {league['name']}")
        try:
            events = fetch_odds(odds_api_key, league["odds_key"], start, end)
        except OddsAuthError:
            raise
        except Exception as exc:
            print(f"  [Aviso] Falha ao buscar odds ({exc}); liga ignorada.")
            continue

        total_events += len(events)
        if not events:
            continue

        if not league["csv_urls"]:
            print("  Sem histórico configurado; eventos ignorados.")
            rejections["sem_historico"] += len(events)
            continue

        try:
            history = load_league_csvs(league["csv_urls"], league["format"])
        except Exception as exc:
            print(f"  Histórico indisponível: {exc}")
            rejections["sem_historico"] += len(events)
            continue

        known_teams = set(history["home"]) | set(history["away"])

        for event in events:
            kickoff = datetime.fromisoformat(
                event["commence_time"].replace("Z", "+00:00")
            ).astimezone(BRT)
            if kickoff.strftime("%d/%m/%Y") != target_date:
                continue

            for raw_name in (event.get("home_team", ""), event.get("away_team", "")):
                norm = normalize_team(raw_name)
                if norm not in known_teams:
                    close = difflib.get_close_matches(norm, sorted(known_teams), n=1, cutoff=0.6)
                    hint = f' → ALIASES["{norm}"] = "{close[0]}"?' if close else f' (nome normalizado: "{norm}")'
                    unmatched.add(f"{raw_name} ({league['name']}){hint}")

            try:
                row, reason = analyze_event(
                    event, league["name"], history, league.get("calendar_year", False)
                )
            except Exception as exc:
                print(f"  Erro em {event.get('home_team')} x {event.get('away_team')}: {exc}")
                rejections["erro"] += 1
                continue

            if row:
                rows.append(row)
            else:
                rejections[reason] += 1

    if unmatched:
        print("\n[Times sem correspondência no histórico — ajuste ALIASES (a chave é o nome normalizado)]")
        for item in sorted(unmatched):
            print(f"  - {item}")

    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values(
            ["ev_pct", "confidence_index"], ascending=[False, False]
        ).reset_index(drop=True)

    diagnostics = {"rejections": dict(rejections), "unmatched": sorted(unmatched)}
    return df, total_events, diagnostics


# =============================================================================
# BACKTESTING ROLLING-ORIGIN (SEM USAR O FUTURO)
# =============================================================================

def novig_over(over_odd: Any, under_odd: Any) -> Optional[float]:
    try:
        over_odd = float(over_odd)
        under_odd = float(under_odd)
    except (TypeError, ValueError):
        return None
    if math.isnan(over_odd) or math.isnan(under_odd) or over_odd <= 1 or under_odd <= 1:
        return None
    inv_over, inv_under = 1 / over_odd, 1 / under_odd
    return inv_over / (inv_over + inv_under)


def clip_prob(p: float) -> float:
    return min(0.999, max(0.001, float(p)))


def backtest_league(history: pd.DataFrame, league_name: str) -> tuple[dict, list[dict]]:
    """
    Compara, para cada jogo (usando só dados anteriores):
      - modelo puro, baseline (taxa de Over da liga) e, quando há odds no CSV, mercado e blend;
      - apostas simuladas com as MESMAS regras do scanner (menos as checagens entre casas),
        ao preço de abertura (média das casas), medindo ROI e CLV contra o fechamento.
    """
    data = history.sort_values("date").reset_index(drop=True)
    date_ns = data["date"].astype("int64").to_numpy()  # só para searchsorted (evita O(n²))
    start_idx = max(MIN_BACKTEST_HISTORY, len(data) - MAX_BACKTEST_MATCHES)

    predictions: list[dict] = []
    bets: list[dict] = []

    for i in range(start_idx, len(data)):
        match = data.iloc[i]
        cut = int(np.searchsorted(date_ns, date_ns[i], side="left"))  # jogos estritamente anteriores
        prior = data.iloc[:cut]
        if len(prior) < MIN_BACKTEST_HISTORY:
            continue

        estimate = estimate_match_probability(
            prior, match["home"], match["away"], match["date"], prefiltered=True
        )
        if estimate is None:
            continue

        actual_over = int(match["total_goals"] >= 3)
        p_model = clip_prob(estimate["p_over"])
        p_base = clip_prob(prior["over25"].tail(300).mean())
        market_open = novig_over(match["open_over"], match["open_under"])
        market_close = novig_over(match["close_over"], match["close_under"])

        record = {
            "actual": actual_over,
            "p_model": p_model,
            "p_baseline": p_base,
            "p_market": market_open if market_open is not None else float("nan"),
            "p_blend": float("nan"),
        }

        if market_open is not None:
            record["p_blend"] = clip_prob(W_MODEL * p_model + (1 - W_MODEL) * market_open)
            odds = {
                "odd_over": float(match["open_over"]),
                "odd_under": float(match["open_under"]),
                "market_over_novig": market_open,
                "market_under_novig": 1 - market_open,
                "median_odd_over": None,
                "median_odd_under": None,
                "bookmakers_paired": None,
            }
            bet, _ = select_opportunity(estimate, odds, check_books=False)
            if bet is not None:
                is_over = bet["market"] == "Over 2.5"
                won = (actual_over == 1) if is_over else (actual_over == 0)
                profit = bet["odd"] - 1 if won else -1.0
                clv = float("nan")
                if market_close is not None:
                    close_prob = market_close if is_over else 1 - market_close
                    clv = bet["odd"] * close_prob - 1
                bets.append({
                    "league": league_name,
                    "date": match["date"],
                    "fixture": f"{match['home']} x {match['away']}",
                    "market": bet["market"],
                    "odd": bet["odd"],
                    "final_probability": bet["final_probability"],
                    "ev_pct": bet["ev"] * 100,
                    "won": int(won),
                    "profit": profit,
                    "clv_pct": clv * 100 if not math.isnan(clv) else float("nan"),
                })

        predictions.append(record)

    if not predictions:
        return {"league": league_name, "n": 0}, bets

    pred = pd.DataFrame(predictions)
    pred["brier_model"] = (pred["p_model"] - pred["actual"]) ** 2
    pred["brier_baseline"] = (pred["p_baseline"] - pred["actual"]) ** 2
    pred["logloss_model"] = -(
        pred["actual"] * np.log(pred["p_model"])
        + (1 - pred["actual"]) * np.log(1 - pred["p_model"])
    )

    brier_model = float(pred["brier_model"].mean())
    brier_base = float(pred["brier_baseline"].mean())

    summary = {
        "league": league_name,
        "n": len(pred),
        "observed_over_rate": float(pred["actual"].mean()),
        "mean_predicted_over": float(pred["p_model"].mean()),
        "brier_model": brier_model,
        "brier_baseline": brier_base,
        "skill_vs_baseline": 1 - brier_model / brier_base if brier_base > 0 else float("nan"),
        "logloss_model": float(pred["logloss_model"].mean()),
    }

    with_market = pred[pred["p_market"].notna()]
    summary["n_with_market"] = len(with_market)
    if len(with_market) >= 20:
        # Todos os modelos avaliados NO MESMO subconjunto de jogos (comparação justa).
        def brier(col: str) -> float:
            return float(((with_market[col] - with_market["actual"]) ** 2).mean())

        summary["mkt_brier_baseline"] = brier("p_baseline")
        summary["mkt_brier_model"] = brier("p_model")
        summary["mkt_brier_market"] = brier("p_market")
        summary["mkt_brier_blend"] = brier("p_blend")

    if bets:
        bets_df = pd.DataFrame(bets)
        summary["n_bets"] = len(bets_df)
        summary["hit_rate"] = float(bets_df["won"].mean())
        summary["roi_pct"] = float(bets_df["profit"].mean() * 100)
        summary["avg_clv_pct"] = float(bets_df["clv_pct"].mean()) if bets_df["clv_pct"].notna().any() else float("nan")
    else:
        summary["n_bets"] = 0

    return summary, bets


def run_backtests() -> tuple[pd.DataFrame, pd.DataFrame]:
    summaries = []
    all_bets: list[dict] = []
    for league in LEAGUES:
        if not league["csv_urls"]:
            continue
        try:
            history = load_league_csvs(league["csv_urls"], league["format"])
            summary, bets = backtest_league(history, league["name"])
            summaries.append(summary)
            all_bets.extend(bets)
        except Exception as exc:
            print(f"[Backtest] {league['name']}: {exc}")
    return pd.DataFrame(summaries), pd.DataFrame(all_bets)


def print_backtest_report(summary: pd.DataFrame, bets: pd.DataFrame) -> None:
    pd.set_option("display.width", 200)
    pd.set_option("display.max_columns", 30)
    print("\n=== BACKTEST (menor Brier = melhor) ===")
    print(summary.round(4).to_string(index=False))
    print(
        "\nComo ler:\n"
        "  • skill_vs_baseline > 0  → o modelo puro bate 'prever a taxa de Over da liga'.\n"
        "  • mkt_brier_blend < mkt_brier_market → o blend agrega informação sobre o mercado.\n"
        "  • mkt_brier_market < mkt_brier_model → o mercado sozinho é melhor que o modelo puro (comum).\n"
        "  • avg_clv_pct > 0 de forma consistente é o melhor sinal de edge real; ROI com poucas\n"
        "    apostas é dominado por sorte (centenas de apostas são necessárias).\n"
        "  • Apostas simuladas ao preço MÉDIO de abertura (sem line shopping), de forma conservadora.\n"
        "  • Brasileirão/MLS (CSV 'new') não trazem odds de Over/Under: só avaliam contra o baseline."
    )
    if not bets.empty:
        total = len(bets)
        print(f"\nApostas simuladas no total: {total} | ROI geral: {bets['profit'].mean() * 100:+.1f}%")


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
        "fixture", "market", "odd", "model_probability", "final_probability",
        "market_probability_novig", "ev_pct", "projected_goals",
        "confidence_index", "divergence_10_20_pp"
    ]].to_string(index=False)

    prompt = f"""
Você é um revisor de um relatório estatístico de futebol.
Não invente informações, escalações, notícias ou estatísticas externas.
Não trate EV estimado como lucro garantido.
Aponte divergências e limitações da amostra. Não recomende aumentar apostas.
A coluna final_probability já combina modelo e mercado; model_probability é o modelo puro.
Escreva em texto simples com tópicos iniciados por "• " em português, sem usar asteriscos (**) ou cerquilhas (#).

{view}
"""
    response = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
    return response.text.strip() if response and response.text else ""


def build_telegram_message(
    df: pd.DataFrame,
    total_events: int,
    target_date: str,
    diagnostics: Optional[dict] = None,
) -> str:
    header = (
        f"⚽ <b>SCANNER +EV 2.2 — {target_date}</b>\n"
        f"<i>{len(df)} oportunidade(s) filtrada(s) de {total_events} evento(s) retornado(s)</i>"
    )
    blocks = [header]

    if df.empty:
        blocks.append("📭 Nenhuma oportunidade passou pelos filtros de EV, edge e consistência.")
    else:
        for _, row in df.head(15).iterrows():
            premium = row.get("odd_premium_pct")
            premium_txt = f" | Odd vs mediana: {premium:+.1f}%" if pd.notna(premium) else ""
            blocks.append(
                f"🏟️ <b>{html.escape(row['fixture'])}</b>\n"
                f"🏆 {html.escape(row['league'])} • ⏰ <code>{row['kickoff_brt']}</code>\n"
                f"🎯 {html.escape(row['market'])} @ <b>{row['odd']:.2f}</b> ({html.escape(row['bookie'])})\n"
                f"📊 Prob. final: <b>{row['final_probability']:.1%}</b> "
                f"(modelo {row['model_probability']:.1%} | mercado s/margem {row['market_probability_novig']:.1%})\n"
                f"💹 EV: <b>{row['ev_pct']:+.1f}%</b> | "
                f"Edge: {row['edge_pp']:+.1f} p.p. | Odd justa: {row['fair_odd']:.2f}{premium_txt}\n"
                f"⚽ Gols projetados: {row['projected_goals']:.2f} "
                f"({row['lambda_home']:.2f} x {row['lambda_away']:.2f}) | "
                f"Kelly 1/4: <b>{row['quarter_kelly_pct']:.2f}%</b>\n"
                f"🧪 Amostra: {row['sample_home']} casa / {row['sample_away']} fora | "
                f"Consistência: {row['confidence_index']:.0f}/100 | "
                f"Div. 10/20: {row['divergence_10_20_pp']:.1f} p.p. | "
                f"Casas: {row['paired_bookmakers']}"
                + format_history_block(row)
            )

    if not df.empty:
        blocks.append(
            "📈 <i>Histórico: temporada atual, jogos em casa e fora. Forma V/E/D com o jogo "
            "mais recente à direita. Over = 3+ gols.</i>"
        )

    if diagnostics:
        rejections = diagnostics.get("rejections") or {}
        if rejections:
            summary = ", ".join(f"{k}: {v}" for k, v in sorted(rejections.items()))
            blocks.append(f"🔎 <i>Descartes — {html.escape(summary)}</i>")
        unmatched = diagnostics.get("unmatched") or []
        if unmatched:
            shown = "; ".join(unmatched[:8])
            extra = f" (+{len(unmatched) - 8})" if len(unmatched) > 8 else ""
            blocks.append(f"⚠️ <i>Times sem histórico (ajustar aliases): {html.escape(shown)}{extra}</i>")

    return "\n\n".join(blocks)


def main() -> None:
    odds_key = os.getenv("ODDS_API_KEY")
    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN")
    telegram_chat = os.getenv("TELEGRAM_CHAT_ID")
    gemini_key = os.getenv("GEMINI_API_KEY")

    if not odds_key:
        raise EnvironmentError("Defina ODDS_API_KEY nas variáveis de ambiente/secrets.")

    if os.getenv("RUN_BACKTEST", "false").lower() == "true":
        summary, bets = run_backtests()
        if not summary.empty:
            summary.to_csv("backtest_scanner_v2_2.csv", index=False)
            if not bets.empty:
                bets.to_csv("backtest_scanner_v2_2_apostas.csv", index=False)
            print_backtest_report(summary, bets)

    _, _, target_date = tomorrow_window_brt()
    df, total_events, diagnostics = scan_tomorrow(odds_key)

    if not df.empty:
        df.to_csv("scanner_v2_2_oportunidades.csv", index=False)

    message = build_telegram_message(df, total_events, target_date, diagnostics)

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
