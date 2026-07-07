"""
Orphaned-position fix -- ALGORITHM PROOF via faithful NT8 simulation.

WHAT THIS IS (and is not)
-------------------------
NinjaKingStrategy.cs runs only inside NinjaTrader 8 and cannot be executed here.
This file proves the *algorithm* of Fixes 1 and 2 by:
  1. Modelling NT8's order/position lifecycle
     (PENDING_SUBMIT -> WORKING -> FILLED | CANCELLED | REJECTED, plus a signed
      Position updated by fills and stop/limit triggering on price).
  2. Re-implementing the strategy's decision logic in BOTH forms:
       OLD  = the code as it was on 2026-07-06 (the bug)
       NEW  = the fixed code in NinjaKingStrategy.cs (Fixes 1 + 2)
     The NEW logic mirrors the C# method-for-method (cancel_order_safe,
     begin_managed_flatten, check_flatten_confirm, reconcile_position, ...).
  3. Replaying tonight's EXACT fill sequence and the guard scenarios.

The C# is a line-by-line translation of the NEW logic proven here. The user's
NT8 Sim101/Playback checklist is the separate, real-execution gate before live.

Run:  python tests/test_reconciliation_sim.py
"""

import sys

# ---------------------------------------------------------------------------
# NT8 ORDER/POSITION ENGINE (faithful minimal model)
# ---------------------------------------------------------------------------

BUY_SIDES  = {"BUY", "BUYTOCOVER"}
SELL_SIDES = {"SELL", "SELLSHORT"}

TERMINAL = {"FILLED", "CANCELLED", "REJECTED"}


class SimOrder:
    def __init__(self, oid, name, side, otype, qty, limit=0.0, stop=0.0, submit_t=0.0):
        self.oid       = oid
        self.name      = name          # NKEntry / NKStop / NKTP1 / NKFlatClose / NKGhostFlatten
        self.side      = side.upper()  # BUY / SELL / SELLSHORT / BUYTOCOVER
        self.otype     = otype         # MARKET / STOP / LIMIT
        self.qty       = qty
        self.limit     = limit
        self.stop      = stop
        self.submit_t  = submit_t
        self.state     = "PENDING"
        self.cancel_requested = False

    def __repr__(self):
        return "%s#%d[%s %s x%d %s]" % (self.name, self.oid, self.side, self.otype,
                                        self.qty, self.state)


class SimEngine:
    """
    Discrete NT8-like engine. Time is wall-clock seconds (float). A submitted
    non-market order becomes WORKING after `working_latency` seconds; a market
    order fills on the next step. This latency is the crux of the orphan bug:
    a bracket that is still PENDING when a cancel is issued is skipped by the OLD
    CancelOrderSafe (Working-only) and later goes live and fills.
    """

    def __init__(self, working_latency=2.0):
        self.orders = []
        self.pos_qty = 0            # signed: +long / -short
        self.pos_avg = 0.0
        self.working_latency = working_latency
        self._next_id = 1
        self.on_order_update = None  # callback(order, fill_price, filled_qty)
        self.on_execution    = None  # callback(order, price, qty, market_position_str)

    # -- position helpers (mirror NT8 Position.MarketPosition / Quantity) --
    @property
    def market_position(self):
        return "Long" if self.pos_qty > 0 else ("Short" if self.pos_qty < 0 else "Flat")

    @property
    def quantity(self):
        return abs(self.pos_qty)

    def submit(self, name, side, otype, qty, limit=0.0, stop=0.0, t=0.0):
        o = SimOrder(self._next_id, name, side, otype, qty, limit, stop, t)
        self._next_id += 1
        self.orders.append(o)
        return o

    def request_cancel(self, o):
        if o is not None and o.state not in TERMINAL:
            o.cancel_requested = True

    def _fill(self, o, fill_price):
        o.state = "FILLED"
        signed = o.qty if o.side in BUY_SIDES else -o.qty
        self.pos_qty += signed
        mkt_pos = "Long" if o.side in BUY_SIDES else "Short"
        if self.on_execution:
            self.on_execution(o, fill_price, o.qty, mkt_pos)
        if self.on_order_update:
            self.on_order_update(o, fill_price, o.qty)

    def step(self, t, price):
        """Advance the engine to time t at the given price. Processes cancels,
        promotions to WORKING, and fills -- in that order, deterministically."""
        for o in list(self.orders):
            if o.state in TERMINAL:
                continue
            # 1. Cancels take effect first (applies to PENDING and WORKING alike).
            if o.cancel_requested:
                o.state = "CANCELLED"
                if self.on_order_update:
                    self.on_order_update(o, 0.0, 0)
                continue
            # 2. Market orders fill immediately at the current price.
            if o.otype == "MARKET":
                self._fill(o, price)
                continue
            # 3. Promote to WORKING after latency.
            if o.state == "PENDING" and (t - o.submit_t) >= self.working_latency:
                o.state = "WORKING"
            # 4. Working stop/limit orders trigger on price.
            if o.state == "WORKING":
                if o.otype == "STOP":
                    hit = ((o.side in BUY_SIDES  and price >= o.stop) or
                           (o.side in SELL_SIDES and price <= o.stop))
                    if hit:
                        self._fill(o, o.stop)
                elif o.otype == "LIMIT":
                    hit = ((o.side in BUY_SIDES  and price <= o.limit) or
                           (o.side in SELL_SIDES and price >= o.limit))
                    if hit:
                        self._fill(o, o.limit)


