"""
mcl_reflect.py -- POST-SESSION REFLECTION + LEARNING loop over the trade journal.

Philosophy (settled, evidence-based -- see memory adaptive-trader-pivot):
  LEARNING = human-in-the-loop research on the JOURNAL, NOT online mutation of the
  live trigger. The validated MCL sweep edge is deterministic and stays fixed. This
  tool NEVER changes a live parameter. It reads the closed-trade journal, computes
  honest breakdowns, emits observations ONLY when the sample is big enough to mean
  something, optionally asks Claude for a narrative + backtestable hypotheses, and
  appends durable one-line lessons to a forever-growing ledger. Connor reads it and
  decides what (if anything) to BACKTEST. Nothing here auto-tunes the bot.

Works per-instrument OR across the whole portfolio (ALL). run_multi spawns one ALL
reflection + one per enabled instrument at each session close.

What it produces each run:
  1. Console reflection (summary + by instrument/session/direction/exit/regime/vwap/day).
  2. FAILURE ANALYSIS: winners vs losers -- which setups lose most, hold-time, and the
     entry rationale of representative losers (why taken, then why it failed).
  3. A dated markdown report -> shared/reports/reflections/reflect_<INSTR>_<date>.md
  4. Appends confirmed observations to shared/reports/reflections/LESSONS_<INSTR>.md
     (the accumulating memory -- "constantly and forever improving").
  5. Optional (--llm, needs ANTHROPIC_API_KEY): a Claude narrative + <=3 hypotheses.

Usage:  python mcl_reflect.py ALL            # portfolio reflection (all instruments)
        python mcl_reflect.py MCL            # one instrument
        python mcl_reflect.py MGC --llm      # one instrument + offline Claude narrative

ASCII only, os.path, heavy comments (Connor is learning).
"""
import os
import sys
import json
from datetime import datetime

import pytz

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_ROOT)

import config
from monitoring.performance import (
    get_all_closed_trades, compute_summary,
    compute_session_breakdown, compute_regime_breakdown, _trade_pnl,
)

EASTERN = pytz.timezone("America/New_York")

# Minimum trades in a bucket before we DARE call a pattern real. Small-sample
# breakdowns are noise; the whole point of the "win rate is a vanity metric"
# lesson is to not over-read a handful of trades. Observations below this N are
# reported as "watch" only, never as a lesson.
MIN_N_OBSERVE = 8


def _now_et():
    return datetime.now(pytz.utc).astimezone(EASTERN)


def _pnl_r(t):
    return float(t.get("pnl_r") or 0.0)


# ---------------------------------------------------------------------------
# EXTRA BREAKDOWNS (the reusable perf module lacks direction/exit/vwap/day)
# ---------------------------------------------------------------------------
def _bucket(trades, keyfn):
    """Group trades by keyfn -> {key: {n, wr, total_r, total_usd}}."""
    groups = {}
    for t in trades:
        groups.setdefault(keyfn(t), []).append(t)
    out = {}
    for k, grp in groups.items():
        wins   = sum(1 for t in grp if _trade_pnl(t) > 0)
        losses = sum(1 for t in grp if _trade_pnl(t) < 0)
        decided = wins + losses
        out[k] = {
            "n":        len(grp),
            "wr":       round(100.0 * wins / decided, 1) if decided else 0.0,
            "total_r":  round(sum(_pnl_r(t) for t in grp), 2),
            "total_usd": round(sum(_trade_pnl(t) for t in grp), 2),
        }
    return out


def _vwap_key(t):
    d = t.get("vwap_distance")
    if d is None:
        return "vwap_unknown"
    return "above_vwap" if float(d) > 0 else "below_vwap"


def _day_key(t):
    try:
        dt = datetime.strptime((t.get("entry_time") or "")[:10], "%Y-%m-%d")
        return dt.strftime("%a")
    except Exception:
        return "?"


