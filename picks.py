import os, json, datetime as dt, requests
from weather import forecast, sched, adv, golf_forecast, seed_prior
import injuries
K = os.environ["ODDS_API_KEY"]; B = "https://api.the-odds-api.com/v4"
PRE = ("americanfootball_nfl", "americanfootball_ncaaf", "basketball_ncaab", "golf_")
MINE = ("draftkings", "fanduel")
NOW = dt.datetime.now(dt.timezone.utc)
CREDITS = {}
PPT = {"americanfootball_nfl": 0.031, "americanfootball_ncaaf": 0.027, "basketball_ncaab": 0.036}  # prob change per total point

def get(path, **q):
    r = requests.get(B + path, params={"apiKey": K, **q}, timeout=30)
    r.raise_for_status()
    CREDITS["left"] = r.headers.get("x-requests-remaining")
    return r.json()

def imp(a): return 100 / (a + 100) if a > 0 else -a / (-a + 100)
def dec(a): return 1 + a / 100 if a > 0 else 1 + 100 / -a
HERE = os.path.dirname(os.path.abspath(__file__))
def load(f, d):
    try: return json.load(open(os.path.join(HERE, f)))
    except Exception: return d

def candidates(L):
    out = []
    for s in get("/sports"):
        if not (s["active"] and s["key"].startswith(PRE)): continue
        golf = s["key"].startswith("golf_")
        try:
            events = get(f"/sports/{s['key']}/odds", regions="us", oddsFormat="american",
                         markets="outrights" if golf else "h2h,spreads,totals")
        except Exception as e:
            print("skip", s["key"], e); continue
        for ev in events:
            start = dt.datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            if not (NOW < start < NOW + dt.timedelta(days=8)): continue
            probs, mine = {}, {}
            wx = None if golf else forecast(s["key"], ev)
            gw = golf_forecast(s["title"], ev["commence_time"]) if golf else None
            if golf and (not gw or gw["sig"][0] >= 3 or gw["sig"][1] == 2): continue  # no forecast or rough weather: skip golf
            adv_pts, rnote = (0, None) if golf else adv(sched(s["key"], ev))
            for bk in ev["bookmakers"]:
                for m in bk["markets"]:
                    tot = sum(imp(o["price"]) for o in m["outcomes"]) or 1
                    for o in m["outcomes"]:
                        key = (m["key"], o["name"], o.get("point"))
                        probs.setdefault(key, []).append(imp(o["price"]) / tot)  # de-vigged
                        if bk["key"] in MINE:
                            if key not in mine or o["price"] > mine[key][1]: mine[key] = (bk["title"], o["price"])
            for key, (book, price) in mine.items():
                p = probs[key]
                if len(p) < 3: continue
                fair = sum(p) / len(p) + max(-.04, min(.04, .5 * L["bias"]))  # self-calibration
                sh = wx["shift"] if wx else 0
                blk, pen, inj = inj_risk(ev, key, s["key"]) if s["key"] in ("americanfootball_nfl", "americanfootball_ncaaf") else (False, 0, None)
                if key[0] != "totals" or key[1] == "Over": fair -= pen
                rp = 0
                if key[0] in ("h2h", "spreads") and adv_pts:
                    rp = adv_pts if key[1] == ev["home_team"] else -adv_pts
                    fair += 0.03 * rp * L["rest_weight"]
                if s["key"] == "basketball_ncaab" and key[0] == "h2h":
                    sp = seed_prior(ev, key[1])
                    if sp: fair = 0.85 * fair + 0.15 * sp
                if gw and gw["sig"][0] >= 2: fair *= 0.93 if fair > 0.10 else 1.05  # windy: favorites less reliable
                if wx and key[0] == "totals":
                    d = PPT[s["key"]] * sh * L["weather_weight"]
                    fair += d if key[1] == "Over" else -d
                elif wx and key[0] == "spreads" and key[2] is not None:  # bad weather compresses margins: helps dogs
                    fair += (1 if key[2] > 0 else -1) * 0.0024 * abs(key[2]) * min(abs(sh) / 4, 1) * L["weather_weight"]
                if key[0] != "outrights": fair = max(.02, min(.98, fair))
                out.append(dict(id=f"{ev['id']}|{key[0]}|{key[1]}|{key[2]}", event_id=ev["id"], sport=s["key"],
                    sport_name=s["title"], event=ev.get("home_team") and f"{ev['away_team']} @ {ev['home_team']}" or s["title"],
                    start=ev["commence_time"], market=key[0], pick=key[1], point=key[2], book=book, price=price,
                    fair_p=round(fair, 4), edge=round(fair - imp(price), 4), books=len(p), wx=wx and wx["text"], wx_shift=round(sh, 2), status="pending",
                    home=ev.get("home_team"), away=ev.get("away_team"), open_price=price, open_point=key[2], now_price=price, now_point=key[2],
                    inj=inj, inj_block=blk, rest_pts=round(rp, 2), rest_note=rnote if rp else None, gwx=gw and dict(text=gw["text"], sig=gw["sig"])))
    return out