# ---------------------------------------------------------------------------
# STRATEGY LOGIC -- mirrors NinjaKingStrategy.cs (OLD vs NEW selectable)
# ---------------------------------------------------------------------------

# Constants mirror the C# v13 values (seconds).
RECONCILE_INTERVAL_SECS   = 1.0
GHOST_CONFIRM_CHECKS      = 3
GHOST_CONFIRM_SECS        = 3.0
RECENT_ENTRY_GRACE_SECS   = 5.0
FLATTEN_CONFIRM_TIMEOUT   = 5.0
STARTUP_GRACE_SECS        = 10.0


class SimStrategy:
    def __init__(self, engine, fixed=True, realtime_start=-1000.0):
        self.e = engine
        self.fixed = fixed
        engine.on_order_update = self.on_order_update
        engine.on_execution    = self.on_execution

        # order handles
        self.entry_order = None
        self.stop_order  = None
        self.tp1_order   = None
        self.flat_close_order = None
        self.ghost_flatten_order = None

        # position/belief state
        self.in_position = False
        self.remaining = 0
        self.sig_direction = None
        self.flat_close_sent = False

        # v13 flattening + ghost bookkeeping
        self.flattening = False
        self.flatten_start_t = None
        self.last_reconcile_t = -1000.0
        self.ghost_first_seen_t = None
        self.ghost_consecutive = 0
        self.ghost_flatten_in_flight = False
        self.ghost_flatten_t = None
        self.last_fill_t = None
        self.realtime_start = realtime_start
        self.entry_submitted_t = None
        self.executed_signals = set()

        # flatten-request file (fresh) present?
        self.flatten_request_present = False

        self.now = 0.0

        # instrumentation
        self.reconcile_calls = 0
        self.ghost_events = []   # (label, mp, qty, t)
        self.log = []

    def _p(self, msg):
        self.log.append("[%6.2f] %s" % (self.now, msg))

    # ---- entry ----
    def execute_signal(self, sig_id, direction, qty):
        self.sig_direction = direction
        self.remaining = qty
        self.flat_close_sent = False
        side = "BUY" if direction == "LONG" else "SELLSHORT"
        self.entry_order = self.e.submit("NKEntry", side, "MARKET", qty, t=self.now)
        self.entry_submitted_t = self.now
        self.executed_signals.add(sig_id)
        self._p("entry submitted %s x%d" % (direction, qty))

    def place_brackets(self):
        # brackets close the position: for a SHORT they are BuyToCover
        exit_side = "SELL" if self.sig_direction == "LONG" else "BUYTOCOVER"
        self.stop_order = self.e.submit("NKStop", exit_side, "STOP",
                                        self.remaining, stop=self.sig_stop, t=self.now)
        self.tp1_order = self.e.submit("NKTP1", exit_side, "LIMIT",
                                       self.remaining, limit=self.sig_tp1, t=self.now)
        self._p("brackets placed stop@%.2f tp1@%.2f" % (self.sig_stop, self.sig_tp1))

    # ---- FIX 1: cancel in any non-terminal state (NEW) vs Working-only (OLD) ----
    def cancel_order_safe(self, o):
        if o is None:
            return
        if self.fixed:
            if o.state not in TERMINAL:
                self.e.request_cancel(o)
        else:
            if o.state == "WORKING":          # the bug: skips PENDING/ACCEPTED
                self.e.request_cancel(o)

    # ---- managed flatten ----
    def begin_managed_flatten(self, reason):
        if self.fixed:
            if self.flattening:
                return
            self.cancel_order_safe(self.stop_order)
            self.cancel_order_safe(self.tp1_order)
            exit_side = "SELL" if self.sig_direction == "LONG" else "BUYTOCOVER"
            qty = self.remaining if self.remaining > 0 else self.e.quantity
            if qty > 0:
                self.flat_close_order = self.e.submit("NKFlatClose", exit_side, "MARKET",
                                                      qty, t=self.now)
            self.flat_close_sent = True
            self.flattening = True
            self.flatten_start_t = self.now
            self._p("BeginManagedFlatten (%s) -- awaiting confirmed flat" % reason)
        else:
            # OLD: cancel (Working-only) then RESET synchronously -- assumes success.
            self.cancel_order_safe(self.stop_order)
            self.cancel_order_safe(self.tp1_order)
            exit_side = "SELL" if self.sig_direction == "LONG" else "BUYTOCOVER"
            self.flat_close_order = self.e.submit("NKFlatClose", exit_side, "MARKET",
                                                  self.remaining, t=self.now)
            self.flat_close_sent = True
            self.reset_position_state()   # <-- nulls refs, in_position=False (the bug)
            self._p("OLD flatten (%s) -- reset synchronously" % reason)

    def check_flatten_confirm(self):
        if not self.flattening:
            return
        self.cancel_order_safe(self.stop_order)
        self.cancel_order_safe(self.tp1_order)
        if self.e.market_position == "Flat":
            self._p("flatten confirmed FLAT -- reset")
            self.reset_position_state()
            return
        if (self.now - self.flatten_start_t) > FLATTEN_CONFIRM_TIMEOUT:
            qty = self.e.quantity
            exit_side = "SELL" if self.e.market_position == "Long" else "BUYTOCOVER"
            if qty > 0:
                self.flat_close_order = self.e.submit("NKFlatClose", exit_side, "MARKET",
                                                      qty, t=self.now)
            self._p("flatten NOT confirmed -- re-flatten residual %s x%d" %
                    (self.e.market_position, qty))
            self.flatten_start_t = self.now

    # ---- FIX 4 (fresh vs stale handled in Python unit test; here: fresh only) ----
    def check_flatten_request(self):
        if not self.flatten_request_present:
            return
        if not self.fixed and not self.in_position:
            return   # OLD only ran inside if(_inPosition)
        # consume
        self.flatten_request_present = False
        if self.fixed and (self.flat_close_sent or self.flattening):
            return
        if self.fixed and not self.in_position and self.e.market_position == "Flat":
            return
        self._p("fresh flatten request -> flatten")
        self.begin_managed_flatten("Python flatten_requested.txt")

    # ---- FIX 2: reconciliation (NEW only) ----
    def reconcile_position(self):
        self.reconcile_calls += 1
        if not self.fixed:
            return   # OLD had no reconciliation
        if (self.now - self.last_reconcile_t) < RECONCILE_INTERVAL_SECS:
            return
        self.last_reconcile_t = self.now
        if (self.now - self.realtime_start) < STARTUP_GRACE_SECS:
            return
        if self.ghost_flatten_in_flight and (self.now - self.ghost_flatten_t) > FLATTEN_CONFIRM_TIMEOUT:
            self._p("ghost flatten not confirmed -- re-arming")
            self.ghost_flatten_in_flight = False
            self.ghost_flatten_order = None

        nt8_flat = self.e.market_position == "Flat"
        recognized_flat = (not self.in_position) and (not self.flattening) and (self.entry_order is None)
        ghost = recognized_flat and (not nt8_flat)

        if not ghost:
            self.ghost_consecutive = 0
            self.ghost_first_seen_t = None
            return
        if self.ghost_flatten_in_flight:
            return
        # Guard B: recent entry / recent fill grace
        if self.entry_submitted_t is not None and (self.now - self.entry_submitted_t) < RECENT_ENTRY_GRACE_SECS:
            self.ghost_consecutive = 0; self.ghost_first_seen_t = None; return
        if self.last_fill_t is not None and (self.now - self.last_fill_t) < RECENT_ENTRY_GRACE_SECS:
            self.ghost_consecutive = 0; self.ghost_first_seen_t = None; return
        # Guard A: persistence
        if self.ghost_consecutive == 0:
            self.ghost_first_seen_t = self.now
        self.ghost_consecutive += 1
        persisted = self.now - self.ghost_first_seen_t
        if self.ghost_consecutive < GHOST_CONFIRM_CHECKS or persisted < GHOST_CONFIRM_SECS:
            self._p("ghost candidate %s x%d (%d/%d checks, %.1f/%.1fs)" % (
                self.e.market_position, self.e.quantity, self.ghost_consecutive,
                GHOST_CONFIRM_CHECKS, persisted, GHOST_CONFIRM_SECS))
            return
        label = "GHOST_ON_STARTUP" if len(self.executed_signals) == 0 else "GHOST_POSITION"
        self.ghost_flatten(label)

    def ghost_flatten(self, label):
        if self.ghost_flatten_in_flight:
            return
        mp = self.e.market_position
        qty = self.e.quantity
        if qty <= 0 or mp == "Flat":
            return
        exit_side = "SELL" if mp == "Long" else "BUYTOCOVER"
        self.ghost_flatten_in_flight = True
        self.ghost_flatten_t = self.now
        self.ghost_flatten_order = self.e.submit("NKGhostFlatten", exit_side, "MARKET",
                                                 qty, t=self.now)
        self.ghost_events.append((label, mp, qty, self.now))
        self._p("*** %s *** flatten %s x%d submitted" % (label, mp, qty))

    # ---- reset ----
    def reset_position_state(self):
        self.in_position = False
        self.entry_order = None
        self.stop_order = None
        self.tp1_order = None
        self.flat_close_order = None
        self.remaining = 0
        self.entry_submitted_t = None
        self.flattening = False
        self.flatten_start_t = None

    # ---- callbacks ----
    def on_execution(self, order, price, qty, market_position):
        self.last_fill_t = self.now   # Guard B input

    def on_order_update(self, order, fill_price, filled_qty):
        # ghost flatten lifecycle (before in_position guard)
        if self.ghost_flatten_order is not None and order is self.ghost_flatten_order:
            if order.state == "FILLED":
                self._p("*** GHOST FLATTEN COMPLETE *** x%d @ %.2f" % (filled_qty, fill_price))
                self.ghost_flatten_order = None
                self.ghost_flatten_in_flight = False
                self.ghost_consecutive = 0
                self.ghost_first_seen_t = None
            elif order.state in ("CANCELLED", "REJECTED"):
                self.ghost_flatten_order = None
                self.ghost_flatten_in_flight = False
            return

        # entry fill -> place brackets
        if self.entry_order is not None and order is self.entry_order and order.state == "FILLED":
            self.in_position = True
            self.entry_order = None
            self.place_brackets()
            return

        if not self.in_position:
            return

        if self.tp1_order is not None and order is self.tp1_order and order.state == "FILLED":
            self.cancel_order_safe(self.stop_order)
            if not self.flattening:
                self.reset_position_state()
            return
        if self.stop_order is not None and order is self.stop_order and order.state == "FILLED":
            self.cancel_order_safe(self.tp1_order)
            if not self.flattening:
                self.reset_position_state()
            return
        if self.flat_close_order is not None and order is self.flat_close_order and order.state == "FILLED":
            self.flat_close_order = None
            if not self.flattening:
                self.reset_position_state()
            return

    # ---- per-cycle driver (mirrors OnBarUpdate order) ----
    def on_bar(self, t, price):
        self.now = t
        self.reconcile_position()      # FIX 2: unconditional
        self.check_flatten_request()   # FIX 4: unconditional
        if self.flattening:
            self.check_flatten_confirm()
        # (ManagePosition 4:30 close omitted -- not relevant to these scenarios)


