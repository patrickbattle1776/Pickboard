import os, json, datetime as dt, requests
import ratings
from weather import forecast, sched, adv, golf_forecast, seed_prior, form, finals, norm, SCHED, is_fbs, FIN_ERR
import injuries

K = os.environ.get("ODDS_API_KEY", ""); API = "https://api.the-odds-api.com/v4"
HERE = os.path.dirname(os.path.abspath(__file__))
NOW = dt.datetime.now(dt.timezone.utc); TODAY = NOW.strftime("%Y-%m-%d")
from zoneinfo import ZoneInfo
BDAY = NOW.astimezone(ZoneInfo("America/Denver")).strftime("%Y-%m-%d")  # credits are counted per Mountain-time day
DIAG = dict(finals={}, unmatched=[])
MINE = ("draftkings", "fanduel")
LABEL = dict(nfl="NFL", cfb="NCAA Football", cbb="NCAA Basketball", nba="NBA", nhl="NHL", mlb="MLB", golf="PGA Golf", tennis="Tennis")
KEYS = dict(nfl="americanfootball_nfl", cfb="americanfootball_ncaaf", cbb="basketball_ncaab", nba="basketball_nba", nhl="icehockey_nhl", mlb="baseball_mlb")
DEFAULT_EST = dict(nfl=1.7, cfb=1.3, cbb=2.5, nba=3.0, nhl=3.0, mlb=3.0, golf=0.4, tennis=1.0)  # credits per day when in season
PPT = {"americanfootball_nfl": 0.031, "americanfootball_ncaaf": 0.027}  # probability change per point of total, football weather
CLOSE = dict(nfl=3, cfb=3, cbb=3, nba=3, nhl=1, mlb=1, tennis=1)  # what counts as a close loss
CREDITS = {}; BUD = {}

def fam_of(k):
    for f, v in KEYS.items():
        if k == v: return f
    return "golf" if k.startswith("golf_") else "tennis" if k.startswith("tennis_") else None

def parse(s): return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
def imp(a): return 100 / (a + 100) if a > 0 else -a / (-a + 100)
def dec(a): return 1 + a / 100 if a > 0 else 1 + 100 / -a
def load(f, d):
    try: return json.load(open(os.path.join(HERE, f)))
    except Exception: return d
def save(f, o): json.dump(o, open(os.path.join(HERE, f), "w"), indent=1)
def label(p): return f"{p['pick']} {p['point'] if p['point'] is not None else ''}".strip()

# ---------- settings, credits, budget ----------
def settings():
    d = dict(sports=dict(nfl=True, cfb=True, cbb=True, nba=True, nhl=True, mlb=True, golf=True, tennis=False),
             paused=False, pause_until=None, reset_day=18, floor=25)
    s = load("settings.json", {})
    d["sports"].update(s.get("sports", {}))
    for k in ("paused", "pause_until", "reset_day", "floor"):
        if k in s: d[k] = s[k]
    return d

def paused(S): return bool(S["paused"]) or (bool(S.get("pause_until")) and TODAY <= S["pause_until"])

def can_pull(S):
    if paused(S): return False
    left = CREDITS.get("remaining", BUD.get("left"))
    return left is None or left > S["floor"]  # below the floor we stop spending and only grade and check scratches for free

def get(path, fam=None, **q):
    r = requests.get(API + path, params={"apiKey": K, **q}, timeout=30)
    r.raise_for_status()
    for k in ("remaining", "used", "last"):
        v = r.headers.get(f"x-requests-{k}")
        if v is not None:
            try: CREDITS[k] = int(float(v))
            except ValueError: pass
    if fam and CREDITS.get("last"):
        d = BUD.setdefault("log", {}).setdefault(BDAY, {}); d[fam] = d.get(fam, 0) + CREDITS["last"]
    return r.json()

PRIORITY = ["nfl", "cfb", "nba", "cbb", "nhl", "mlb", "tennis", "golf"]  # who gets credits first on a busy day

def spent_today(): return sum(BUD.get("log", {}).get(BDAY, {}).values())

def allowance(S):
    """Credits the daily slip may spend today: what's left spread evenly over the days until reset, minus a reserve for the weekly slip."""
    left = CREDITS.get("remaining", BUD.get("left"))
    if left is None: return 99
    reserve = 8 / 7  # about 8 credits a week for the Tuesday slip
    return max(0.0, (left + spent_today() - S["floor"]) / max(1, days_left(S)) - reserve)

def days_left(S):
    day = max(1, min(28, int(S["reset_day"]))); t = NOW.date()
    nxt = dt.date(t.year, t.month, day)
    if nxt <= t: nxt = dt.date(t.year + (t.month == 12), t.month % 12 + 1, day)
    return (nxt - t).days

def write_budget(S, active):
    log = BUD.get("log", {}); keep = sorted(log)[-45:]; log = {k: log[k] for k in keep}
    first = dt.date.fromisoformat(keep[0]) if keep else NOW.date()
    elapsed = max(1, min(14, (NOW.date() - first).days + 1)); w = min(1.0, elapsed / 7)
    old = BUD.get("per_sport", {}); per = {}
    for f in LABEL:
        recent = sum(log[d].get(f, 0) for d in keep[-14:])
        est = w * recent / elapsed + (1 - w) * DEFAULT_EST[f]
        per[f] = dict(label=LABEL[f], est_daily=round(est, 2), in_season=(f in active) if active is not None else old.get(f, {}).get("in_season", True))
    save("budget.json", dict(updated=NOW.isoformat(), left=CREDITS.get("remaining", BUD.get("left")), used=CREDITS.get("used", BUD.get("used")),
        days_left=days_left(S), reset_day=S["reset_day"], floor=S["floor"], overhead=1, per_sport=per, log=log))

