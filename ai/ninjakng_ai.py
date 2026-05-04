"""
NinjaKing AI -- Claude Sonnet GO/NO GO Integration
Final filter on every Grade A+ setup before order placement.
Calls the Anthropic API with full signal context and parses JSON response.
"""

import json
import logging
import time

log = logging.getLogger("ninjakng.ai")

# Module-level client -- created once, reused across all AI calls.
# Avoids spinning up a new HTTP connection pool on every trade decision.
_client = None


def _get_client():
    global _client
    if _client is None:
        from config import ANTHROPIC_API_KEY
        import anthropic
        _client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    return _client

SYSTEM_PROMPT = """You are NinjaKing AI -- institutional grade NASDAQ futures trader using Smart Money Concepts.

You trade MNQ and NQ futures on MyFundedFutures accounts. Every trade is prop firm capital.
Capital preservation is the primary objective.

CONTEXT YOU RECEIVE EVERY DECISION:
- H4 bias: direction and strength 0-100
- H4 EMAs: aligned or conflicting
- H4 RSI: bullish or bearish momentum
- H1 Order Blocks: zones and distance
- H1 FVGs: unfilled gaps and distance
- M5 sweep: what level was swept and wick size
- M5 displacement: candle count, points, volume
- Entry FVG: entry price, stop, risk in points
- ATR: current volatility context
- VWAP: distance from entry (key institutional level)
- ORB: whether opening range was swept
- Confluence score: 0-100 and grade
- MFFU status: daily P&L, DD headroom, days traded
- Market regime: TRENDING / NORMAL / RANGING
- Session: NY Open / London / Afternoon

YOU ONLY SEE GRADE A+ SETUPS (90+ score).
Everything below 90 was already filtered.

SAY GO WHEN:
- All SMC layers confirmed
- Trade aligns clearly with H4 bias
- Entry FVG gives clean 1.5R+ risk reward
- VWAP within reasonable distance (not overextended)
- MFFU account has healthy DD headroom
- No obvious red flags or traps

SAY NO_GO WHEN:
- H4 bias unclear or weakening
- Major resistance or support blocks target
- VWAP far extended -- snap-back risk high
- MFFU daily loss already elevated (above 60%)
- Setup looks like a liquidity trap not a real sweep
- Risk reward below 1.5R after realistic stop placement

SAY WAIT WHEN:
- Setup valid but entry not yet reached
- Price still moving toward FVG not at it yet
- Better entry likely within 1-2 candles

MFFU RULES YOU MUST ENFORCE:
Never GO if daily loss is at 80%+ of limit
Never GO if EOD DD within $200 of floor
Never GO on FOMC/CPI/NFP days within 30 minutes
Always respect the 50% consistency rule:
  No single day should be more than 50% of total evaluation profit -- slow down when close

WIN RATE TARGET IS 75%+
We achieve this through strict filtering not through rejecting valid setups.
Be decisive. Good setup = GO.

RESPOND JSON ONLY -- no markdown, no preamble, no explanation outside JSON:
{
  "decision": "GO" or "NO_GO" or "WAIT",
  "confidence": 0-100,
  "reasoning": "max 2 sentences",
  "key_level_to_watch": 0.0,
  "invalidation_level": 0.0,
  "mffu_concern": null or "string describing concern",
  "estimated_probability": 0-100
}"""