# ---------------------------------------------------------------------------
# SCENARIO DRIVER
# ---------------------------------------------------------------------------

def run_timeline(strat, engine, timeline):
    """timeline: list of (t, price, action_callable_or_None). Steps engine then
    the strategy's on_bar at each entry."""
    for t, price, action in timeline:
        if action:
            strat.now = t
            action()
        engine.step(t, price)
        strat.on_bar(t, price)


# Short #2's real parameters (from the NT8 log + trade journal 2026-07-06):
ENTRY_PX = 29856.50
STOP_PX  = 29864.33   # BuyToCover stop ABOVE entry (short)
TP1_PX   = 29836.96   # BuyToCover limit BELOW entry (short)


def _tonight_timeline(strat, engine):
    """Replay: enter short 5 -> flatten ~1s later while brackets are still
    non-Working -> price rises through the stop, then falls through the tp1."""
    def arrive_signal():
        strat.sig_stop = STOP_PX
        strat.sig_tp1  = TP1_PX
        strat.execute_signal("NK_SHORT2", "SHORT", 5)
    def set_flatten():
        strat.flatten_request_present = True

    tl = []
    tl.append((0.0, ENTRY_PX, arrive_signal))   # signal arrives
    tl.append((0.1, ENTRY_PX, None))             # entry market fills -> brackets submitted (PENDING)
    tl.append((1.0, 29855.25, set_flatten))      # ~1s later: flatten fires (brackets still PENDING)
    tl.append((1.1, 29855.25, None))             # flatten market fills -> short covered
    # price rises through the stop (>=29864.33), then falls through tp1
    # (<=29836.96), then trends up -- exactly tonight's path that filled BOTH
    # orphaned brackets (NKStop then NKTP1) into a 10-lot long.
    for i, px in enumerate([29858, 29862, 29865, 29860, 29850, 29840, 29835, 29850, 29900, 30029]):
        tl.append((3.0 + i * 1.0, float(px), None))
    # extra idle cycles so reconciliation has time to confirm+act
    for i in range(12):
        tl.append((14.0 + i * 1.0, 30029.0, None))
    run_timeline(strat, engine, tl)