# ---------- candidates ----------
def inj_risk(ev, key, sport):
    """(avoid?, probability penalty, note)."""
    if key[0] != "totals" and key[1] not in (ev["home_team"], ev["away_team"]): return False, 0, None
    teams = [ev["home_team"], ev["away_team"]] if key[0] == "totals" else [key[1]]
    blk, pen, notes = False, 0, []
    for t in teams:
        if sport == KEYS["cfb"]:  # no injury report: scan headlines for opt-outs, portal moves, suspensions
            hits = injuries.cfb(t)
            if any(q for _, q in hits) or len(hits) >= 2: blk = True
            pen += min(0.015 * len(hits), 0.045); notes += ["Headline watch: " + h for h, _ in hits[:1]]
            continue
        r = injuries.team(t, sport)
        if sport == KEYS["nfl"]:
            qb = [x for x in r if x[1] == "QB"]
            sk = [x for x in r if x[1] in ("RB", "WR", "TE") and x[2].lower() in ("questionable", "doubtful")]
            if qb: blk = True; notes.append(f"{qb[0][0]} {qb[0][2]}")
            if len(sk) >= 2: blk = True
            pen += min(0.012 * len(sk), 0.036); notes += [f"{x[0]} {x[2]}" for x in sk]
        elif sport in (KEYS["nba"], KEYS["nhl"]):
            sk = [x for x in r if x[2].lower() in ("questionable", "doubtful", "day-to-day")]
            if len(sk) >= 3 or any(x[1] == "G" for x in sk): blk = True
            pen += min(0.012 * len(sk), 0.036); notes += [f"{x[0]} {x[2]}" for x in sk[:3]]
    return blk, pen, ", ".join(notes) or None

def ev_cands(ev, s, f, L):
    sk = s["key"]; golf = f == "golf"; res = []
    if f == "cfb" and not is_fbs(ev): return res  # FBS only: skip FCS and smaller schools
    wx = forecast(sk, ev) if f in ("nfl", "cfb") else None
    gw = golf_forecast(s["title"], ev["commence_time"]) if golf else None
    if golf and (not gw or gw["sig"][0] >= 3 or gw["sig"][1] == 2): return res  # no forecast or rough weather: skip golf
    ap, rnote = (0, None) if golf or f == "tennis" else adv(sched(sk, ev))
    probs, mine = {}, {}
    for bk in ev["bookmakers"]:
        for m in bk["markets"]:
            tot = sum(imp(o["price"]) for o in m["outcomes"]) or 1
            for o in m["outcomes"]:
                key = (m["key"], o["name"], o.get("point"))
                probs.setdefault(key, []).append(imp(o["price"]) / tot)  # de-vigged
                if bk["key"] in MINE: mine.setdefault(key, {})[bk["title"]] = o["price"]
    teams = (ev.get("home_team"), ev.get("away_team"))
    for key, lines in mine.items():
        p = probs[key]
        if len(p) < 3: continue
        book, price = max(lines.items(), key=lambda kv: kv[1])
        fair = fair0 = sum(p) / len(p)
        why = [f"{len(p)} sportsbooks average {fair0:.0%} for this; {book} pays as if it's {imp(price):.0%}."]
        fair += max(-.04, min(.04, .5 * L["bias"]))  # self-calibration
        sh = wx["shift"] if wx else 0
        blk, pen, inj = inj_risk(ev, key, sk) if f in ("nfl", "cfb", "nba", "nhl") else (False, 0, None)
        if key[0] != "totals" or key[1] == "Over": fair -= pen
        if inj: why.append("Injury watch: " + inj)
        rp = 0; ag = 0  # ag = independent reasons that back this side beyond the sportsbook average
        if key[0] in ("h2h", "spreads") and ap:
            rp = ap if key[1] == ev["home_team"] else -ap
            fair += 0.03 * rp * L["rest_weight"]
            if rnote and rp > 0: ag += 1
            if rnote and rp: why.append(("Rest/travel favors this side: " if rp > 0 else "Rest/travel works against this side: ") + rnote)
        if f == "cbb" and key[0] == "h2h":
            sp = seed_prior(ev, key[1])
            if sp and sp > fair0 + 0.02: ag += 1
            if sp: fair = 0.85 * fair + 0.15 * sp; why.append(f"Seed history gives this side about {sp:.0%}.")
        mp = None
        if f in ratings.RATED and key[0] in ("h2h", "spreads", "totals"):
            try: mdl = ratings.model(f, key, ev.get("home_team"), ev.get("away_team"))
            except Exception as e: mdl = None; print("rating error", e)
            if mdl:
                mp, w, note = mdl
                if mp >= fair0 + 0.01: ag += 1
                fair += max(-.05, min(.05, w * (mp - fair))); why.append(note)
        if gw and gw["sig"][0] >= 2: fair *= 0.93 if fair > 0.10 else 1.05
        if wx and key[0] == "totals":
            d = PPT[sk] * sh * L["weather_weight"]
            fair += d if key[1] == "Over" else -d
            if abs(sh) >= 1.5 and key[1] == "Under": ag += 1
            if abs(sh) >= 1.5: why.append(f"Weather ({wx['text']}) should trim scoring, which helps the Under.")
        elif wx and key[0] == "spreads" and key[2] is not None:
            fair += (1 if key[2] > 0 else -1) * 0.0024 * abs(key[2]) * min(abs(sh) / 4, 1) * L["weather_weight"]
            if abs(sh) >= 1.5 and key[2] > 0: ag += 1
            if abs(sh) >= 1.5 and key[2] > 0: why.append(f"Weather ({wx['text']}) compresses margins, which helps the underdog.")
        if f == "nfl" and key[0] == "spreads" and key[2] is not None and key[2] > 0 and key[2] in (3, 3.5, 7, 7.5):
            fair += 0.012 if key[2] in (3, 3.5) else 0.008; ag += 1
            why.append(f"Underdog at +{key[2]:g} covers the key number {3 if key[2] in (3, 3.5) else 7}, where NFL games land most often.")
        if key[0] in ("h2h", "spreads") and key[1] in teams and f in KEYS:
            fm = form(sk, key[1])
            if fm: why.append("Form: " + fm + ".")
        if len(lines) > 1:
            why.append("Best price: " + ", ".join(f"{b} {v:+d}" for b, v in sorted(lines.items(), key=lambda kv: -kv[1])) + ".")
        if key[0] != "outrights": fair = max(.02, min(.98, fair))
        walk = None
        if key[0] != "outrights":  # the price where this stops being worth it
            walk = round(-(fair / (1 - fair)) * 100) if fair >= .5 else round(((1 - fair) / fair) * 100)
            why.append(f"Walk-away price: still worth it at {walk:+d} or better. If the number moves worse, pass.")
        res.append(dict(id=f"{ev['id']}|{key[0]}|{key[1]}|{key[2]}", event_id=ev["id"], sport=sk, fam=f, sport_name=s["title"],
            event=ev.get("home_team") and f"{ev['away_team']} @ {ev['home_team']}" or s["title"],
            start=ev["commence_time"], market=key[0], pick=key[1], point=key[2], book=book, price=price, lines=lines,
            fair_p=round(fair, 4), agree=ag, walk=walk, model_p=mp and round(mp, 4), edge=round(fair - imp(price), 4), books=len(p), wx=wx and wx["text"], wx_shift=round(sh, 2),
            status="pending", home=ev.get("home_team"), away=ev.get("away_team"), open_price=price, open_point=key[2],
            now_price=price, now_point=key[2], inj=inj, inj_block=blk, rest_pts=round(rp, 2), rest_note=rnote if rp else None,
            gwx=gw and dict(text=gw["text"], sig=gw["sig"]), why=why))
    return res

