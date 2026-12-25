import re, datetime as dt, requests
ESPN = {"americanfootball_nfl": "football/nfl", "americanfootball_ncaaf": "football/college-football"}
STATES = dict(x.split(" ", 1) for x in "AL Alabama,AK Alaska,AZ Arizona,AR Arkansas,CA California,CO Colorado,CT Connecticut,DE Delaware,FL Florida,GA Georgia,HI Hawaii,ID Idaho,IL Illinois,IN Indiana,IA Iowa,KS Kansas,KY Kentucky,LA Louisiana,ME Maine,MD Maryland,MA Massachusetts,MI Michigan,MN Minnesota,MS Mississippi,MO Missouri,MT Montana,NE Nebraska,NV Nevada,NH New Hampshire,NJ New Jersey,NM New Mexico,NY New York,NC North Carolina,ND North Dakota,OH Ohio,OK Oklahoma,OR Oregon,PA Pennsylvania,RI Rhode Island,SC South Carolina,SD South Dakota,TN Tennessee,TX Texas,UT Utah,VT Vermont,VA Virginia,WA Washington,WV West Virginia,WI Wisconsin,WY Wyoming,DC District of Columbia".split(","))
SCHED = {**ESPN, "basketball_ncaab": "basketball/mens-college-basketball", "basketball_nba": "basketball/nba",
         "icehockey_nhl": "hockey/nhl", "baseball_mlb": "baseball/mlb"}  # rest, form and grading data
_games, _geo_c = {}, {}

def norm(s): return re.sub(r"[^a-z]", "", s.lower())

def shift(w):
    """Expected change in game total (points). Negative = fewer points."""
    s = -min(max(w["wind"] - 12, 0) * 0.35, 6)
    s -= min(w["precip"] * 8, 2.5) + min(w["snow"] * 2, 3)
    s -= 1.5 if w["temp"] < 25 else 0.75 if w["temp"] < 35 else 0
    return round(s, 2)

def _scoreboard(sport):
    if sport not in _games:
        a = dt.date.today(); b = a + dt.timedelta(days=9)
        path = ESPN[sport]; extra = {"groups": 80} if "college" in path else {}
        try:
            j = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard",
                params={"dates": f"{a:%Y%m%d}-{b:%Y%m%d}", "limit": 400, **extra}, timeout=30).json()
        except Exception: j = {}
        g = {}
        for e in j.get("events", []):
            c = e["competitions"][0]; v = c.get("venue", {}); ad = v.get("address", {})
            home = next((t["team"]["displayName"] for t in c["competitors"] if t["homeAway"] == "home"), None)
            if home: g[norm(home)] = (ad.get("city"), ad.get("state"), v.get("indoor", False))
        _games[sport] = g
    return _games[sport]

def _geo(city, st):
    k = (city, st)
    if k not in _geo_c:
        try:
            r = requests.get("https://geocoding-api.open-meteo.com/v1/search",
                params={"name": city, "count": 10, "countryCode": "US"}, timeout=20).json().get("results", [])
            m = [x for x in r if x.get("admin1") == STATES.get(st, "")] or r
            _geo_c[k] = (m[0]["latitude"], m[0]["longitude"]) if m else None
        except Exception: _geo_c[k] = None
    return _geo_c[k]

def forecast(sport, ev):
    if sport not in ESPN: return None  # basketball is indoors; golf venue unknown
    g = _scoreboard(sport); h = norm(ev["home_team"])
    v = g.get(h) or next((x for k, x in g.items() if h in k or k in h), None)
    if not v or v[2] or not v[0]: return None  # unknown venue or dome
    pos = _geo(v[0], v[1])
    if not pos: return None
    try:
        j = requests.get("https://api.open-meteo.com/v1/forecast", params=dict(latitude=pos[0], longitude=pos[1],
            hourly="temperature_2m,precipitation,snowfall,wind_speed_10m", temperature_unit="fahrenheit",
            wind_speed_unit="mph", timezone="UTC", forecast_days=14), timeout=20).json()["hourly"]
        t = dt.datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00")).strftime("%Y-%m-%dT%H:00")
        i = j["time"].index(t)
    except Exception: return None
    w = dict(temp=j["temperature_2m"][i], precip=j["precipitation"][i], snow=j["snowfall"][i], wind=j["wind_speed_10m"][i])
    txt = f"{w['wind']:.0f} mph wind, {w['temp']:.0f}F" + (", rain" if w["precip"] >= 0.2 else "") + (", snow" if w["snow"] >= 0.1 else "")
    return dict(shift=shift(w), text=txt)