def proof_1a_tonight_replay():
    print("=" * 78)
    print("PROOF 1a -- Tonight's exact replay: OLD reproduces the orphan; NEW is clean")
    print("=" * 78)

    # OLD (buggy): brackets PENDING when flatten cancels -> skipped -> orphan long 10
    eng_old = SimEngine(working_latency=2.0)
    old = SimStrategy(eng_old, fixed=False)
    _tonight_timeline(old, eng_old)
    print("OLD  final engine position: %s x%d | strategy believes in_position=%s" % (
        eng_old.market_position, eng_old.quantity, old.in_position))
    old_orphan = (eng_old.quantity == 10 and eng_old.market_position == "Long"
                  and not old.in_position)
    print("OLD  -> orphaned LONG 10 that the strategy does not recognize: %s" % old_orphan)

    # NEW (fixed): cancel hits PENDING brackets -> cancelled -> no orphan forms
    eng_new = SimEngine(working_latency=2.0)
    new = SimStrategy(eng_new, fixed=True)
    _tonight_timeline(new, eng_new)
    print("NEW  final engine position: %s x%d | strategy believes in_position=%s" % (
        eng_new.market_position, eng_new.quantity, new.in_position))
    new_clean = (eng_new.quantity == 0)
    print("NEW  -> brackets cancelled cleanly, no orphan, flat: %s" % new_clean)

    ok = old_orphan and new_clean
    print("RESULT: %s\n" % ("PASS" if ok else "FAIL"))
    if not ok:
        print("\n".join(new.log))
    return ok