def candidates(L, S, fams, hours, capped=False, window=None, markets=None):
    """Pull odds only for switched-on sports that have games in the window. Checking for games is free.
    capped=True (daily slip) also stops once today's credit allowance is spent, dropping the lowest-priority sports first."""
    out, pulled, skipped = [], set(), set()
    try: sports = get("/sports")
    except Exception as e: print("sports list failed", e); return out, pulled, skipped
    start, end = window if window else (NOW, NOW + dt.timedelta(hours=hours))
    sports = sorted(sports, key=lambda s: PRIORITY.index(fam_of(s["key"])) if fam_of(s["key"]) in PRIORITY else 99)
    for s in sports:
        f = fam_of(s["key"])
        if not f or f not in fams or not s["active"] or not can_pull(S): continue
        golf = f == "golf"
        if not golf:
            try: soon = [e for e in get(f"/sports/{s['key']}/events") if start < parse(e["commence_time"]) < end]
            except Exception as e: print("events failed", s["key"], e); continue
            if not soon: continue
        if capped and spent_today() + (1 if f in ("golf", "tennis") else 3) > allowance(S):
            skipped.add(f); continue  # over today's allowance
        try:
            events = get(f"/sports/{s['key']}/odds", fam=f, regions="us", oddsFormat="american",
                         markets="outrights" if golf else "h2h" if f == "tennis" else (markets or "h2h,spreads,totals"))
        except Exception as e: print("skip", s["key"], e); continue
        pulled.add(f)
        for ev in events:
            lo = NOW - dt.timedelta(days=3) if golf else start  # golf can still be bet during the first days of a tournament
            if lo < parse(ev["commence_time"]) < end:
                try: out += ev_cands(ev, s, f, L)
                except Exception as e: print("candidate error", ev.get("id"), e)
    return out, pulled, skipped

def tomorrow_window():
    """Games starting during tomorrow (Mountain time), so there is a full day to place the bets."""
    from zoneinfo import ZoneInfo
    z = ZoneInfo("America/Denver"); t = NOW.astimezone(z).date() + dt.timedelta(days=1)
    a = dt.datetime(t.year, t.month, t.day, tzinfo=z)
    return a.astimezone(dt.timezone.utc), (a + dt.timedelta(days=1)).astimezone(dt.timezone.utc), t

TRUST = dict(nhl=0.7, mlb=0.7)  # no goalie / starting-pitcher data yet, so shrink these toward 50%

def pickem_totals_on():
    """Splash pick'ems are spreads only until the college season thins out in early December, then totals are added."""
    return (NOW.month, NOW.day) >= (12, 6) or NOW.month <= 2