def _print_bucket(title, bkdn):
    print("  %s" % title)
    if not bkdn:
        print("    (none)")
        return
    for k, v in sorted(bkdn.items(), key=lambda kv: kv[1]["total_r"], reverse=True):
        print("    %-14s n=%-3d wr=%-5s totalR=%-7s $%-9s"
              % (k, v["n"], v["wr"], v["total_r"], v["total_usd"]))


# ---------------------------------------------------------------------------
# OBSERVATION ENGINE (deterministic; emits only when sample is meaningful)
# ---------------------------------------------------------------------------
def _observations(trades, summ, by_dir, by_exit, by_sess, by_vwap):
    """Return (lessons, watches). lessons = high-confidence (N>=MIN_N_OBSERVE);
    watches = low-sample hints. Everything is framed as 'test in backtest', never
    'change the live bot'."""
    lessons, watches = [], []
    n = summ["total_trades"]
    if n == 0:
        return lessons, watches

    exp_r = round(summ["total_r"] / n, 3)
    exp_usd = round(summ["total_pnl_dollars"] / n, 2)
    base = "Expectancy %.3fR / $%.2f per trade over %d trades (PF %.2f, WR %.1f%%)." % (
        exp_r, exp_usd, n, summ["profit_factor"], summ["win_rate_pct"])
    (lessons if n >= MIN_N_OBSERVE else watches).append(base)

    # Direction skew: is one side carrying / bleeding?
    for side in ("LONG", "SHORT"):
        b = by_dir.get(side)
        if not b:
            continue
        line = "%s: %d trades, %.1fR total, WR %.1f%%." % (side, b["n"], b["total_r"], b["wr"])
        if b["n"] >= MIN_N_OBSERVE and b["total_r"] < 0:
            lessons.append("NET-NEGATIVE %s -> BACKTEST a %s-only filter. %s" % (side, side, line))
        elif b["n"] < MIN_N_OBSERVE:
            watches.append("[low n] " + line)

    # Exit mix: are we getting stopped more than the target lands? (TP label is dynamic:
    # TP_3R now, was TP_2R -- match any TP*/STOP* key so this survives exit changes.)
    tps   = sum(v.get("n", 0) for k, v in by_exit.items() if str(k).upper().startswith("TP"))
    stops = sum(v.get("n", 0) for k, v in by_exit.items() if str(k).upper().startswith("STOP"))
    flats = sum(v.get("n", 0) for k, v in by_exit.items() if "FLAT" in str(k).upper())
    if n >= MIN_N_OBSERVE:
        lessons.append("Exit mix: %d TP / %d STOP / %d FLAT-or-manual. TP:STOP = %s."
                       % (tps, stops, flats, ("%.2f" % (tps / stops)) if stops else "inf"))

    # Session skew
    if by_sess:
        best = max(by_sess.items(), key=lambda kv: kv[1]["total_r"])
        worst = min(by_sess.items(), key=lambda kv: kv[1]["total_r"])
        if best[0] != worst[0] and n >= MIN_N_OBSERVE:
            lessons.append("Best session by R: %s (%.1fR); worst: %s (%.1fR). BACKTEST session gating."
                           % (best[0], best[1]["total_r"], worst[0], worst[1]["total_r"]))

    # VWAP location
    for k in ("above_vwap", "below_vwap"):
        b = by_vwap.get(k)
        if b and b["n"] >= MIN_N_OBSERVE and b["total_r"] < 0:
            lessons.append("Entries %s are net %.1fR (n=%d) -> test a VWAP-side filter."
                           % (k, b["total_r"], b["n"]))

    # Drawdown / streak reality check
    if summ["max_consecutive_losses"] >= 4:
        (lessons if n >= MIN_N_OBSERVE else watches).append(
            "Max consecutive losses = %d -> confirm sizing survives this streak (DD > exits, per edge findings)."
            % summ["max_consecutive_losses"])

    return lessons, watches