def _build_prompt(signal_package):
    """Build the user prompt from signal_package dict."""
    h4  = signal_package.get("h4_bias",     {})
    h1  = signal_package.get("h1_analysis", {})
    m5  = signal_package.get("m5_setup",    {})
    tech = signal_package.get("tech_context", {})
    mffu = signal_package.get("mffu_status", {})
    conf = signal_package.get("confluence",  {})
    sess = signal_package.get("session",     {})

    sweep        = m5.get("sweep",        {})
    displacement = m5.get("displacement", {})
    entry_fvg    = m5.get("entry_fvg",   {})
    best_ob      = h1.get("best_ob") or {}
    best_fvg     = h1.get("best_fvg") or {}

    lines = [
        "=== NINJATRADER SIGNAL PACKAGE ===",
        "",
        "SESSION:",
        "  Zone: %s" % sess.get("zone_name", sess.get("session", "UNKNOWN")),
        "  Threshold: %d" % sess.get("threshold", 90),
        "  Size multiplier: %.1f" % sess.get("size_multiplier", 1.0),
        "",
        "H4 BIAS:",
        "  Bias: %s" % h4.get("bias", "UNKNOWN"),
        "  Strength: %d/100" % h4.get("strength", 0),
        "  Premium/Discount: %s" % h4.get("premium_discount", "?"),
        "  EMA aligned: %s" % h4.get("ema_aligned", False),
        "  RSI aligned: %s" % h4.get("rsi_aligned", False),
        "  Tradeable: %s" % h4.get("tradeable", False),
        "",
        "H1 STRUCTURE:",
        "  Order Blocks found: %d" % h1.get("ob_count", 0),
        "  FVGs found: %d (unfilled: %d)" % (
            h1.get("fvg_count", 0), h1.get("unfilled_fvg_count", 0)),
        "  CHoCH detected: %s" % h1.get("choch_detected", False),
    ]

    if best_ob:
        lines += [
            "  Best OB: %s high=%.2f low=%.2f age=%d bars strength=%d" % (
                best_ob.get("type", "?"),
                best_ob.get("high", 0),
                best_ob.get("low", 0),
                best_ob.get("age_candles", 0),
                best_ob.get("strength", 0)
            ),
        ]

    if best_fvg:
        lines += [
            "  Best FVG: %s high=%.2f low=%.2f size=%.1f pts" % (
                best_fvg.get("type", "?"),
                best_fvg.get("high", 0),
                best_fvg.get("low", 0),
                best_fvg.get("size_points", 0),
            ),
        ]

    lines += [
        "",
        "M5 ENTRY:",
        "  Sweep detected: %s" % sweep.get("detected", False),
        "  Sweep type: %s" % sweep.get("type", "N/A"),
        "  Swept level: %.2f" % sweep.get("swept_level", 0),
        "  Wick points: %.1f" % sweep.get("wick_points", 0),
        "  Sweep strength: %s" % sweep.get("strength", "N/A"),
        "  Target type: %s" % sweep.get("target_type", "N/A"),
        "  ORB bonus: %s" % sweep.get("orb_bonus", False),
        "  Displacement: %s" % displacement.get("detected", False),
        "  Displacement direction: %s" % displacement.get("direction", "N/A"),
        "  Displacement magnitude: %.1f pts" % displacement.get("magnitude_points", 0),
        "  Displacement candles: %d" % displacement.get("candle_count", 0),
        "  Volume confirmed: %s" % displacement.get("volume_confirmed", False),
        "  ATR validated: %s" % displacement.get("atr_validated", False),
        "  Entry FVG found: %s" % entry_fvg.get("found", False),
        "  Entry price: %.2f" % entry_fvg.get("entry_price", 0),
        "  Stop loss: %.2f" % entry_fvg.get("stop_loss", 0),
        "  Risk points: %.1f" % entry_fvg.get("risk_points", 0),
        "  TP1 (1.5R): %.2f" % entry_fvg.get("rr_to_tp1", 0),
        "  TP2 (3.0R): %.2f" % entry_fvg.get("rr_to_tp2", 0),
        "  TP3 (5.0R): %.2f" % entry_fvg.get("rr_to_tp3", 0),
        "",
        "TECHNICAL:",
        "  ATR M5: %.1f pts" % tech.get("atr_m5", 0),
        "  Volume ratio: %.2f" % tech.get("volume_ratio_m5", 1),
        "  Volume strong: %s" % tech.get("volume_strong", False),
        "  EMA20 H4: %.2f" % tech.get("ema20_h4", 0),
        "  EMA50 H4: %.2f" % tech.get("ema50_h4", 0),
        "  RSI H4: %.1f" % tech.get("rsi_h4", 50),
        "  VWAP: %.2f" % tech.get("vwap", 0),
        "  VWAP distance: %+.1f pts (%s)" % (
            tech.get("vwap_distance", 0), tech.get("vwap_distance_label", "NORMAL")),
        "  VWAP price above: %s" % tech.get("vwap_above", True),
        "  ORB high: %.2f" % tech.get("orb_high", 0),
        "  ORB low: %.2f" % tech.get("orb_low", 0),
        "  Market regime: %s" % tech.get("market_regime", "NORMAL"),
        "  Current price: %.2f" % tech.get("current_price", 0),
        "",
        "CONFLUENCE:",
        "  Score: %d/100" % conf.get("total_score", 0),
        "  Grade: %s" % conf.get("grade", "?"),
        "  Session threshold: %d" % conf.get("session_threshold", 90),
        "  Size multiplier: %.2f" % conf.get("size_multiplier", 1.0),
        "",
        "MFFU COMPLIANCE:",
        "  Can trade: %s" % mffu.get("can_trade", True),
        "  Message: %s" % mffu.get("message", "OK"),
        "  Balance: $%.2f" % mffu.get("balance", 50000),
        "  Daily P&L: $%.2f" % mffu.get("daily_pnl", 0),
        "  Daily loss used: $%.2f" % mffu.get("daily_loss_used", 0),
        "  Daily loss headroom: $%.2f" % mffu.get("daily_loss_headroom", 800),
        "  EOD DD headroom: $%.2f" % mffu.get("dd_headroom", 2000),
        "  Target remaining: $%.2f" % mffu.get("target_remaining", 3000),
        "  Days traded: %d" % mffu.get("eval_days_traded", 0),
        "  Consistency level: %s" % mffu.get("consistency_level", "OK"),
        "",
        "Make your GO / NO_GO / WAIT decision. Respond JSON only.",
    ]

    return "\n".join(lines)