def pickem_picks(c, tue=None):
    """Always 5 picks. Top 5 across NFL and FBS ranked by chance to cover; a spread pick and a total pick in the same game are both allowed.
    If the clean slate has fewer than 5, it relaxes step by step (injury-flagged picks, then games a few days further out) so you still get 5."""
    ok = ("spreads", "totals") if pickem_totals_on() else ("spreads",)
    try: stale = (NOW.date() - dt.date.fromisoformat((tue or {}).get("date", "1970-01-01"))).days > 6
    except Exception: stale = True
    tl = {} if stale else (tue or {}).get("lines", {})  # only trust a snapshot from this week
    def adj(x):
        """Rate the pick at Tuesday's line, which is the line Splash is still using, if we saved it."""
        k = f"{x['event_id']}|{x['market']}|{x['pick']}"
        if k not in tl or tl[k] == x["point"]: return x
        sd = (ratings.SD if x["market"] == "spreads" else ratings.SDT)[x["fam"]]
        d = (tl[k] - x["point"]) if (x["market"] == "spreads" or x["pick"] == "Under") else (x["point"] - tl[k])  # positive = Tuesday's line was easier for this side
        mv = f"Line moved since Tuesday: {tl[k]:+g} to {x['point']:+g}. Splash still has Tuesday's number, so this is rated at {tl[k]:+g}." if x["market"] == "spreads" else \
             f"Total moved since Tuesday: {tl[k]:g} to {x['point']:g}. Splash still has Tuesday's number, so this is rated at {tl[k]:g}."
        return dict(x, fair_p=max(.02, min(.98, x["fair_p"] + d / (sd * 2.5066))), point=tl[k], fri_point=x["point"], why=[mv] + x["why"], tue_line=True)
    def build(hours, blocked):
        best = {}
        for x in map(adj, c):
            if x["fam"] not in ("nfl", "cfb") or x["market"] not in ok or x.get("point") is None: continue
            if x.get("inj_block") and not blocked: continue
            if parse(x["start"]) > NOW + dt.timedelta(hours=hours): continue
            k = (x["event_id"], x["market"])
            if k not in best or (x["books"], x["fair_p"]) > (best[k]["books"], best[k]["fair_p"]): best[k] = x  # the line most books agree on, then the better side
        return sorted(best.values(), key=lambda x: -x["fair_p"])[:5]
    note = None
    top = build(96, False)
    if len(top) < 5:
        top, note = build(96, True), "Not enough clean picks, so this includes a pick with an injury flag."
        if len(top) < 5: top, note = build(168, True), "Not enough games this weekend, so this reaches a few days further out. Skip any that aren't on your sheet."
    if len(top) < 5: note = f"Only {len(top)} games with lines right now. Check back after the next refresh."
    keep = ("id", "event_id", "event", "start", "market", "pick", "point", "fri_point", "tue_line", "fair_p", "books", "sport", "fam", "home", "away", "sport_name", "inj", "rest_note", "wx")
    out = []
    for x in top:
        sd = (ratings.SD if x["market"] == "spreads" else ratings.SDT)[x["fam"]]
        slack = (x["fair_p"] - 0.5) * sd * 2.5066   # points of line cushion: each point of line is worth about 1/(sd*2.5) of probability
        be = x["point"] - slack if x["market"] == "spreads" else x["point"] + slack if x["pick"] == "Over" else x["point"] - slack
        out.append(dict({k: x.get(k) for k in keep}, breakeven=None if x.get("tue_line") else round(be * 2) / 2, status="pending",
                        why=[w for w in x["why"] if not w.startswith(("Walk-away", "Best price"))]))
    return out, note

def save_boards(c, pulled):
    b = load("board.json", {})
    for f in pulled:
        b[f] = dict(pulled=NOW.isoformat(), items=sorted([x for x in c if x["fam"] == f], key=lambda x: -x["edge"])[:25])
    save("board.json", b)

# ---------- weekly slip (Tuesday): NFL, college football, golf ----------
def choose(c, L):
    c = [x for x in c if f"{x['sport']}|{x['market']}" not in L["blocked"] and not x.get("inj_block")]
    team = sorted([x for x in c if x["market"] != "outrights" and x["edge"] > 0.015 and x["fair_p"] >= 0.45], key=lambda x: -x["edge"])
    golf = sorted([x for x in c if x["market"] == "outrights" and x["edge"] > 0.005 and x["fair_p"] >= 0.03], key=lambda x: -x["edge"] / x["fair_p"])
    legs, seen = [], set()
    for x in sorted([t for t in team if t["fair_p"] >= 0.55], key=lambda x: -x["fair_p"] * (1 + x["edge"])):
        if x["event_id"] in seen: continue
        seen.add(x["event_id"]); legs.append(x)
        if len(legs) == 5: break
    parlay = None
    if len(legs) >= 2:
        p = d = 1
        for l in legs: p *= l["fair_p"]; d *= dec(l["price"])
        if p * d - 1 > 0.05:
            parlay = dict(legs=legs, hit_prob=round(p, 4), payout_per_1=round(d, 2), note="Assumes legs are independent.")
    used = {l["id"] for l in legs} if parlay else set()
    pool = [x for x in team if x["id"] not in used]
    n = 5 - (1 if parlay else 0)
    singles = (pool[:n - 1] + golf[:1]) if golf and n > 1 else pool[:n]
    board = []
    for f in ("nfl", "cfb", "golf"): board += sorted([x for x in c if x["fam"] == f], key=lambda x: -x["edge"])[:10]
    return singles, parlay, board

# ---------- daily slip: 2 bets, singles or parlays up to 3 legs, any switched-on sport ----------
def mk_bet(legs):
    hit = d = 1
    for l in legs: hit *= l["fair_p"]; d *= dec(l["price"])
    ev = hit * d - 1
    return dict(kind="parlay" if len(legs) > 1 else "single", legs=legs, hit_prob=round(hit, 4), payout_per_1=round(d, 2),
                ev=round(ev, 4), score=hit + 2 * ev)