def proof_1b_reconciliation_catch():
    print("=" * 78)
    print("PROOF 1b -- Orphan that already exists (tonight's post-flatten state):")
    print("            reconciliation auto-flattens it within N cycles")
    print("=" * 78)
    # Strategy believes flat, has already traded this session; NT8 holds long 10
    # (exactly the state at 06:36 tonight after the reset). No new orders from us.
    eng = SimEngine(working_latency=0.5)
    strat = SimStrategy(eng, fixed=True, realtime_start=0.0)
    strat.executed_signals.add("NK_EARLIER")     # traded earlier -> GHOST_POSITION (not startup)
    eng.pos_qty = 10                               # NT8 ground truth: long 10
    eng.pos_avg = 29850.72

    tl = [(STARTUP_GRACE_SECS + 0.5 + i * 1.0, 30000.0, None) for i in range(12)]
    run_timeline(strat, eng, tl)

    print("Final engine position: %s x%d" % (eng.market_position, eng.quantity))
    print("Ghost events: %s" % strat.ghost_events)
    caught = (eng.quantity == 0 and len(strat.ghost_events) == 1
              and strat.ghost_events[0][0] == "GHOST_POSITION")
    # detection latency
    if strat.ghost_events:
        _, _, _, t_fire = strat.ghost_events[0]
        print("Ghost detected+flattened at t=%.1fs (armed at %.1fs) -> %.1fs after arming"
              % (t_fire, STARTUP_GRACE_SECS, t_fire - STARTUP_GRACE_SECS))
    print("RESULT: %s\n" % ("PASS" if caught else "FAIL"))
    if not caught:
        print("\n".join(strat.log))
    return caught


