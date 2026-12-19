import requests
from weather import norm
_c = {}
LIVE = ("out", "doubtful", "questionable", "day-to-day")
PATH = {"americanfootball_nfl": "football/nfl", "basketball_nba": "basketball/nba",
        "icehockey_nhl": "hockey/nhl", "baseball_mlb": "baseball/mlb"}

def team(name, sport="americanfootball_nfl"):
    """ESPN injury report (free): [(player, position, status)] for a team. NFL, NBA, NHL, MLB."""
    if sport not in PATH: return []
    if sport not in _c:
        _c[sport] = {}
        try: j = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/{PATH[sport]}/injuries", timeout=30).json()
        except Exception: j = {}
        for t in j.get("injuries", []):
            _c[sport][norm(t.get("displayName", ""))] = [((i.get("athlete") or {}).get("displayName", "?"),
                ((i.get("athlete") or {}).get("position") or {}).get("abbreviation", ""), i.get("status", ""))
                for i in t.get("injuries", []) if i.get("status", "").lower() in LIVE]
    return _c[sport].get(norm(name), [])

_n = {}
KW = ("opt out", "opts out", "opting out", "transfer portal", "enters portal", "entering the portal", "ruled out",
      "will not play", "out for the bowl", "out for bowl", "suspended", "declares for")

def cfb(name):
    """College football has no free injury report, so scan ESPN headlines for opt-outs, portal moves, suspensions."""
    if not _n:
        try: j = requests.get("https://site.api.espn.com/apis/site/v2/sports/football/college-football/news", params={"limit": 100}, timeout=30).json()
        except Exception: j = {}
        _n["a"] = [(a.get("headline", ""), (a.get("headline", "") + " " + a.get("description", "")).lower()) for a in j.get("articles", [])]
    w = name.split()
    cands = {" ".join(w[:k]).lower() for k in (len(w) - 1, len(w) - 2) if k >= 1}
    return [(h[:70], "quarterback" in t or " qb " in t) for h, t in _n["a"] if any(c in t for c in cands) and any(k in t for k in KW)][:3]