def daily_slip(cands, L, wk_ids):
    bar = 0.58 + L.get("bar_bump", 0)
    cands = [dict(x, fair_p=0.5 + (x["fair_p"] - 0.5) * TRUST[x["fam"]]) if x.get("fam") in TRUST else x for x in cands]
    c = [x for x in cands if x["market"] != "outrights" and not x.get("inj_block") and x["price"] >= -200
         and f"{x['sport']}|{x['market']}" not in L["blocked"]]
    for x in c: x["ev"] = round(x["fair_p"] * dec(x["price"]) - 1, 4)
    sc = lambda x: x["fair_p"] + 2 * x["ev"]
    strong = sorted([x for x in c if x["fair_p"] >= bar and x["ev"] >= 0.015 and x.get("agree", 0) >= 1], key=lambda x: -sc(x))
    bets = [dict(mk_bet([x]), label="Pick") for x in strong[:8]]
    legs, seen = [], set()
    for x in strong:
        if x["event_id"] in seen: continue
        seen.add(x["event_id"]); legs.append(x)
        if len(legs) == 3: break
    for n in (3, 2):
        if len(legs) >= n:
            b = mk_bet(legs[:n])
            if b["hit_prob"] >= 0.40 and b["ev"] >= 0.03: bets.append(dict(b, label="Pick")); break
    bets.sort(key=lambda b: -b["score"])
    chosen, events = [], set()
    for b in bets:
        ev_ids = {l["event_id"] for l in b["legs"]}
        if ev_ids & events: continue
        chosen.append(b); events |= ev_ids
        if len(chosen) == 2: break
    if len(chosen) < 2:  # always give 2: fill with the best remaining as Leans
        used = {i for b in chosen for i in (l["id"] for l in b["legs"])}
        weak = sorted([x for x in c if x["id"] not in used and x["fair_p"] >= 0.5 and x["event_id"] not in events], key=lambda x: -x["ev"])  # best value first
        for x in weak:
            if x["event_id"] in events: continue
            chosen.append(dict(mk_bet([x]), label="Lean")); events.add(x["event_id"])
            if len(chosen) == 2: break
    picked = {l["id"] for b in chosen for l in b["legs"]}
    shadow = sorted([x for x in c if x["id"] not in picked and x["fair_p"] >= 0.5], key=lambda x: -sc(x))[:8]
    for i, b in enumerate(chosen):
        b.pop("score", None)
        ev_ = b["ev"]; ag_ = min(l.get("agree", 0) for l in b["legs"])
        b["conf"] = 1 if b["label"] == "Lean" else 3 if ag_ >= 2 and ev_ >= 0.04 else 2  # 1-3 confidence
        for l in b["legs"]:
            if l["id"] in wk_ids: l["why"] = l["why"] + ["Also on this week's slip."]
    note = None
    if not c: note = "No games from your switched-on sports in the next 24 hours, or nothing in range."
    elif len(chosen) < 2: note = "Not enough bets in range for a full slip today."
    elif all(b["label"] == "Lean" for b in chosen): note = "Weak slate: nothing cleared the confidence bar, so both are Leans. A Pick needs the odds to agree AND at least one more independent reason. Skipping is a fine choice."
    return chosen, shadow, note, bar

# ---------- grading (free, ESPN) ----------
def _hit(a, b): return bool(a) and bool(b) and (a in b or b in a)

def grade(h):
    for p in h:  # picks that earlier got a stand-in result because no score was found get another try
        if p.get("void") and p["status"] in ("push", "ungraded") and (NOW - parse(p["start"])).total_seconds() < 24 * 3600 * 13:
            p["status"] = "pending"; p["void"] = False; p.pop("tag", None)
    for p in h:
        if p["status"] != "pending": continue
        age = (NOW - parse(p["start"])).total_seconds() / 3600
        if p["market"] == "outrights" or p.get("fam") == "tennis":  # not graded automatically
            if age > (24 * 6 if p["market"] == "outrights" else 48): p["status"] = "ungraded"
            continue
        if p["sport"] not in SCHED or age < 2: continue
        fl = finals(p["sport"]); DIAG["finals"][p["sport"]] = len(fl)
        for f in fl:
            if not (_hit(f["home"], norm(p.get("home") or "")) and _hit(f["away"], norm(p.get("away") or ""))): continue
            if f.get("void"): p["status"] = "push"; p["void"] = True; p["tag"] = "game postponed or canceled, counted as a push"; break
            sc = {"home": f["hs"], "away": f["as_"]}
            if p["market"] == "totals":
                raw = sc["home"] + sc["away"] - p["point"]
                if abs(p.get("wx_shift", 0)) >= 1.5 and raw != 0: p["wx_agree"] = (raw < 0) == (p["wx_shift"] < 0)
                miss = raw if p["pick"] == "Over" else -raw
            else:
                mine, other = (sc["home"], sc["away"]) if _hit(norm(p["pick"]), f["home"]) else (sc["away"], sc["home"])
                miss = mine - other + (p["point"] or 0)
                if abs(p.get("rest_pts", 0)) >= .5 and miss != 0: p["rest_agree"] = (miss > 0) == (p["rest_pts"] > 0)
            p["status"] = "won" if miss > 0 else "push" if miss == 0 else "lost"; p["miss"] = round(miss, 1)
            if p["status"] == "lost": tag_loss(p, miss)
            break
        else:
            if age > 4: DIAG["unmatched"].append(f"{p.get('event')} ({p['sport']})")
            if age > 96: p["status"] = "ungraded"; p["void"] = True; p["tag"] = "no final score found, not counted"
    return h

def tag_loss(p, miss):
    m = abs(miss); close = CLOSE.get(p.get("fam"), 3)
    if p.get("move") == "against you":
        p["tag"] = "bad timing"; p["review"] = "The line moved against this pick after it was made, so news or money came in after the pick."
    elif m <= close:
        p["tag"] = "bad luck"; p["review"] = f"Lost by {m:g} against the number. The read held up; it fell the wrong way."
    else:
        p["tag"] = "bad read"
        if p.get("wx_agree") is False: why = "The weather call pointed the wrong way."
        elif p.get("inj"): why = f"An injury flag ({p['inj']}) may have mattered more than the model counted."
        elif p.get("rest_agree") is False: why = "The rest and travel edge did not show up."
        else: why = "Nothing flagged explains it. The model leaned on the market consensus, and the market was wrong."
        p["review"] = f"Missed by {m:g}. {why}"