# ---------------------------------------------------------------------------
# FAILURE ANALYSIS (why did losing trades fail?)
# ---------------------------------------------------------------------------
def _hold_minutes(t):
    try:
        e = datetime.strptime((t.get("entry_time") or "")[:19], "%Y-%m-%d %H:%M:%S")
        x = datetime.strptime((t.get("exit_time") or "")[:19], "%Y-%m-%d %H:%M:%S")
        return max(0.0, (x - e).total_seconds() / 60.0)
    except Exception:
        return None


def _failure_analysis(trades):
    """Compare losers vs winners across every dimension to find what fails, plus the
    entry rationale of representative losers. Returns (printable_lines, json_payload)."""
    winners = [t for t in trades if _trade_pnl(t) > 0]
    losers  = [t for t in trades if _trade_pnl(t) < 0]
    lines, payload = [], {"n_winners": len(winners), "n_losers": len(losers)}
    if not losers:
        return ["No losing trades yet -- nothing to diagnose."], payload

    dims = {
        "instrument": lambda t: (t.get("instrument") or "?").upper(),
        "direction":  lambda t: (t.get("direction") or "?").upper(),
        "session":    lambda t: t.get("session") or "?",
        "vwap_side":  _vwap_key,
        "regime":     lambda t: t.get("market_regime") or "?",
        "exit":       lambda t: t.get("exit_reason") or "?",
    }
    for dim, fn in dims.items():
        counts = {}
        for t in winners:
            counts.setdefault(fn(t), [0, 0])[0] += 1   # [wins, losses]
        for t in losers:
            counts.setdefault(fn(t), [0, 0])[1] += 1
        rows = [(k, w, l, 100.0 * l / (w + l)) for k, (w, l) in counts.items() if (w + l) >= MIN_N_OBSERVE]
        rows.sort(key=lambda r: -r[3])
        if rows:
            worst = rows[0]
            lines.append("by %-10s worst: %s lost %d/%d (%.0f%%)"
                         % (dim, worst[0], worst[2], worst[1] + worst[2], worst[3]))
            payload["loss_rate_by_%s" % dim] = {r[0]: round(r[3], 1) for r in rows}

    lh = [h for h in (_hold_minutes(t) for t in losers) if h is not None]
    wh = [h for h in (_hold_minutes(t) for t in winners) if h is not None]
    if lh and wh:
        aw, al = sum(wh) / len(wh), sum(lh) / len(lh)
        lines.append("avg hold: winners %.0fm vs losers %.0fm" % (aw, al))
        payload["avg_hold_min_winner"], payload["avg_hold_min_loser"] = round(aw, 1), round(al, 1)

    samples = []
    for t in losers[:6]:
        samples.append("%s %s %s @%.4f -> %s %.2fR | why-taken: %s"
                       % ((t.get("instrument") or "?"), (t.get("direction") or "?"),
                          (t.get("session") or "?"), float(t.get("entry_price") or 0),
                          (t.get("exit_reason") or "?"), _pnl_r(t), (t.get("ai_reasoning") or "")[:70]))
    payload["sample_loser_rationales"] = samples
    lines.append("sample losers (why-taken vs outcome):")
    lines.extend("   - " + s for s in samples)
    return lines, payload


# ---------------------------------------------------------------------------
# REPEATED MISTAKES (added 2026-07-30) -- "are we taking the same losing trade
# again and again?" Groups every closed trade by its full setup SIGNATURE
# (instrument|direction|session|vwap_side|regime) and flags signatures that have
# ONLY ever lost. Flagged signatures are written to avoid_list.json, which the
# live bot reads at entry time to print a SHADOW advisory (ai/lessons_gate.py) --
# the trade is still taken; we're measuring whether the lesson would have helped
# before ever letting it gate anything. Small-N signatures are marked
# 'shadow-watch' (could be noise); only N>=MIN_N_OBSERVE earns 'backtest-candidate'.
# ---------------------------------------------------------------------------
def _sig_of(t):
    """Full setup signature of a trade -- the 'same trade again' identity."""
    return "|".join([
        (t.get("instrument") or "?").upper(),
        (t.get("direction") or "?").upper(),
        t.get("session") or "?",
        _vwap_key(t),
        t.get("market_regime") or "?",
    ])