REC = ("americanfootball_nfl", "americanfootball_ncaaf")
def rec_ok(x): return x["sport"] in REC or x["sport"].startswith("golf_")  # basketball/baseball: own tabs only, never recommended
def fam(x): return "nfl" if x["sport"] == "americanfootball_nfl" else "cfb" if x["sport"] == "americanfootball_ncaaf" else "golf" if x["sport"].startswith("golf_") else "cbb"

def choose(c, L):
    c = [x for x in c if f"{x['sport']}|{x['market']}" not in L["blocked"] and not x.get("inj_block")]
    r = [x for x in c if rec_ok(x)]
    team = sorted([x for x in r if x["market"] != "outrights" and x["edge"] > 0.015 and x["fair_p"] >= 0.45], key=lambda x: -x["edge"])
    golf = sorted([x for x in r if x["market"] == "outrights" and x["edge"] > 0.005 and x["fair_p"] >= 0.03], key=lambda x: -x["edge"] / x["fair_p"])
    legs, seen = [], set()
    for x in sorted([t for t in team if t["fair_p"] >= 0.55], key=lambda x: -x["fair_p"] * (1 + x["edge"])):
        if x["event_id"] in seen: continue
        seen.add(x["event_id"]); legs.append(x)
        if len(legs) == 5: break
    parlay = None
    if len(legs) >= 2:
        p = d = 1
        for l in legs: p *= l["fair_p"]; d *= dec(l["price"])
        if p * d - 1 > 0.05:  # only if the combined price actually beats the combined odds
            parlay = dict(legs=legs, hit_prob=round(p, 4), payout_per_1=round(d, 2), note="Assumes legs are independent.")
    used = {l["id"] for l in legs} if parlay else set()
    pool = [x for x in team if x["id"] not in used]
    n = 5 - (1 if parlay else 0)  # the parlay counts as one of the five bets
    singles = (pool[:n - 1] + golf[:1]) if golf and n > 1 else pool[:n]
    board = []
    for f in ("nfl", "cfb", "golf", "cbb"): board += sorted([x for x in c if fam(x) == f], key=lambda x: -x["edge"])[:25]
    return singles, parlay, board

def grade(h):
    pend = [p for p in h if p["status"] == "pending" and p["market"] != "outrights"]
    for sk in {p["sport"] for p in pend}:
        try: scores = get(f"/sports/{sk}/scores", daysFrom=3)
        except Exception as e: print("score fail", sk, e); continue
        for s in scores:
            if not s.get("completed") or not s.get("scores"): continue
            sc = {x["name"]: float(x["score"]) for x in s["scores"]}
            for p in pend:
                if p["event_id"] != s["id"] or p["status"] != "pending": continue
                if p["market"] == "totals":
                    raw = sum(sc.values()) - p["point"]
                    if abs(p.get("wx_shift", 0)) >= 1.5 and raw != 0: p["wx_agree"] = (raw < 0) == (p["wx_shift"] < 0)
                    miss = raw if p["pick"] == "Over" else -raw
                else:
                    others = [v for k, v in sc.items() if k != p["pick"]]
                    if p["pick"] not in sc or not others: continue
                    miss = sc[p["pick"]] - others[0] + (p["point"] or 0)
                    if abs(p.get("rest_pts", 0)) >= .5 and miss != 0: p["rest_agree"] = (miss > 0) == (p["rest_pts"] > 0)
                p["status"] = "won" if miss > 0 else "push" if miss == 0 else "lost"
                if p["status"] == "lost":
                    p["review"] = (f"Close miss ({abs(miss):.1f}) - variance, not a model error." if abs(miss) <= 3
                                   else f"Missed by {abs(miss):.1f}. Check for injury or lineup news the market had priced in.") + (f" Forecast: {p['wx']}." if p.get("wx") else "")
    return h