_past_c = {}
def _extra(path): return {"groups": 80} if "college-football" in path else {"groups": 50} if "mens-college-basketball" in path else {}

def _past(sport):
    """Last completed game date, home city, and recent results for every team (ESPN, free)."""
    if sport not in _past_c:
        b = dt.date.today(); a = b - dt.timedelta(days=21)
        path = SCHED[sport]
        last, loc, res = {}, {}, {}
        try:
            j = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard",
                params={"dates": f"{a:%Y%m%d}-{b:%Y%m%d}", "limit": 600, **_extra(path)}, timeout=30).json()
        except Exception: j = {}
        for e in j.get("events", []):
            try:
                if not e["status"]["type"]["completed"]: continue
                d = dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00")).date()
                cs = e["competitions"][0]["competitors"]
                sc = {norm(t["team"]["displayName"]): float(t.get("score") or 0) for t in cs}
                for t in cs:
                    k = norm(t["team"]["displayName"])
                    if d > last.get(k, dt.date.min): last[k] = d
                    loc[k] = t["team"].get("location")
                    opp = [v for kk, v in sc.items() if kk != k]
                    if opp: res.setdefault(k, []).append((d, sc[k], opp[0]))
            except Exception: continue
        _past_c[sport] = (last, loc, res)
    return _past_c[sport]

def _find(d, name):
    n = norm(name)
    return d.get(n) or next((v for k, v in d.items() if n in k or k in n), None)

def sched(sport, ev):
    """Rest days for each team and time zones the away team crosses."""
    if sport not in SCHED: return None
    last, loc, _ = _past(sport)
    kick = dt.datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00")).date()
    hl, al = _find(last, ev["home_team"]), _find(last, ev["away_team"])
    tz = None
    v = _scoreboard(sport).get(norm(ev["home_team"])) if sport in ESPN else None
    base = _find(loc, ev["away_team"])
    if v and v[0] and base:
        a, b = _geo(v[0], v[1]), _geo(base, None)
        if a and b: tz = round(abs(a[1] - b[1]) / 15)
    return dict(rest_h=(kick - hl).days if hl else None, rest_a=(kick - al).days if al else None, tz=tz)

def adv(s):
    """Points of edge for the home side from rest and travel (small priors, re-weighted by learning)."""
    if not s: return 0, None
    pts, note = 0, []
    if s["rest_h"] is not None and s["rest_a"] is not None:
        d = min(s["rest_h"], 10) - min(s["rest_a"], 10)
        pts += max(-2, min(2, 0.3 * d))
        if abs(d) >= 2: note.append(f"rest {s['rest_h']}d home vs {s['rest_a']}d away")
    if s["tz"] and s["tz"] >= 2: pts += 0.5; note.append(f"away team crosses {s['tz']} time zones")
    return round(pts, 2), "; ".join(note) or None