def _repeated_mistakes(trades):
    """Return (printable_lines, flagged_entries). Flag = >=2 losses, 0 wins on the
    exact same setup signature. Honest about sample size in the confidence field."""
    groups = {}
    for t in trades:
        groups.setdefault(_sig_of(t), []).append(t)
    lines, flagged = [], []
    for sig, grp in sorted(groups.items(), key=lambda kv: sum(_pnl_r(t) for t in kv[1])):
        wins   = sum(1 for t in grp if _trade_pnl(t) > 0)
        losses = sum(1 for t in grp if _trade_pnl(t) < 0)
        if losses >= 2 and wins == 0:
            entry = {
                "signature":  sig,
                "n":          len(grp),
                "wins":       wins,
                "losses":     losses,
                "total_r":    round(sum(_pnl_r(t) for t in grp), 2),
                "total_usd":  round(sum(_trade_pnl(t) for t in grp), 2),
                "last_loss":  max((t.get("exit_time") or "") for t in grp),
                "confidence": "backtest-candidate" if len(grp) >= MIN_N_OBSERVE else "shadow-watch",
            }
            flagged.append(entry)
            lines.append("%s : %d/%d losses, %.2fR ($%.2f) [%s]"
                         % (sig, losses, len(grp), entry["total_r"], entry["total_usd"],
                            entry["confidence"]))
    if not lines:
        lines.append("no signature has repeated losses without a single win yet")
    return lines, flagged