# ---------- learning ----------
def learn_update(h, L):
    d = [p for p in h if p["status"] in ("won", "lost") and p["market"] != "outrights" and not p.get("dup")]
    won = lambda v: sum(p["status"] == "won" for p in v)
    exp = lambda v: sum(p["fair_p"] for p in v) / len(v)
    ag = [p for p in d if "wx_agree" in p]
    L["weather_weight"] = round(max(0, min(1, ((sum(p["wx_agree"] for p in ag) + 2) / (len(ag) + 4) - .5) * 4 + .4)), 2); L["weather_n"] = len(ag)
    ar = [p for p in d if "rest_agree" in p]
    L["rest_weight"] = round(max(0, min(1, ((sum(p["rest_agree"] for p in ar) + 2) / (len(ar) + 4) - .5) * 4 + .4)), 2); L["rest_n"] = len(ar)
    mv = [p for p in d if p.get("move") in ("toward you", "against you")]
    L["clv"] = dict(n=len(mv), toward=sum(p["move"] == "toward you" for p in mv))
    if len(d) >= 30: L["bias"] = round(won(d) / len(d) - exp(d), 4)
    dd = [p for p in d if p.get("slip") == "daily" and p.get("picked")][-12:]
    if len(dd) >= 8:  # raise the bar after a losing stretch, never lower it below the base to chase
        gap = won(dd) / len(dd) - exp(dd)
        L["bar_bump"] = 0.05 if gap < -.25 else 0.03 if gap < -.15 else 0.0 if gap > -.05 else L.get("bar_bump", 0)
    g = {}
    for p in d:
        for k in (p["sport_name"], p["market"], "weather-flagged" if abs(p.get("wx_shift", 0)) >= 1.5 else None,
                  "injury-flagged" if p.get("inj") else None, "rest/travel-flagged" if abs(p.get("rest_pts", 0)) >= .5 else None):
            if k: g.setdefault(k, []).append(p)
    L["report"] = [dict(label=k, n=len(v), hit=round(won(v) / len(v), 3), exp=round(exp(v), 3)) for k, v in g.items() if len(v) >= 5]
    b = {}
    for p in d: b.setdefault(f"{p['sport']}|{p['market']}", []).append(p)
    L["blocked"] = [k for k, v in b.items() if len(v) >= 15 and won(v) / len(v) - exp(v) < -.08]
    tags = {}
    for p in h:
        if p.get("tag") and p.get("picked", True): tags[p["tag"]] = tags.get(p["tag"], 0) + 1
    L["tags"] = tags
    cal = []
    for lo, hi in ((0, .5), (.5, .6), (.6, .7), (.7, 1.01)):
        v = [p for p in d if lo <= p["fair_p"] < hi]
        if len(v) >= 5: cal.append(dict(band=f"{lo:.0%}-{min(hi, 1):.0%}", n=len(v), hit=round(won(v) / len(v), 3), exp=round(exp(v), 3)))
    L["calibration"] = cal
    # plain-English weekly report
    ls = []
    if len(d) < 10: ls.append(f"Only {len(d)} graded bets so far. It needs about 30 before it changes any weights, so early results are mostly data-gathering.")
    else:
        ls.append(f"Overall {won(d)} of {len(d)} hit ({won(d) / len(d):.0%}); the model expected about {exp(d):.0%}.")
        gs = sorted(L["report"], key=lambda r: r["hit"] - r["exp"])
        if gs and gs[-1]["hit"] - gs[-1]["exp"] > .05: ls.append(f"Best so far: {gs[-1]['label']} ({gs[-1]['hit']:.0%} vs {gs[-1]['exp']:.0%} expected, {gs[-1]['n']} bets).")
        if gs and gs[0]["hit"] - gs[0]["exp"] < -.05: ls.append(f"Weakest: {gs[0]['label']} ({gs[0]['hit']:.0%} vs {gs[0]['exp']:.0%} expected, {gs[0]['n']} bets).")
        for c in cal:
            if c["n"] >= 8 and abs(c["hit"] - c["exp"]) > .12: ls.append(f"When it said {c['band']}, it hit {c['hit']:.0%} but expected {c['exp']:.0%}. Confidence is being corrected.")
        if tags: ls.append("Losses so far: " + ", ".join(f"{n} {t}" for t, n in tags.items()) + ".")
        if L.get("bar_bump"): ls.append(f"The daily confidence bar is raised by {L['bar_bump']:.0%} after a rough stretch. It will not be lowered to chase losses.")
    if L["weather_n"] >= 5: ls.append(f"Weather has pointed the right way {L['weather_n']} times so far; its weight is {L['weather_weight']}.")
    if L["clv"]["n"] >= 5: ls.append(f"The line moved toward the pick {L['clv']['toward']} of {L['clv']['n']} times. That's the best sign of a real edge.")
    L["learned"] = ls; L["learned_at"] = NOW.isoformat()
    return L

# ---------- weekly slip upkeep: scratches and line movement ----------
def scratch_reason(p):
    try:
        if p["market"] == "outrights":
            gw = golf_forecast(p["sport_name"], p["start"])
            if gw and p.get("gwx") and gw["sig"] != p["gwx"]["sig"]: return "Forecast shifted: " + gw["text"]
        elif p["sport"] in (KEYS["nfl"], KEYS["cfb"]):
            ev = dict(home_team=p["home"], away_team=p["away"], commence_time=p["start"])
            blk, _, note = inj_risk(ev, (p["market"], p["pick"], p["point"]), p["sport"])
            if blk and not p.get("inj_block"): return "New injury news: " + note
            w = forecast(p["sport"], ev) if p["market"] == "totals" else None
            if w and abs(w["shift"] - p.get("wx_shift", 0)) >= 1.5: return "Forecast changed: " + w["text"]
    except Exception as e: print("recheck fail", e)
    return None