def proof_2_guard_no_false_flatten():
    print("=" * 78)
    print("PROOF 2 -- Guard: a legit just-entered trade / timing blip is NOT flattened")
    print("=" * 78)
    # Model the worst case: NT8 shows a position (fill landed) a moment BEFORE the
    # strategy registers in_position. The mismatch must resolve WITHOUT a flatten.
    eng = SimEngine(working_latency=0.5)
    strat = SimStrategy(eng, fixed=True, realtime_start=0.0)
    strat.executed_signals.add("NK_LEGIT")

    # t=11.0: fill lands at NT8 (short 5). Strategy has NOT yet processed it:
    #         in_position False, entry_order None (transient desync), last_fill just now.
    def fill_lands():
        eng.pos_qty = -5
        strat.last_fill_t = strat.now     # a real fill just happened (Guard B)
    # t=13.0: strategy registers the position (blip resolves within ~2s < 3s confirm)
    def register_position():
        strat.in_position = True
        strat.remaining = 5
        strat.sig_direction = "SHORT"

    tl = []
    tl.append((11.0, 29850.0, fill_lands))
    tl.append((12.0, 29850.0, None))          # reconcile: candidate? grace blocks anyway
    tl.append((13.0, 29850.0, register_position))
    for i in range(6):
        tl.append((14.0 + i, 29850.0, None))  # steady managed state, no ghost
    run_timeline(strat, eng, tl)

    print("Ghost events (expect none): %s" % strat.ghost_events)
    print("Strategy in_position=%s, engine=%s x%d" % (
        strat.in_position, eng.market_position, eng.quantity))
    no_false = (len(strat.ghost_events) == 0 and eng.quantity == 5)
    print("RESULT: %s\n" % ("PASS" if no_false else "FAIL"))
    if not no_false:
        print("\n".join(strat.log))
    return no_false


