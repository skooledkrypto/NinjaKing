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

What it produces each run:
  1. Console reflection (summary + session/direction/exit/regime/vwap/day breakdowns).
  2. A dated markdown report -> shared/reports/reflections/reflect_<INSTR>_<date>.md
  3. Appends confirmed observations to shared/reports/reflections/LESSONS_<INSTR>.md
     (the accumulating memory -- "constantly and forever improving").
  4. Optional (--llm, needs ANTHROPIC_API_KEY): a Claude narrative + <=3 hypotheses.

Usage:  python mcl_reflect.py               # reflect on MCL closed trades
        python mcl_reflect.py MNQ           # reflect on any instrument (history)
        python mcl_reflect.py MCL --llm      # add the offline Claude narrative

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

    # Exit mix: are we getting stopped more than the 2R target lands?
    stops = by_exit.get("STOP", {}).get("n", 0)
    tps   = by_exit.get("TP_2R", {}).get("n", 0)
    flats = by_exit.get("FLAT_CLOSE_OR_MANUAL", {}).get("n", 0)
    if n >= MIN_N_OBSERVE:
        lessons.append("Exit mix: %d TP_2R / %d STOP / %d FLAT-or-manual. TP:STOP = %s."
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
            "You are a trading-journal analyst for a SINGLE validated, DETERMINISTIC "
            "futures edge (an ATR-relative liquidity-sweep on MCL crude). Ground rules: "
            "(1) The live trigger is fixed and evidence-validated; do NOT propose live "
            "auto-tuning or AI-on-the-trigger -- that was tested and rejected. "
            "(2) Win rate is a vanity metric here; weigh expectancy, sizing/drawdown, and "
            "sample size. (3) Every suggestion must be framed as a hypothesis to TEST IN "
            "BACKTEST, with the specific filter/change and how to falsify it. Be concise "
            "and honest about small samples."
        )
        user = (
            "Here are aggregated journal stats (JSON). Write: (a) a 3-4 sentence honest "
            "reflection on what the data does and does NOT support given the sample size, "
            "then (b) up to THREE backtestable hypotheses, each one line: "
            "'HYPOTHESIS: <change> | EXPECT: <effect> | TEST: <how>'. "
            "If the sample is too small to conclude anything, say so plainly.\n\n"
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
        payload = {"instrument": instr, "summary": summ, "by_direction": by_dir,
                   "by_exit": by_exit, "by_session": by_sess, "by_vwap": by_vwap,
                   "by_day": by_day, "by_regime": by_reg}
        narrative = _llm_reflection(payload)
        print("    " + narrative.replace("\n", "\n    "))

    # --- persist report + ledger ---
    lines = ["# %s reflection %s\n" % (instr, _now_et().strftime("%Y-%m-%d"))]
    lines.append("## Summary\n```\n%s\n```\n" % json.dumps(summ, indent=2))
    lines.append("## Observations (confirmed)\n" + "".join("- %s\n" % l for l in lessons))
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
