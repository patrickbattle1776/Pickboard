"""Own team ratings from free ESPN standings (points for / against per game).
Everything here fails open: if ESPN is unreachable or the format changes, it returns None and the pick is judged on the odds alone."""
import math, requests
from weather import norm

PATH = dict(nfl="football/nfl", cfb="football/college-football", cbb="basketball/mens-college-basketball",
            nba="basketball/nba", nhl="hockey/nhl", mlb="baseball/mlb")
GROUP = dict(cfb=80, cbb=50)                                   # FBS only; Division I basketball
HFA = dict(nfl=2.0, cfb=2.5, cbb=3.5, nba=2.5, nhl=0.15, mlb=0.2)      # home edge, in points/goals/runs
SD = dict(nfl=13.5, cfb=16.0, cbb=11.0, nba=12.0, nhl=2.4, mlb=4.4)    # spread of a game's margin
SDT = dict(nfl=13.0, cfb=14.0, cbb=15.0, nba=18.0, nhl=2.4, mlb=4.2)   # spread of a game's total
FULL = dict(nfl=10, cfb=10, cbb=10, nba=15, nhl=15, mlb=30)            # games before the rating gets full weight
RATED = set(PATH)
BASE_W = 0.15   # the sportsbooks stay the boss: our rating only nudges
_cache = {}

def _walk(o):
    if isinstance(o, dict):
        if "team" in o and isinstance(o.get("stats"), list): yield o
        for v in o.values(): yield from _walk(v)
    elif isinstance(o, list):
        for v in o: yield from _walk(v)

def _stat(stats, *names):
    for n in names:
        for s in stats:
            if n in (s.get("name"), s.get("type")) and isinstance(s.get("value"), (int, float)): return float(s["value"])
    return None

def _entry(e):
    st = e["stats"]; t = e["team"] if isinstance(e["team"], dict) else {}
    name = t.get("displayName") or ((t.get("location", "") + " " + t.get("name", "")).strip())
    gp = _stat(st, "gamesPlayed")
    if not gp:
        parts = [_stat(st, k) or 0 for k in ("wins", "losses", "ties", "otLosses")]
        gp = sum(parts)
    f, a = _stat(st, "avgPointsFor"), _stat(st, "avgPointsAgainst")
    if f is None or a is None:
        pf, pa = _stat(st, "pointsFor"), _stat(st, "pointsAgainst")
        if pf is None or pa is None or not gp: return None
        f, a = pf / gp, pa / gp
    if not name or not gp or gp < 3: return None
    return norm(name), dict(name=name, gp=gp, f=f, a=a, r=f - a)

def table(sport):
    if sport in _cache: return _cache[sport]
    out = {}
    base = f"https://site.api.espn.com/apis/v2/sports/{PATH[sport]}/standings"
    for url in ([base] + ([f"{base}?group={GROUP[sport]}"] if sport in GROUP else [])):
        try:
            j = requests.get(url, timeout=30).json()
            for e in _walk(j):
                r = _entry(e)
                if r: out[r[0]] = r[1]
        except Exception as ex: print("ratings failed", sport, ex)
        if len(out) >= 20: break
    _cache[sport] = out
    return out

def find(sport, name):
    t = table(sport); n = norm(name or "")
    if n in t: return t[n]
    for k, v in t.items():
        if min(len(k), len(n)) >= 6 and (k in n or n in k): return v
    return None

def _cdf(z): return 0.5 * (1 + math.erf(z / math.sqrt(2)))

def model(sport, key, home, away):
    """(probability, weight, note) from our own rating, or None when we have no data for this game."""
    if sport not in RATED: return None
    h, a = find(sport, home), find(sport, away)
    if not h or not a: return None
    mk, who, pt = key
    gp = min(h["gp"], a["gp"]); w = BASE_W * min(1, gp / FULL[sport])
    mh = h["r"] - a["r"] + HFA[sport]               # expected home margin
    if mk in ("h2h", "spreads"):
        side, other = (h, a) if who == home else (a, h)
        m = mh if who == home else -mh
        p = _cdf((m + (pt or 0)) / SD[sport]) if mk == "spreads" else _cdf(m / SD[sport])
        note = (f"My own rating (season scoring margin per game): {side['name']} {side['r']:+.1f} vs {other['name']} {other['r']:+.1f}"
                f" with home edge, so it gives this side {p:.0%}. Small weight next to the sportsbooks.")
        return p, w, note
    if mk == "totals" and pt is not None:
        exp = (h["f"] + a["a"]) / 2 + (a["f"] + h["a"]) / 2
        po = _cdf((exp - pt) / SDT[sport]); p = po if who == "Over" else 1 - po
        return p, w * 0.7, f"Both teams' scoring averages project about {exp:.1f} total vs the {pt:g} line, which gives this side {p:.0%}. Small weight."
    return None