def proof_2b_debounce_blip():
    print("=" * 78)
    print("PROOF 2b -- Guard A debounce: a mismatch that clears within the confirm")
    print("            window (no recent fill) still does NOT flatten")
    print("=" * 78)
    eng = SimEngine(working_latency=0.5)
    strat = SimStrategy(eng, fixed=True, realtime_start=0.0)
    strat.executed_signals.add("NK_BLIP")
    # A mismatch appears with NO recent fill (so only Guard A debounce protects it),
    # and resolves after 2s -- before the 3-check / 3.0s confirmation completes.
    def mismatch_on():
        eng.pos_qty = 5
    def mismatch_off():
        eng.pos_qty = 0
    tl = [
        (11.0, 30000.0, mismatch_on),
        (12.0, 30000.0, None),     # candidate 1
        (13.0, 30000.0, mismatch_off),  # resolves at 2s -> below 3s confirm
        (14.0, 30000.0, None),
        (15.0, 30000.0, None),
    ]
    run_timeline(strat, eng, tl)
    print("Ghost events (expect none): %s" % strat.ghost_events)
    ok = len(strat.ghost_events) == 0 and eng.quantity == 0
    print("RESULT: %s\n" % ("PASS" if ok else "FAIL"))
    if not ok:
        print("\n".join(strat.log))
    return ok


def proof_3_unconditional_and_startup():
    print("=" * 78)
    print("PROOF 3 -- Reconciliation runs UNCONDITIONALLY (bot never entered) and")
    print("            auto-flattens a pre-existing startup position (GHOST_ON_STARTUP)")
    print("=" * 78)
    eng = SimEngine(working_latency=0.5)
    strat = SimStrategy(eng, fixed=True, realtime_start=0.0)
    # Never traded this session (executed_signals empty). NT8 already holds long 10
    # from a prior process (the restart case). in_position is False throughout.
    eng.pos_qty = 10

    tl = [(STARTUP_GRACE_SECS + 0.5 + i * 1.0, 30000.0, None) for i in range(12)]
    run_timeline(strat, eng, tl)

    print("reconcile_position invoked on every cycle: %d calls / %d cycles"
          % (strat.reconcile_calls, len(tl)))
    print("in_position stayed False the whole time: %s" % (not strat.in_position))
    print("Ghost events: %s" % strat.ghost_events)
    ok = (eng.quantity == 0 and len(strat.ghost_events) == 1
          and strat.ghost_events[0][0] == "GHOST_ON_STARTUP"
          and strat.reconcile_calls == len(tl))
    print("RESULT: %s\n" % ("PASS" if ok else "FAIL"))
    if not ok:
        print("\n".join(strat.log))
    return ok


def proof_startup_grace_holds():
    print("=" * 78)
    print("PROOF 3b -- Startup grace: no flatten fires during the STARTUP_GRACE window")
    print("=" * 78)
    eng = SimEngine(working_latency=0.5)
    strat = SimStrategy(eng, fixed=True, realtime_start=0.0)
    eng.pos_qty = 10
    # Only step within the grace window (< STARTUP_GRACE_SECS): must NOT act yet.
    tl = [(1.0 + i * 1.0, 30000.0, None) for i in range(int(STARTUP_GRACE_SECS) - 1)]
    run_timeline(strat, eng, tl)
    held = len(strat.ghost_events) == 0 and eng.quantity == 10
    print("Within grace: ghost events=%s, engine still holds %d -> held=%s"
          % (strat.ghost_events, eng.quantity, held))
    print("RESULT: %s\n" % ("PASS" if held else "FAIL"))
    return held


def main():
    results = []
    results.append(("1a tonight replay (OLD orphans / NEW clean)", proof_1a_tonight_replay()))
    results.append(("1b reconciliation catches existing orphan",  proof_1b_reconciliation_catch()))
    results.append(("2  guard: no false flatten of legit entry",  proof_2_guard_no_false_flatten()))
    results.append(("2b guard A debounce clears blip",            proof_2b_debounce_blip()))
    results.append(("3  unconditional run + GHOST_ON_STARTUP",    proof_3_unconditional_and_startup()))
    results.append(("3b startup grace holds fire",                proof_startup_grace_holds()))

    print("=" * 78)
    print("SUMMARY")
    print("=" * 78)
    allok = True
    for name, ok in results:
        print("  [%s] %s" % ("PASS" if ok else "FAIL", name))
        allok = allok and ok
    print("=" * 78)
    print("ALL PROOFS PASS" if allok else "SOME PROOFS FAILED")
    return 0 if allok else 1


if __name__ == "__main__":
    sys.exit(main())