def move(p):
    op, nw = p.get("open_point"), p.get("now_point")
    if p["market"] == "spreads" and op != nw: s = op - nw
    elif p["market"] == "totals" and op != nw: s = (nw - op) if p["pick"] == "Over" else (op - nw)
    else: s = imp(p["now_price"]) - imp(p["open_price"])
    return "toward you" if s > 1e-4 else "against you" if s < -1e-4 else "flat"

def refresh_lines(ps):
    by = {}
    for p in ps:
        if p["market"] != "outrights": by.setdefault(p["sport"], []).append(p)
    for sk, g in by.items():
        try: evs = get(f"/sports/{sk}/odds", fam=fam_of(sk), bookmakers="draftkings,fanduel", oddsFormat="american",
                       markets=",".join({p["market"] for p in g}), eventIds=",".join({p["event_id"] for p in g}))
        except Exception as e: print("line refresh failed", e); continue
        E = {e["id"]: e for e in evs}
        for p in g:
            for bk in E.get(p["event_id"], {}).get("bookmakers", []):
                for m in bk["markets"] if bk["title"] == p["book"] else []:
                    for o in m["outcomes"] if m["key"] == p["market"] else []:
                        if o["name"] == p["pick"]:
                            p["now_price"], p["now_point"] = o["price"], o.get("point"); p["move"] = move(p)

def refresh(cur, hist, S):
    byid = {p["id"]: p for p in hist}
    legs = (cur.get("parlay") or {}).get("legs", [])
    objs = [p for p in cur.get("singles", []) + legs if parse(p["start"]) > NOW]
    gone = {p["id"]: r for p in objs if (r := scratch_reason(p))}
    for i, r in gone.items():
        if i in byid: byid[i].update(status="scratched", scratch_reason=r)
    keep = [p for p in objs if p["id"] not in gone]
    if keep and can_pull(S): refresh_lines(keep)
    for p in keep:
        if p["id"] in byid: byid[p["id"]].update({k: p[k] for k in ("now_price", "now_point", "move") if k in p})
    cur["scratched"] = cur.get("scratched", []) + [dict(pick=label(p), reason=gone[p["id"]]) for p in objs if p["id"] in gone and p in cur.get("singles", [])]
    old = cur.get("singles", [])
    cur["singles"] = [p for p in old if p["id"] not in gone]
    taken = {p["id"] for p in cur["singles"]} | set(gone)
    for p in [x for x in old if x["id"] in gone]:  # backfill each scratched single from the board
        for c in sorted(cur.get("board", []), key=lambda x: -x["edge"]):
            if c["id"] in taken or c.get("inj_block") or parse(c["start"]) <= NOW: continue
            if (c["market"] == "outrights") != (p["market"] == "outrights"): continue
            if c["market"] != "outrights" and (c["fair_p"] < .45 or c["edge"] < .015 or c["event_id"] in {x["event_id"] for x in cur["singles"]}): continue
            if scratch_reason(c): continue
            c = dict(c, replaces=label(p)); cur["singles"].append(c); taken.add(c["id"])
            if c["id"] in byid: byid[c["id"]].update(picked=True, replaces=c["replaces"])
            break
    hit = [gone[l["id"]] for l in legs if l["id"] in gone]
    if hit: cur["parlay"] = None; cur["parlay_scratched"] = hit[0]
    return cur

def notify(msg):  # optional free phone push via ntfy.sh (no account)
    t = os.environ.get("NTFY_TOPIC")
    if t:
        try: requests.post(f"https://ntfy.sh/{t}", data=msg.encode(), timeout=15)
        except Exception: pass

# ---------- main ----------
def dedupe(hist):
    """If the daily slip was rebuilt for the same game, only the newest copy counts toward your record."""
    best = {}
    for h in hist:
        if h.get("slip") == "daily" and h.get("picked"):
            k = h["id"].split("|", 2)[-1]
            if k not in best or h.get("bet_id", "") > best[k].get("bet_id", ""): best[k] = h
    for h in hist:
        if h.get("slip") == "daily" and h.get("picked") and best.get(h["id"].split("|", 2)[-1]) is not h:
            h["picked"] = False; h["superseded"] = True
    return hist