def learn_update(h, L):
    d = [p for p in h if p["status"] in ("won", "lost") and p["market"] != "outrights"]
    won = lambda v: sum(p["status"] == "won" for p in v)
    exp = lambda v: sum(p["fair_p"] for p in v) / len(v)
    ag = [p for p in d if "wx_agree" in p]  # did the weather forecast point the right way on totals?
    rate = (sum(p["wx_agree"] for p in ag) + 2) / (len(ag) + 4)
    L["weather_weight"] = round(max(0, min(1, (rate - .5) * 4 + .4)), 2); L["weather_n"] = len(ag)
    ar = [p for p in d if "rest_agree" in p]  # did rest/travel point the right way?
    L["rest_weight"] = round(max(0, min(1, ((sum(p["rest_agree"] for p in ar) + 2) / (len(ar) + 4) - .5) * 4 + .4)), 2); L["rest_n"] = len(ar)
    mv = [p for p in d if p.get("move") in ("toward you", "against you")]  # line movement after the pick
    L["clv"] = dict(n=len(mv), toward=sum(p["move"] == "toward you" for p in mv))
    if len(d) >= 30: L["bias"] = round(won(d) / len(d) - exp(d), 4)
    g = {}
    for p in d:
        for k in (p["sport_name"], p["market"], "weather-flagged" if abs(p.get("wx_shift", 0)) >= 1.5 else None,
                  "injury-flagged" if p.get("inj") else None, "rest/travel-flagged" if abs(p.get("rest_pts", 0)) >= .5 else None):
            if k: g.setdefault(k, []).append(p)
    L["report"] = [dict(label=k, n=len(v), hit=round(won(v) / len(v), 3), exp=round(exp(v), 3)) for k, v in g.items() if len(v) >= 5]
    b = {}
    for p in d: b.setdefault(f"{p['sport']}|{p['market']}", []).append(p)
    L["blocked"] = [k for k, v in b.items() if len(v) >= 15 and won(v) / len(v) - exp(v) < -.08]  # pause what keeps missing
    return L

BAD = ("out", "doubtful", "questionable", "day-to-day")

def inj_risk(ev, key, sport="americanfootball_nfl"):
    """(avoid?, probability penalty, note). Any QB concern or 2+ shaky skill players = avoid."""
    if key[0] != "totals" and key[1] not in (ev["home_team"], ev["away_team"]): return False, 0, None
    teams = [ev["home_team"], ev["away_team"]] if key[0] == "totals" else [key[1]]
    blk, pen, notes = False, 0, []
    for t in teams:
        if sport == "americanfootball_ncaaf":  # no injury report: scan headlines for opt-outs, portal moves, suspensions
            hits = injuries.cfb(t)
            if any(q for _, q in hits) or len(hits) >= 2: blk = True
            pen += min(0.015 * len(hits), 0.045); notes += ["Headline watch: " + h for h, _ in hits[:1]]
            continue
        r = injuries.team(t)
        qb = [x for x in r if x[1] == "QB"]
        sk = [x for x in r if x[1] in ("RB", "WR", "TE") and x[2].lower() in ("questionable", "doubtful")]
        if qb: blk = True; notes.append(f"{qb[0][0]} {qb[0][2]}")
        if len(sk) >= 2: blk = True
        pen += min(0.012 * len(sk), 0.036); notes += [f"{x[0]} {x[2]}" for x in sk]
    return blk, pen, ", ".join(notes) or None

def scratch_reason(p):
    """Re-check a live pick. Any material change = scratch the whole bet."""
    try:
        if p["market"] == "outrights":
            gw = golf_forecast(p["sport_name"], p["start"])
            if gw and p.get("gwx") and gw["sig"] != p["gwx"]["sig"]: return "Forecast shifted: " + gw["text"]
        elif p["sport"] in ("americanfootball_nfl", "americanfootball_ncaaf"):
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
        try: evs = get(f"/sports/{sk}/odds", bookmakers="draftkings,fanduel", oddsFormat="american",
                       markets=",".join({p["market"] for p in g}), eventIds=",".join({p["event_id"] for p in g}))
        except Exception as e: print("line refresh failed", e); continue
        E = {e["id"]: e for e in evs}
        for p in g:
            for bk in E.get(p["event_id"], {}).get("bookmakers", []):
                for m in bk["markets"] if bk["title"] == p["book"] else []:
                    for o in m["outcomes"] if m["key"] == p["market"] else []:
                        if o["name"] == p["pick"]:
                            p["now_price"], p["now_point"] = o["price"], o.get("point"); p["move"] = move(p)