def golf_forecast(title, start_iso):
    """Daytime forecast for the tournament's first four days. sig = (wind bucket, rain bucket)."""
    try:
        j = requests.get("https://site.api.espn.com/apis/site/v2/sports/golf/pga/scoreboard", timeout=30).json()
        t = norm(title)
        e = next(e for e in j.get("events", []) if norm(e.get("name", "")) and (norm(e["name"]) in t or t in norm(e["name"])))
        ad = (e.get("courses") or [{}])[0].get("address") or e.get("competitions", [{}])[0].get("venue", {}).get("address", {})
        pos = _geo(ad["city"], ad.get("state"))
        h = requests.get("https://api.open-meteo.com/v1/forecast", params=dict(latitude=pos[0], longitude=pos[1],
            hourly="precipitation,wind_speed_10m", wind_speed_unit="mph", timezone="auto", forecast_days=14), timeout=20).json()["hourly"]
        d0 = dt.datetime.fromisoformat(start_iso.replace("Z", "+00:00")).date()
        idx = [i for i, x in enumerate(h["time"]) if 0 <= (dt.date.fromisoformat(x[:10]) - d0).days <= 3 and 8 <= int(x[11:13]) <= 18]
        wind = max(h["wind_speed_10m"][i] for i in idx); rain = sum(h["precipitation"][i] >= 0.3 for i in idx)
    except Exception: return None
    sig = [int(wind // 8), 0 if rain < 2 else 1 if rain < 8 else 2]
    return dict(sig=sig, wind=wind, text=f"Forecast: gusts to {wind:.0f} mph, {rain} rainy hours")

PRI = {1: .99, 2: .94, 3: .85, 4: .79, 5: .65, 6: .63, 7: .61, 8: .51}  # first-round win rate by seed, 1985-2024
_sd = []
def seed_prior(ev, team):
    """March Madness: historical first-round win rate for this seed, when ESPN lists seeds for a 1-16 style pairing."""
    if not _sd:
        _sd.append([])
        try:
            a = dt.date.today(); b = a + dt.timedelta(days=9)
            j = requests.get("https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard",
                params={"dates": f"{a:%Y%m%d}-{b:%Y%m%d}", "groups": 100, "limit": 400}, timeout=30).json()
            for e in j.get("events", []):
                c = e["competitions"][0]["competitors"]
                _sd[0].append({norm(t["team"]["displayName"]): int((t.get("curatedRank") or {}).get("current", 99)) for t in c})
        except Exception: pass
    n = norm(team)
    for g in _sd[0]:
        m = {k: v for k, v in g.items() if k == n or n in k or k in n}
        if m and len(g) == 2 and sum(g.values()) == 17:
            s = list(m.values())[0]
            return PRI[s] if s <= 8 else 1 - PRI[17 - s]
    return None

def form(sport, team):
    """Plain-English recent form from the last 3 completed games."""
    if sport not in SCHED: return None
    r = _find(_past(sport)[2], team)
    if not r or len(r) < 2: return None
    r = sorted(r)[-3:]
    wins = sum(pf > pa for _, pf, pa in r); m = sum(pf - pa for _, pf, pa in r) / len(r)
    return f"{team.split()[-1]} are {wins}-{len(r) - wins} in their last {len(r)} (average margin {m:+.1f})"

_fin = {}
FIN_ERR = {}
def finals(sport):
    """Completed games from the last two weeks with final scores (ESPN, free, no odds credits). One request per day, which is the most reliable way to ask."""
    if sport not in _fin:
        path = SCHED[sport]; out, seen, errs = [], set(), []
        today = dt.date.today()
        for i in range(-1, 14):
            d = today - dt.timedelta(days=i)
            try:
                r = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard",
                    params={"dates": f"{d:%Y%m%d}", "limit": 400, **_extra(path)}, timeout=30)
                r.raise_for_status(); j = r.json()
            except Exception as ex:
                errs.append(f"{d:%m/%d} {type(ex).__name__}"); continue
            for e in j.get("events", []):
                try:
                    if e.get("id") in seen: continue
                    seen.add(e.get("id"))
                    st = e["status"]["type"]; cs = e["competitions"][0]["competitors"]
                    h = next(t for t in cs if t["homeAway"] == "home"); v = next(t for t in cs if t["homeAway"] == "away")
                    nm = dict(home=norm(h["team"]["displayName"]), away=norm(v["team"]["displayName"]))
                    if st.get("name") in ("STATUS_POSTPONED", "STATUS_CANCELED"): out.append(dict(nm, hs=0.0, as_=0.0, void=True)); continue
                    if not st["completed"]: continue
                    out.append(dict(nm, hs=float(h.get("score") or 0), as_=float(v.get("score") or 0)))
                except Exception: continue
        _fin[sport] = out; FIN_ERR[sport] = errs[:6]
    return _fin[sport]

_div = {}
def _teams(group):
    if group not in _div:
        a = dt.date.today() - dt.timedelta(days=1); b = a + dt.timedelta(days=12); out = set()
        try:
            j = requests.get("https://site.api.espn.com/apis/site/v2/sports/football/college-football/scoreboard",
                params={"dates": f"{a:%Y%m%d}-{b:%Y%m%d}", "groups": group, "limit": 400}, timeout=30).json()
            for e in j.get("events", []):
                for t in e["competitions"][0]["competitors"]: out.add(norm(t["team"]["displayName"]))
        except Exception: pass
        _div[group] = out
    return _div[group]

def is_fbs(ev):
    """False only when a team is listed as FCS (ESPN group 81) and not as FBS (group 80). If ESPN can't be reached, nothing is dropped."""
    fcs, fbs = _teams(81), _teams(80)
    return not any(norm(t) in fcs and norm(t) not in fbs for t in (ev.get("home_team"), ev.get("away_team")) if t)