def main():
    global BUD
    S = settings(); BUD = load("budget.json", {})
    sch = os.environ.get("SCHEDULE", "")
    morning = sch != "0 22 * * *"; evening = sch != "0 14 * * *"  # 14:00 UTC = 7am Mountain, 22:00 UTC = 3pm Mountain
    dflt = dict(weather_weight=.4, rest_weight=.4, bias=0, blocked=[], report=[], clv=dict(n=0, toward=0), bar_bump=0)
    hist = grade(dedupe(load("history.json", [])))
    L = learn_update(hist, {**dflt, **load("learn.json", {})})
    cur = load("picks.json", {}); daily = load("daily.json", {})
    active = None
    try: active = {fam_of(s["key"]) for s in get("/sports") if s["active"]} - {None}
    except Exception as e: print("sports list failed", e)
    enabled = {f for f, on in S["sports"].items() if on}
    if paused(S): print("paused: no odds pulls today")

    if morning:
        wk = enabled & {"nfl", "cfb", "golf"}
        changed = cur.get("fams") != sorted(wk)  # e.g. you just switched golf on
        tue = NOW.weekday() == 1 and cur.get("generated", "")[:10] != TODAY
        if wk and can_pull(S) and cur.get("checked") != TODAY and (tue or changed):
            cur["fams"] = sorted(wk); cur["checked"] = TODAY
            c, pulled, _ = candidates(L, S, wk, 192)
            if c:
                save_boards(c, pulled)
                snap = {}
                for x in c:  # Splash locks its lines on Tuesday, so remember Tuesday's consensus NFL/FBS spreads and totals
                    if x["fam"] in ("nfl", "cfb") and x["market"] in ("spreads", "totals") and x.get("point") is not None:
                        k = f"{x['event_id']}|{x['market']}|{x['pick']}"
                        if k not in snap or x["books"] > snap[k][1]: snap[k] = (x["point"], x["books"])
                save("tue_lines.json", dict(date=TODAY, lines={k: v[0] for k, v in snap.items()}))
                singles, parlay, board = choose(c, L)
                cur = dict(generated=NOW.isoformat(), singles=singles, parlay=parlay, board=board, scratched=[])
                known = {p["id"] for p in hist}; ids = {p["id"] for p in singles} | {l["id"] for l in (parlay or {}).get("legs", [])}
                new = {p["id"]: dict(p, slip="weekly", week=TODAY, picked=p["id"] in ids) for p in board + singles + (parlay or {}).get("legs", [])}
                hist += [v for k, v in new.items() if k not in known]
                notify("Weekly picks:\n" + "\n".join(f"{label(p)} - {p['event']} ({p['book']} {p['price']:+d})" for p in singles))
        elif cur.get("generated"):
            n = len(cur.get("scratched", [])); cur = refresh(cur, hist, S)
            if len(cur["scratched"]) > n: notify("Scratched: " + "; ".join(f"{x['pick']} ({x['reason']})" for x in cur["scratched"][n:]))

    if evening:
        fresh = daily.get("generated") and (NOW - parse(daily["generated"])).total_seconds() < 3 * 3600
        fams = enabled - {"golf"}  # golf is outrights only, so it lives on the weekly slip
        if fams and can_pull(S) and not fresh:
            c, pulled, skipped = candidates(L, S, fams, 30, capped=bool(sch), window=tomorrow_window()[:2])  # slip is for tomorrow; a manual run ignores the daily cap
            if not pulled and daily.get("bets") and daily.get("for_date") == tomorrow_window()[2].isoformat():  # nothing pulled: keep the slip we already have
                daily["note"] = "Today's credit allowance is used up, so this is the earlier slip. Picks for games that have started are marked."
            else:
                if pulled: save_boards(c, pulled)
                wk_ids = {l["id"] for l in cur.get("singles", []) + (cur.get("parlay") or {}).get("legs", [])}
                bets, shadow, note, bar = daily_slip(c, L, wk_ids)
                for h in hist:  # a rebuilt slip replaces any earlier one from today
                    if h.get("slip") == "daily" and h["status"] == "pending" and (h.get("date") == TODAY or h.get("start", "")[:10] == tomorrow_window()[2].isoformat()): h["picked"] = False; h["superseded"] = True
                stamp = NOW.strftime("%Y%m%d%H%M"); known = {p["id"] for p in hist}
                for i, b in enumerate(bets):
                    for l in b["legs"]:
                        wk_dup = l["id"] in wk_ids
                        l["id"] = f"D|{stamp}|{l['id']}"
                        hist.append(dict(l, slip="daily", date=TODAY, picked=True, bet_id=f"{stamp}-{i}", bet_kind=b["kind"], bet_label=b["label"], dup=wk_dup))
                for x in shadow:
                    hist.append(dict(x, id=f"D|{stamp}|{x['id']}", slip="daily", date=TODAY, picked=False))
                if skipped:
                    cut = ", ".join(LABEL[f] for f in sorted(skipped, key=PRIORITY.index))
                    note = (note + " " if note else "") + f"Skipped {cut} today to protect your monthly credits."
                tw = tomorrow_window()[2]
                daily = dict(generated=NOW.isoformat(), date=TODAY, for_date=tw.isoformat(), for_label=tw.strftime("%A, %b %-d"), bets=bets, note=note, bar=round(bar, 3), sports=sorted(pulled))
                if bets: notify("Daily slip:\n" + "\n".join(f"{b['label']}: " + " + ".join(label(l) for l in b["legs"]) for b in bets))
        elif paused(S): daily["note"] = "Paused. No new daily picks until you turn it back on in Options."

    # ---- pick'ems (Splash): top 5 for the slate. Own files, never mixed into the daily/weekly learning ----
    pk = load("pickem.json", {}); pkh = grade(load("pickem_history.json", []))
    age = (NOW - parse(pk["generated"])).total_seconds() / 3600 if pk.get("generated") else 1e9
    due = (not sch and age > 2) or (bool(sch) and morning and NOW.weekday() == 4 and age > 12) or age > 1e8  # Friday 7 AM Mountain run, before the Saturday 10 AM lock
    if due and not paused(S) and can_pull(S):
        try:
            c, pulled, _ = candidates(L, S, {"nfl", "cfb"}, 168, markets="spreads,totals")
            if pulled:
                top, note = pickem_picks(c, load("tue_lines.json", {}))
                pk = dict(generated=NOW.isoformat(), totals=pickem_totals_on(), picks=top, note=note)
                keep = {p["id"] for p in top}; known = {h["id"]: h for h in pkh}
                for h in pkh:
                    if h["status"] == "pending" and h["id"] not in keep: h["picked"] = False
                for p in top:
                    if p["id"] in known: known[p["id"]]["picked"] = True
                    else: pkh.append(dict(p, slip="pickem", picked=True, week=TODAY))
        except Exception as e: print("pickem failed", e)
    save("pickem.json", pk); save("pickem_history.json", pkh[-800:])

    cur["credits_left"] = CREDITS.get("remaining", BUD.get("left"))
    save("diag.json", dict(run=NOW.isoformat(), schedule=sch or "manual", finals=DIAG["finals"], unmatched=DIAG["unmatched"][:10], errors={k: v for k, v in FIN_ERR.items() if v}))
    save("picks.json", cur); save("daily.json", daily); save("history.json", hist[-6000:]); save("learn.json", L)
    write_budget(S, active)

if __name__ == "__main__":
    main()