def _write_avoid_list(flagged):
    """Persist flagged signatures for the live shadow gate. Always writes (an empty
    list clears stale flags after the pattern stops losing)."""
    path = os.path.join(_reflect_dir(), "avoid_list.json")
    body = {
        "generated_at": _now_et().strftime("%Y-%m-%d %H:%M:%S"),
        "note": ("SHADOW ONLY. ai/lessons_gate.py prints an advisory when a live signal "
                 "matches one of these signatures; it NEVER blocks the trade. Promote a "
                 "signature to a real filter only after it survives a backtest."),
        "signatures": flagged,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(body, f, indent=2)
    return path


# ---------------------------------------------------------------------------
# ROSTER HEALTH (added 2026-07-17) -- the "adapt, don't follow blindly" engine.
# Applies the trailing-expectancy rule that (in backtest, with no look-ahead)
# benched decaying crude in 2026-01, six months before we caught it by hand.
# Compares each instrument's trailing live trades to its VALIDATED benchmark
# (benchmark_exp_r in instruments.py) and emits a concrete ACTION, so the
# reflection tells us what to add/remove instead of just describing the past.
# ---------------------------------------------------------------------------
TRAIL_DAYS   = 183   # trailing window (~6 months), same as the validated rotation rule
MIN_N_ROSTER = 10    # below this many live trades, live data can't overrule the backtest


def _roster_health(all_closed):
    """Return (printable_lines, payload) with a status + ACTION per instrument."""
    from instruments import INSTRUMENTS
    now = _now_et().replace(tzinfo=None)
    lines, payload = [], {}
    for name, spec in INSTRUMENTS.items():
        if not spec.get("enabled"):
            continue
        bench = spec.get("benchmark_exp_r")
        trades = []
        for t in all_closed:
            if (t.get("instrument") or "").upper() != name:
                continue
            try:
                et = datetime.strptime((t.get("entry_time") or "")[:19], "%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
            if (now - et).days <= TRAIL_DAYS:
                trades.append(t)
        n = len(trades)
        exp = (sum(_pnl_r(t) for t in trades) / n) if n else 0.0
        if n < MIN_N_ROSTER:
            status, action = "INSUFFICIENT SAMPLE", \
                "keep per config; trust the quarterly edge_decay backtest refresh, not these %d trades" % n
        elif exp < 0:
            status, action = "DEMOTE", \
                "trailing-%dd expectancy NEGATIVE (%.2fR/trade, n=%d) -> drop to 1-contract validation size" \
                % (TRAIL_DAYS, exp, n)
        elif bench is not None and exp < 0.5 * bench:
            status, action = "WATCH", \
                "trading at %.2fR vs %.2fR benchmark (n=%d) -> re-run edge_decay before scaling further" \
                % (exp, bench, n)
        else:
            status, action = "OK", "at/above benchmark -- keep current size"
        lines.append("%-4s [%s] n=%-3d exp=%+.2fR bench=%s -> %s"
                     % (name, status, n, exp, ("%.2fR" % bench) if bench is not None else "?", action))
        payload[name] = {"status": status, "n_6mo": n, "exp_r_6mo": round(exp, 3),
                         "benchmark_exp_r": bench, "action": action}
    return lines, payload


# ---------------------------------------------------------------------------
# OPTIONAL: Claude narrative (offline, human-in-loop; never touches the trigger)
# ---------------------------------------------------------------------------
def _llm_reflection(payload):
    """Ask Claude for a short reflection + <=3 BACKTESTABLE hypotheses. Returns text
    or a reason-string if unavailable. Mirrors the repo's existing anthropic pattern."""
    key = getattr(config, "ANTHROPIC_API_KEY", "") or os.getenv("ANTHROPIC_API_KEY", "")
    if not key:
        return "(--llm skipped: ANTHROPIC_API_KEY not set)"
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=key)
        system = (
            "You are a trading-journal analyst for a validated, DETERMINISTIC multi-instrument "
            "futures edge (ATR liquidity-sweep, wider-stop/3R exit, on crude/gold/copper/Dow "
            "micros). Ground rules: (1) The live trigger is fixed and evidence-validated; do NOT "
            "propose live auto-tuning or AI-on-the-trigger -- that was tested and rejected. "
            "(2) Win rate is a vanity metric here (~40% by design); weigh expectancy, sizing/"
            "drawdown, and SAMPLE SIZE. (3) Every suggestion is a hypothesis to TEST IN BACKTEST "
            "with a specific filter and how to falsify it. Be concise and honest about small samples."
        )
        user = (
            "Aggregated journal stats + a FAILURE ANALYSIS (winners vs losers) are below (JSON). "
            "Write: (a) 2-3 sentences on what the data does and does NOT support given sample size; "
            "(b) a FAILURE DIAGNOSIS -- what do the losing trades have in common (instrument, "
            "direction, session, vwap side, regime, hold time), and is any of it signal vs noise; "
            "(c) up to THREE backtestable hypotheses, each one line: "
            "'HYPOTHESIS: <change> | EXPECT: <effect> | TEST: <how>'. "
            "If the sample is too small to conclude, say so plainly.\n\n"
            + json.dumps(payload, indent=2, default=str)
        )
        resp = client.messages.create(
            model=getattr(config, "CLAUDE_MODEL", "claude-sonnet-4-6"),
            max_tokens=700,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return resp.content[0].text.strip()
    except Exception as e:
        return "(--llm failed: %s)" % str(e)


# ---------------------------------------------------------------------------
# REPORT + LEDGER PERSISTENCE
# ---------------------------------------------------------------------------
def _reflect_dir():
    d = os.path.join(config.BASE_DIR, "shared", "reports", "reflections")
    os.makedirs(d, exist_ok=True)
    return d


def _write_report(instr, body):
    path = os.path.join(_reflect_dir(), "reflect_%s_%s.md" % (instr, _now_et().strftime("%Y-%m-%d")))
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    return path


def _append_lessons(instr, lessons):
    """Append today's confirmed lessons to the forever-growing ledger. De-dupes exact
    lines already present so re-running the same day doesn't spam the file."""
    if not lessons:
        return None
    path = os.path.join(_reflect_dir(), "LESSONS_%s.md" % instr)
    existing = ""
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            existing = f.read()
    else:
        existing = "# %s LESSONS LEDGER (journal-derived; test before trusting)\n" % instr
    stamp = _now_et().strftime("%Y-%m-%d")
    new_lines = [l for l in lessons if l not in existing]
    if not new_lines:
        return path
    with open(path, "w", encoding="utf-8") as f:
        f.write(existing.rstrip() + "\n")
        for l in new_lines:
            f.write("- [%s] %s\n" % (stamp, l))
    return path


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------
def main():
    args = [a for a in sys.argv[1:]]
    use_llm = "--llm" in args
    instr = next((a.upper() for a in args if not a.startswith("--")), "MCL")

    all_closed = get_all_closed_trades(config.DB_PATH)
    if instr == "ALL":
        trades = all_closed                       # portfolio: every instrument
    else:
        trades = [t for t in all_closed if (t.get("instrument") or "").upper() == instr]

    hdr = "=" * 68
    print(hdr)
    print("  %s REFLECTION  --  %s" % (instr, _now_et().strftime("%Y-%m-%d %H:%M:%S ET")))
    print("  (reads the journal; NEVER changes the live trigger)")
    print(hdr)

    if not trades:
        print("\n  0 closed %s trades in the journal yet -- nothing to reflect on." % instr)
        print("  The loop is ready: it will produce a report the moment trades accrue.")
        _write_report(instr, "# %s reflection %s\n\nNo closed trades yet.\n"
                      % (instr, _now_et().strftime("%Y-%m-%d")))
        return

    summ    = compute_summary(trades)
    by_sess = compute_session_breakdown(trades)
    by_reg  = compute_regime_breakdown(trades)
    by_dir  = _bucket(trades, lambda t: (t.get("direction") or "?").upper())
    by_exit = _bucket(trades, lambda t: t.get("exit_reason") or "?")
    by_vwap = _bucket(trades, _vwap_key)
    by_day  = _bucket(trades, _day_key)

    # --- console ---
    print("\n  SUMMARY  (%d closed trades)" % summ["total_trades"])
    print("    win rate      : %.1f%% (%dW / %dL / %dBE)"
          % (summ["win_rate_pct"], summ["wins"], summ["losses"], summ["breakevens"]))
    print("    profit factor : %.2f" % summ["profit_factor"])
    print("    total         : %.2fR   $%.2f" % (summ["total_r"], summ["total_pnl_dollars"]))
    print("    expectancy    : %.3fR / $%.2f per trade"
          % (summ["total_r"] / summ["total_trades"], summ["total_pnl_dollars"] / summ["total_trades"]))
    print("    avg win/loss  : +%.2fR / %.2fR   max consec losses: %d"
          % (summ["avg_win_r"], summ["avg_loss_r"], summ["max_consecutive_losses"]))
    print()
    if instr == "ALL":
        _print_bucket("BY INSTRUMENT", _bucket(trades, lambda t: (t.get("instrument") or "?").upper()))
    _print_bucket("BY DIRECTION", by_dir)
    _print_bucket("BY EXIT REASON", by_exit)
    _print_bucket("BY SESSION", {k: {"n": v["trades"], "wr": v["win_rate"],
                                      "total_r": v["total_r"], "total_usd": v["total_pnl"]}
                                 for k, v in by_sess.items()})
    _print_bucket("BY VWAP SIDE", by_vwap)
    _print_bucket("BY DAY OF WEEK", by_day)
    _print_bucket("BY H4 REGIME", {k: {"n": v["trades"], "wr": v["win_rate"],
                                        "total_r": 0.0, "total_usd": 0.0}
                                   for k, v in by_reg.items()})

    # --- failure analysis: why do losing trades fail? ---
    fail_lines, fail_payload = _failure_analysis(trades)
    print("\n  FAILURE ANALYSIS  (winners %d vs losers %d -- what loses, and why-taken):"
          % (fail_payload["n_winners"], fail_payload["n_losers"]))
    for fl in fail_lines:
        print("    %s" % fl)

    # --- repeated mistakes: the same losing trade, again and again? ---
    repeat_lines, repeat_flagged = _repeated_mistakes(trades)
    print("\n  REPEATED MISTAKES  (setup signatures that have ONLY lost -- shadow gate feed):")
    for rl in repeat_lines:
        print("    %s" % rl)
    avoid_path = None
    if instr == "ALL":
        # Portfolio scope owns the avoid list (one file, all instruments) so the
        # live shadow gate has a single source of truth.
        avoid_path = _write_avoid_list(repeat_flagged)
        print("    avoid list -> %s (%d flagged; SHADOW only, never blocks)"
              % (avoid_path, len(repeat_flagged)))

    # --- roster health (ALL mode only): the add/remove decision engine ---
    roster_lines, roster_payload = ([], {})
    if instr == "ALL":
        roster_lines, roster_payload = _roster_health(all_closed)
        print("\n  ROSTER HEALTH  (trailing %dd vs validated benchmark -- ACTIONS, not description):" % TRAIL_DAYS)
        for rl in roster_lines:
            print("    %s" % rl)

    lessons, watches = _observations(trades, summ, by_dir, by_exit, by_sess, by_vwap)
    print("\n  OBSERVATIONS  (confirmed, N>=%d -- test in backtest before trusting):" % MIN_N_OBSERVE)
    for l in lessons:
        print("    * %s" % l)
    if watches:
        print("\n  WATCH  (too few trades to conclude -- keep an eye):")
        for w in watches:
            print("    - %s" % w)

    # --- optional Claude narrative ---
    narrative = None
    if use_llm:
        print("\n  CLAUDE REFLECTION:")
        payload = {"scope": instr, "summary": summ, "by_direction": by_dir,
                   "by_exit": by_exit, "by_session": by_sess, "by_vwap": by_vwap,
                   "by_day": by_day, "by_regime": by_reg, "failure_analysis": fail_payload,
                   "repeated_mistakes": repeat_flagged,
                   "roster_health": roster_payload}
        narrative = _llm_reflection(payload)
        print("    " + narrative.replace("\n", "\n    "))

    # --- persist report + ledger ---
    lines = ["# %s reflection %s\n" % (instr, _now_et().strftime("%Y-%m-%d"))]
    lines.append("## Summary\n```\n%s\n```\n" % json.dumps(summ, indent=2))
    lines.append("## Failure analysis (winners vs losers)\n" + "".join("- %s\n" % f for f in fail_lines))
    lines.append("\n## Repeated mistakes (shadow-gate feed)\n" + "".join("- %s\n" % r for r in repeat_lines))
    if roster_lines:
        lines.append("\n## Roster health (trailing vs benchmark -- actions)\n"
                     + "".join("- %s\n" % r for r in roster_lines))
    lines.append("\n## Observations (confirmed)\n" + "".join("- %s\n" % l for l in lessons))
    if watches:
        lines.append("\n## Watch (low sample)\n" + "".join("- %s\n" % w for w in watches))
    if narrative:
        lines.append("\n## Claude reflection\n%s\n" % narrative)
    report_path = _write_report(instr, "\n".join(lines))
    ledger_path = _append_lessons(instr, lessons)

    print("\n  saved report : %s" % report_path)
    if ledger_path:
        print("  lessons ledger: %s" % ledger_path)
    print(hdr)


if __name__ == "__main__":
    main()