def refresh(cur, hist):
    byid = {p["id"]: p for p in hist}
    legs = (cur.get("parlay") or {}).get("legs", [])
    objs = [p for p in cur.get("singles", []) + legs if dt.datetime.fromisoformat(p["start"].replace("Z", "+00:00")) > NOW]
    gone = {p["id"]: r for p in objs if (r := scratch_reason(p))}
    for i, r in gone.items():
        if i in byid: byid[i].update(status="scratched", scratch_reason=r)
    keep = [p for p in objs if p["id"] not in gone]
    if keep and int(CREDITS.get("left") or 999) >= 60: refresh_lines(keep)
    for p in keep:
        if p["id"] in byid: byid[p["id"]].update({k: p[k] for k in ("now_price", "now_point", "move") if k in p})
    cur["scratched"] = cur.get("scratched", []) + [dict(pick=f"{p['pick']} {p['point'] or ''}".strip(), reason=gone[p["id"]]) for p in objs if p["id"] in gone and p in cur.get("singles", [])]
    old = cur.get("singles", [])
    cur["singles"] = [p for p in old if p["id"] not in gone]
    taken = {p["id"] for p in cur["singles"]} | set(gone)
    for p in [x for x in old if x["id"] in gone]:  # backfill each scratched single from the board
        for c in sorted(cur.get("board", []), key=lambda x: -x["edge"]):
            if c["id"] in taken or c.get("inj_block") or dt.datetime.fromisoformat(c["start"].replace("Z", "+00:00")) <= NOW: continue
            if (c["market"] == "outrights") != (p["market"] == "outrights"): continue
            if c["market"] != "outrights" and (c["fair_p"] < .45 or c["edge"] < .015 or c["event_id"] in {x["event_id"] for x in cur["singles"]}): continue
            if not rec_ok(c) or scratch_reason(c): continue
            c = dict(c, replaces=f"{p['pick']} {p['point'] or ''}".strip()); cur["singles"].append(c); taken.add(c["id"])
            if c["id"] in byid: byid[c["id"]].update(picked=True, replaces=c["replaces"])
            break
    hit = [gone[l["id"]] for l in legs if l["id"] in gone]
    if hit: cur["parlay"] = None; cur["parlay_scratched"] = hit[0]  # one bad leg scratches the whole parlay
    return cur

def notify(msg):  # optional free phone push via ntfy.sh (no account)
    t = os.environ.get("NTFY_TOPIC")
    if t:
        try: requests.post(f"https://ntfy.sh/{t}", data=msg.encode(), timeout=15)
        except Exception: pass

if __name__ == "__main__":
    dflt = dict(weather_weight=.4, rest_weight=.4, bias=0, blocked=[], report=[], clv=dict(n=0, toward=0))
    hist = grade(load("history.json", []))
    L = learn_update(hist, {**dflt, **load("learn.json", {})})
    cur = load("picks.json", {})
    if (NOW.weekday() == 1 and cur.get("generated", "")[:10] != NOW.strftime("%Y-%m-%d")) or not cur:  # Tuesday: new slate = opening lines
        singles, parlay, board = choose(candidates(L), L)
        cur = dict(generated=NOW.isoformat(), singles=singles, parlay=parlay, board=board, scratched=[])
        known = {p["id"] for p in hist}; ids = {p["id"] for p in singles}
        new = {p["id"]: dict(p, week=NOW.strftime("%Y-%m-%d"), picked=p["id"] in ids) for p in board + singles}
        hist += [v for k, v in new.items() if k not in known]  # whole board is tracked so the model has more to learn from
        notify("New picks:\n" + "\n".join(f"{p['pick']} {p['point'] or ''} - {p['event']} ({p['book']} {p['price']:+d})" for p in singles))
    else:
        n = len(cur.get("scratched", [])); cur = refresh(cur, hist)
        if len(cur["scratched"]) > n: notify("Scratched: " + "; ".join(f"{x['pick']} ({x['reason']})" for x in cur["scratched"][n:]))
    cur["credits_left"] = CREDITS.get("left")
    for f, o in (("picks", cur), ("history", hist), ("learn", L)): json.dump(o, open(os.path.join(HERE, f"{f}.json"), "w"), indent=1)