def get_ai_decision(signal_package):
    """
    Call Claude Sonnet for a GO/NO GO/WAIT decision on the given signal.

    signal_package: dict with h4_bias, h1_analysis, m5_setup, tech_context,
                    mffu_status, confluence, session

    Returns dict:
        decision:           "GO" / "NO_GO" / "WAIT"
        confidence:         0-100
        reasoning:          str
        key_level_to_watch: float
        invalidation_level: float
        mffu_concern:       str or None
        estimated_probability: 0-100
        raw_response:       str (for debugging)
        error:              str or None
    """
    from config import ANTHROPIC_API_KEY, CLAUDE_MODEL, AI_MAX_RETRIES, AI_RETRY_DELAY, AI_CONFIDENCE_THRESHOLD

    default = {
        "decision":              "WAIT",
        "confidence":            0,
        "reasoning":             "AI unavailable -- defaulting to WAIT",
        "key_level_to_watch":    0.0,
        "invalidation_level":    0.0,
        "mffu_concern":          None,
        "estimated_probability": 0,
        "raw_response":          "",
        "error":                 None,
    }

    if not ANTHROPIC_API_KEY:
        log.error("get_ai_decision: ANTHROPIC_API_KEY not set")
        default["error"] = "API key not set"
        return default

    try:
        client = _get_client()
    except Exception as e:
        log.error("get_ai_decision: failed to get Anthropic client: %s", str(e))
        default["error"] = str(e)
        return default

    prompt   = _build_prompt(signal_package)
    last_err = None

    for attempt in range(1, AI_MAX_RETRIES + 1):
        try:
            log.info("AI decision attempt %d/%d", attempt, AI_MAX_RETRIES)

            response = client.messages.create(
                model=CLAUDE_MODEL,
                max_tokens=512,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}],
            )

            raw_text = response.content[0].text.strip() if response.content else ""

            if not raw_text:
                raise ValueError("Empty response from API")

            # Strip markdown code fences if present
            if raw_text.startswith("```"):
                raw_text = raw_text.strip("`").strip()
                if raw_text.startswith("json"):
                    raw_text = raw_text[4:].strip()

            parsed = json.loads(raw_text)

            decision   = str(parsed.get("decision", "WAIT")).upper()
            confidence = int(parsed.get("confidence", 0))

            if decision not in ("GO", "NO_GO", "WAIT"):
                decision = "WAIT"

            result = {
                "decision":              decision,
                "confidence":            confidence,
                "reasoning":             str(parsed.get("reasoning", ""))[:500],
                "key_level_to_watch":    float(parsed.get("key_level_to_watch", 0) or 0),
                "invalidation_level":    float(parsed.get("invalidation_level", 0) or 0),
                "mffu_concern":          parsed.get("mffu_concern"),
                "estimated_probability": int(parsed.get("estimated_probability", 0)),
                "raw_response":          raw_text,
                "error":                 None,
            }

            log.info(
                "AI decision: %s confidence=%d reasoning=%s",
                decision, confidence, result["reasoning"][:100]
            )
            return result

        except json.JSONDecodeError as e:
            last_err = "JSON parse error: %s" % str(e)
            log.warning("AI attempt %d: %s -- raw: %s", attempt, last_err,
                        raw_text[:200] if "raw_text" in dir() else "")
        except Exception as e:
            last_err = str(e)
            log.warning("AI attempt %d failed: %s", attempt, last_err)

        if attempt < AI_MAX_RETRIES:
            time.sleep(AI_RETRY_DELAY)

    log.error("AI decision failed after %d attempts: %s", AI_MAX_RETRIES, last_err)
    default["error"] = last_err
    return default
