"""Matching Kalshi event markets to the same question on Polymarket (and sportsbooks).

High precision over recall: a pair is accepted only when league, calendar date and *both*
participants line up, each Kalshi outcome maps to exactly one Polymarket outcome, and at
least one side is confirmed by name (codes alone can collide). Anything ambiguous is
rejected with a reason, never guessed.

Covered: two-way games and matches whose rules agree on both venues (checked 2026-09-25):

* team sports (NFL, college football, MLB, NBA, NHL, WNBA, men's college basketball): the
  team that wins the game originally scheduled on that date; postponed games stay open on
  both; ties resolve 50/50 on both (NFL). Difference: Kalshi MLB settles at a "fair price"
  if a game is cancelled or moved more than two days, Polymarket waits for the make-up game.
* tennis (ATP, WTA): the player who advances; retirement goes to the advancing player on
  both. Difference: a walkover is 50/50 on Polymarket and a "fair price" on Kalshi.

Not covered: soccer (three-way with draws), props, spreads/totals (lines rarely coincide),
futures (outcome lists and "field" markets differ; see the study for the sample problem).

Pure functions here are unit-tested; network helpers take an injectable ``get``.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo('America/New_York')
GAMMA = 'https://gamma-api.polymarket.com'
CLOB = 'https://clob.polymarket.com'
ODDS_API = 'https://api.the-odds-api.com/v4'

# Kalshi game series -> Polymarket sport code (slug prefix and /teams league) and The Odds API sport key.
LEAGUES = {
    'KXNFLGAME': {'poly': 'nfl', 'odds': 'americanfootball_nfl', 'kind': 'team'},
    'KXNCAAFGAME': {'poly': 'cfb', 'odds': 'americanfootball_ncaaf', 'kind': 'team'},
    'KXMLBGAME': {'poly': 'mlb', 'odds': 'baseball_mlb', 'kind': 'team'},
    'KXNBAGAME': {'poly': 'nba', 'odds': 'basketball_nba', 'kind': 'team'},
    'KXNHLGAME': {'poly': 'nhl', 'odds': 'icehockey_nhl', 'kind': 'team'},
    'KXWNBAGAME': {'poly': 'wnba', 'odds': 'basketball_wnba', 'kind': 'team'},
    'KXNCAAMBGAME': {'poly': 'cbb', 'odds': 'basketball_ncaab', 'kind': 'team'},
    'KXATPMATCH': {'poly': 'atp', 'odds': None, 'kind': 'player'},
    'KXWTAMATCH': {'poly': 'wta', 'odds': None, 'kind': 'player'},
}
MONTHS = {m: i for i, m in enumerate('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split(), 1)}
GAME_SLUG = re.compile(r'^([a-z0-9]+)-([a-z0-9]+)-([a-z0-9]+)-(\d{4}-\d{2}-\d{2})(?:-(game\d))?$')


# ---------------------------------------------------------------- normalisation

def norm(s: str | None) -> str:
    """Lowercase ASCII words: accents stripped, punctuation to spaces ("St. Louis" -> "st louis")."""
    s = unicodedata.normalize('NFKD', s or '').encode('ascii', 'ignore').decode()
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', s.lower()).split())


def name_match(short: str, full: str, ordered: bool = True) -> bool:
    """Every word of ``short`` is a prefix of a later word of ``full``, in order.

    "Los Angeles D" matches "Los Angeles Dodgers" but not "Los Angeles Angels";
    "New York G" matches "New York Giants"; "Daniil Medvedev" matches itself. Player names
    (``ordered=False``) may come in either order ("Yunchaokete Bu" = "Bu Yunchaokete"),
    but every word must still match a different word."""
    a, b = norm(short).split(), norm(full).split()
    if not a or not b:
        return False
    if not ordered:
        free = list(b)
        for w in sorted(a, key=len, reverse=True):
            hit = next((x for x in free if x.startswith(w)), None)
            if hit is None:
                return False
            free.remove(hit)
        return True
    j = 0
    for w in a:
        while j < len(b) and not b[j].startswith(w):
            j += 1
        if j == len(b):
            return False
        j += 1
    return True


def kalshi_event_date(event_ticker: str) -> date | None:
    """Calendar date (US Eastern) in a Kalshi game ticker: KXNFLGAME-26SEP27CARCLE -> 2026-09-27."""
    m = re.search(r'-(\d{2})([A-Z]{3})(\d{2})', event_ticker)
    if not m or m.group(2) not in MONTHS:
        return None
    try:
        return date(2000 + int(m.group(1)), MONTHS[m.group(2)], int(m.group(3)))
    except ValueError:
        return None


def kalshi_start_hhmm(event_ticker: str) -> str | None:
    """Scheduled start (ET, HHMM) when the ticker carries one (MLB: 26SEP251840PITDET)."""
    m = re.search(r'-\d{2}[A-Z]{3}\d{2}(\d{4})[A-Z]', event_ticker)
    return m.group(1) if m else None


def parse_game_slug(slug: str) -> dict | None:
    """nfl-sea-was-2026-09-27 -> {'league': 'nfl', 'codes': ['sea', 'was'], 'date': date, 'game': None}."""
    m = GAME_SLUG.match(slug or '')
    if not m:
        return None
    try:
        d = date.fromisoformat(m.group(4))
    except ValueError:
        return None
    return {'league': m.group(1), 'codes': [m.group(2), m.group(3)], 'date': d, 'game': m.group(5)}


# Polymarket's /teams table lists only nicknames for these leagues ("Bruins"), while Kalshi
# names teams by city ("Boston"); the full names bridge the two. (full name, nickname)
STATIC_TEAMS = {
    'nhl': [('Anaheim Ducks', 'Ducks'), ('Boston Bruins', 'Bruins'), ('Buffalo Sabres', 'Sabres'), ('Calgary Flames', 'Flames'),
            ('Carolina Hurricanes', 'Hurricanes'), ('Chicago Blackhawks', 'Blackhawks'), ('Colorado Avalanche', 'Avalanche'),
            ('Columbus Blue Jackets', 'Blue Jackets'), ('Dallas Stars', 'Stars'), ('Detroit Red Wings', 'Red Wings'),
            ('Edmonton Oilers', 'Oilers'), ('Florida Panthers', 'Panthers'), ('Los Angeles Kings', 'Kings'), ('Minnesota Wild', 'Wild'),
            ('Montreal Canadiens', 'Canadiens'), ('Nashville Predators', 'Predators'), ('New Jersey Devils', 'Devils'),
            ('New York Islanders', 'Islanders'), ('New York Rangers', 'Rangers'), ('Ottawa Senators', 'Senators'),
            ('Philadelphia Flyers', 'Flyers'), ('Pittsburgh Penguins', 'Penguins'), ('San Jose Sharks', 'Sharks'),
            ('Seattle Kraken', 'Kraken'), ('St. Louis Blues', 'Blues'), ('Tampa Bay Lightning', 'Lightning'),
            ('Toronto Maple Leafs', 'Maple Leafs'), ('Utah Mammoth', 'Mammoth'), ('Utah Hockey Club', 'Utah Hockey Club'),
            ('Vancouver Canucks', 'Canucks'), ('Vegas Golden Knights', 'Golden Knights'), ('Washington Capitals', 'Capitals'),
            ('Winnipeg Jets', 'Jets')],
    'nba': [('Atlanta Hawks', 'Hawks'), ('Boston Celtics', 'Celtics'), ('Brooklyn Nets', 'Nets'), ('Charlotte Hornets', 'Hornets'),
            ('Chicago Bulls', 'Bulls'), ('Cleveland Cavaliers', 'Cavaliers'), ('Dallas Mavericks', 'Mavericks'),
            ('Denver Nuggets', 'Nuggets'), ('Detroit Pistons', 'Pistons'), ('Golden State Warriors', 'Warriors'),
            ('Houston Rockets', 'Rockets'), ('Indiana Pacers', 'Pacers'), ('Los Angeles Clippers', 'Clippers'),
            ('Los Angeles Lakers', 'Lakers'), ('Memphis Grizzlies', 'Grizzlies'), ('Miami Heat', 'Heat'), ('Milwaukee Bucks', 'Bucks'),
            ('Minnesota Timberwolves', 'Timberwolves'), ('New Orleans Pelicans', 'Pelicans'), ('New York Knicks', 'Knicks'),
            ('Oklahoma City Thunder', 'Thunder'), ('Orlando Magic', 'Magic'), ('Philadelphia 76ers', '76ers'),
            ('Phoenix Suns', 'Suns'), ('Portland Trail Blazers', 'Trail Blazers'), ('Sacramento Kings', 'Kings'),
            ('San Antonio Spurs', 'Spurs'), ('Toronto Raptors', 'Raptors'), ('Utah Jazz', 'Jazz'), ('Washington Wizards', 'Wizards')],
}


def team_names(rows: list[dict], static: list[tuple[str, str]] | None = None) -> dict[str, str]:
    """Polymarket /teams rows -> {normalised name or alias: full name}.

    The table is inconsistent across leagues (NFL: name "Dallas Cowboys", alias "Cowboys";
    college: name "Rams", alias "Fordham"), so the full name is whichever contains the other,
    else "alias name". Keys shared by two different teams are dropped as ambiguous.
    ``static`` (full name, nickname) pairs take precedence over the table."""
    fixed = {}
    for full, nick in static or []:
        fixed[norm(full)] = fixed[norm(nick)] = full
    out: dict[str, str] = {}
    bad: set[str] = set()
    for t in rows:
        name, alias = (t.get('name') or '').strip(), (t.get('alias') or '').strip()
        n, a = norm(name), norm(alias)
        if not n:
            continue
        full = name if (not a or a in n) else alias if n in a else f'{alias} {name}'
        for k in {n, a, norm(full)} - {''}:
            if k in out and norm(out[k]) != norm(full):
                bad.add(k)
            out.setdefault(k, full)
    return {k: v for k, v in out.items() if k not in bad and k not in fixed} | fixed


# Kalshi ticker code -> Polymarket slug code, per league, where they are known to differ. Only
# used to find candidate slugs for settled games; every match is still confirmed by name.
CODE_ALIASES: dict[str, dict[str, str]] = {
    'nhl': {'wsh': 'wsh', 'mon': 'mon', 'mtl': 'mon', 'utah': 'utah', 'uta': 'utah', 'la': 'lak', 'lak': 'lak', 'nj': 'nj',
            'sj': 'sj', 'tb': 'tb', 'vgk': 'vgk', 'cgy': 'cal', 'cal': 'cal', 'clb': 'cbj', 'cbj': 'cbj'},
    'nfl': {'wsh': 'was', 'was': 'was', 'jax': 'jax', 'jac': 'jax', 'la': 'lar', 'lar': 'lar', 'lv': 'lv'},
    'nba': {'gs': 'gsw', 'gsw': 'gsw', 'no': 'nop', 'nop': 'nop', 'ny': 'nyk', 'nyk': 'nyk', 'sa': 'sas', 'sas': 'sas',
            'phx': 'phx', 'uta': 'uta', 'bkn': 'bkn', 'was': 'was', 'wsh': 'was'},
    'mlb': {'ath': 'oak', 'oak': 'oak', 'az': 'ari', 'ari': 'ari', 'cws': 'cws', 'chw': 'cws', 'kc': 'kc', 'sd': 'sd',
            'sf': 'sf', 'tb': 'tb', 'wsh': 'wsh', 'was': 'wsh'},
    'wnba': {'gs': 'gsv', 'gsv': 'gsv', 'la': 'la', 'lv': 'lv', 'ny': 'ny', 'wsh': 'was', 'was': 'was'},
}


def expand_outcome(outcome: str, teams: dict[str, str] | None) -> str:
    """Polymarket outcomes are sometimes nicknames ("Seahawks"); the league's /teams table gives
    the full name ("Seattle Seahawks"). ``teams`` maps normalised alias or name -> full name."""
    return (teams or {}).get(norm(outcome), outcome)


# ---------------------------------------------------------------- matching

def match_sides(kalshi_sides: list[dict], poly_sides: list[dict], ordered: bool = True) -> tuple[dict[int, int] | None, str]:
    """Map each Kalshi outcome to one Polymarket outcome.

    ``kalshi_sides``: [{'code': 'SEA', 'name': 'Seattle'}, ...] (ticker suffix, yes_sub_title)
    ``poly_sides``:   [{'code': 'sea', 'name': 'Seattle Seahawks'}, ...] (slug code, full outcome name)
    A pair is compatible when the codes are equal or the names match. The mapping must be a
    bijection that is the *only* compatible one, and at least one pair must agree by name.
    """
    if len(kalshi_sides) != 2 or len(poly_sides) != 2:
        return None, 'not a two-way market'
    by_name = [[name_match(k['name'], p['name'], ordered) or name_match(p['name'], k['name'], ordered) for p in poly_sides]
               for k in kalshi_sides]
    by_code = [[bool(k.get('code')) and norm(k['code']) == norm(p.get('code')) for p in poly_sides] for k in kalshi_sides]
    ok = [[by_name[i][j] or by_code[i][j] for j in range(2)] for i in range(2)]
    straight, crossed = ok[0][0] and ok[1][1], ok[0][1] and ok[1][0]
    if straight == crossed:
        return None, 'ambiguous' if straight else 'participants differ'
    pairs = [(0, 0), (1, 1)] if straight else [(0, 1), (1, 0)]
    others = [(0, 1), (1, 0)] if straight else [(0, 0), (1, 1)]
    if any(by_name[i][j] for i, j in others):
        return None, 'ambiguous'
    if not any(by_name[i][j] for i, j in pairs):
        return None, 'codes only, no name confirmation'
    return dict(pairs), 'ok'


def match_game(kalshi_event: dict, poly_games: list[dict]) -> tuple[dict | None, str]:
    """Find the one Polymarket game for a Kalshi game event.

    ``kalshi_event``: {'event_ticker', 'league', 'date', 'start' (HHMM or None), 'sides': [...]}
    ``poly_games``:   [{'slug', 'league', 'date', 'start' (datetime UTC or None), 'sides': [...]}]
    Same league and ET date, participants matched by ``match_sides``; a doubleheader (two
    Polymarket games that both fit) is resolved only by an equal scheduled start, else rejected.
    """
    fits = []
    for g in poly_games:
        if g['league'] != kalshi_event['league'] or g['date'] != kalshi_event['date']:
            continue
        mapping, why = match_sides(kalshi_event['sides'], g['sides'], kalshi_event.get('kind', 'team') == 'team')
        if mapping is not None:
            fits.append((g, mapping))
    if not fits:
        return None, 'no Polymarket game'
    if len(fits) > 1:
        hhmm = kalshi_event.get('start')
        timed = [(g, mp) for g, mp in fits if hhmm and g.get('start') and g['start'].astimezone(NY).strftime('%H%M') == hhmm]
        if len(timed) != 1:
            return None, 'several Polymarket games fit (doubleheader?)'
        fits = timed
    g, mapping = fits[0]
    return {'poly': g, 'mapping': mapping}, 'ok'


def kalshi_game(event: dict, league: str, kind: str = 'team') -> dict | None:
    """Normalise a Kalshi game event (with nested markets) for matching."""
    ms = [m for m in event.get('markets') or [] if m.get('market_type', 'binary') == 'binary']
    if len(ms) != 2:
        return None
    d = kalshi_event_date(event['event_ticker'])
    if d is None:
        return None
    return {'event_ticker': event['event_ticker'], 'league': league, 'kind': kind, 'date': d,
            'start': kalshi_start_hhmm(event['event_ticker']), 'markets': ms,
            'sides': [{'code': m['ticker'].rsplit('-', 1)[-1], 'name': m.get('yes_sub_title') or ''} for m in ms]}


def poly_game(market: dict, teams: dict[str, str] | None = None) -> dict | None:
    """Normalise a Polymarket moneyline market (gamma payload) for matching."""
    info = parse_game_slug(market.get('slug', ''))
    if not info or (market.get('sportsMarketType') not in (None, 'moneyline')):
        return None
    try:
        outcomes = json.loads(market['outcomes']) if isinstance(market.get('outcomes'), str) else market.get('outcomes')
        tokens = json.loads(market['clobTokenIds']) if isinstance(market.get('clobTokenIds'), str) else market.get('clobTokenIds')
    except (TypeError, ValueError):
        return None
    if not outcomes or len(outcomes) != 2 or not tokens or len(tokens) != 2 or {norm(o) for o in outcomes} & {'yes', 'no'}:
        return None
    start = None
    if market.get('gameStartTime'):
        try:
            start = datetime.fromisoformat(market['gameStartTime'].replace(' ', 'T').replace('+00', '+00:00').replace('Z', '+00:00'))
        except ValueError:
            start = None
    return {'slug': market['slug'], 'league': info['league'], 'date': info['date'], 'start': start, 'tokens': tokens,
            'outcomes': outcomes, 'sides': [{'code': c, 'name': expand_outcome(o, teams)} for c, o in zip(info['codes'], outcomes)],
            'market': market}


def candidate_slugs(kalshi: dict, league: str, aliases: dict[str, str] | None = None) -> list[str]:
    """Polymarket slugs a Kalshi game could have (both orders of the two codes, plus known code
    aliases). Used to look up settled games directly; the match is still verified by names."""
    codes = []
    for s in kalshi['sides']:
        c = s['code'].lower()
        codes.append([c] + ([aliases[c]] if aliases and c in aliases else []))
    d = kalshi['date'].isoformat()
    out = []
    for a in codes[0]:
        for b in codes[1]:
            out += [f'{league}-{a}-{b}-{d}', f'{league}-{b}-{a}-{d}']
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------- probabilities and fees

def decimal_to_prob(odds: float) -> float:
    return 1 / odds if odds > 1 else float('nan')


def american_to_prob(odds: float) -> float:
    return 100 / (odds + 100) if odds > 0 else -odds / (-odds + 100)


def devig(implied: list[float], method: str = 'power') -> list[float]:
    """Remove the bookmaker margin from implied probabilities that sum to more than 1.

    ``multiplicative`` scales them proportionally. ``power`` finds k with sum(p_i ** k) = 1,
    which takes more margin from longshots (the favourite-longshot bias in bookmaker pricing;
    Clarke, Kovalchik & Ingram 2017 find it at least as accurate as the alternatives)."""
    s = sum(implied)
    if not implied or s <= 0 or any(p <= 0 or p >= 1 for p in implied):
        raise ValueError('implied probabilities must be in (0, 1)')
    if method == 'multiplicative' or abs(s - 1) < 1e-12:
        return [p / s for p in implied]
    lo, hi = 0.2, 5.0
    for _ in range(100):
        k = (lo + hi) / 2
        if sum(p ** k for p in implied) > 1:
            lo = k
        else:
            hi = k
    k = (lo + hi) / 2
    out = [p ** k for p in implied]
    t = sum(out)
    return [p / t for p in out]


def stressed_fee(price: float) -> float:
    """Kalshi taker fee for a 1-contract order, rounded up to the whole cent: ceil(0.07 * P * (1 - P)).
    Stressed on purpose: Kalshi reports fees to $0.0001 and some series (MLB) have multiplier 0.5."""
    return math.ceil(round(0.07 * price * (1 - price) * 100, 6)) / 100


def best_trade(p_yes: float, bid: float | None, ask: float | None, fee=stressed_fee) -> tuple[str, float, float, float] | None:
    """Best taker trade on one Kalshi market toward a fair YES probability ``p_yes``:
    (side, price, fee, edge) where edge = fair value of the side - price - fee. None without a quote."""
    out = []
    if ask and 0 < ask < 1:
        out.append(('yes', ask, fee(ask), p_yes - ask - fee(ask)))
    if bid and 0 < bid < 1:
        no = round(1 - bid, 4)
        out.append(('no', no, fee(no), (1 - p_yes) - no - fee(no)))
    return max(out, key=lambda x: x[3]) if out else None


# ---------------------------------------------------------------- sportsbook consensus (optional)

def odds_api_consensus(event: dict, books: tuple[str, ...] = ('pinnacle', 'betfair_ex_eu', 'lowvig', 'betonlineag')) -> dict[str, float]:
    """De-vigged win probability per participant from one The Odds API event (h2h market).

    Sharp books first: the median over the listed books that quote the event, each de-vigged
    with the power method. Returns {} when none of them quotes it."""
    per_team: dict[str, list[float]] = {}
    for b in event.get('bookmakers') or []:
        if b.get('key') not in books:
            continue
        for mk in b.get('markets') or []:
            if mk.get('key') != 'h2h':
                continue
            outs = [o for o in mk.get('outcomes') or [] if o.get('price', 0) > 1]
            if len(outs) != 2:  # two-way only (a draw outcome means a three-way market)
                continue
            try:
                fair = devig([decimal_to_prob(o['price']) for o in outs])
            except ValueError:
                continue
            for o, p in zip(outs, fair):
                per_team.setdefault(o['name'], []).append(p)
    out = {}
    for team, ps in per_team.items():
        ps = sorted(ps)
        out[team] = ps[len(ps) // 2] if len(ps) % 2 else (ps[len(ps) // 2 - 1] + ps[len(ps) // 2]) / 2
    return out


def odds_for_game(odds_events: list[dict], game: dict) -> dict[int, float] | None:
    """Sportsbook consensus for a matched game: {kalshi side index: probability}, matched by
    both team names and the ET date of the commence time. None unless exactly one event fits."""
    fits = []
    for ev in odds_events:
        try:
            when = datetime.fromisoformat(ev['commence_time'].replace('Z', '+00:00')).astimezone(NY).date()
        except (KeyError, ValueError):
            continue
        if when != game['date']:
            continue
        sides = [{'code': None, 'name': ev.get('away_team', '')}, {'code': None, 'name': ev.get('home_team', '')}]
        mapping, _ = match_sides(game['sides'], sides)
        if mapping is not None:
            fits.append((ev, mapping, sides))
    if len(fits) != 1:
        return None
    ev, mapping, sides = fits[0]
    cons = odds_api_consensus(ev)
    out = {i: cons.get(sides[j]['name']) for i, j in mapping.items()}
    return out if all(v is not None for v in out.values()) else None


def utc(ts: int | float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc)
