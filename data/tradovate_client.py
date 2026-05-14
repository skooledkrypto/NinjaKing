"""
Tradovate API client for NinjaKing.
Handles REST auth, order placement, account data, and the market data WebSocket.

REST base:  https://demo.tradovate.com/v1  (demo/evaluation)
            https://live.tradovate.com/v1   (funded live)
MD WebSocket: wss://md.tradovate.com/v1/websocket
"""

import base64
import json
import logging
import threading
import time
import calendar
from datetime import datetime, date, timedelta, timezone

import requests
import pytz

log = logging.getLogger("ninjakng.tradovate_client")
EASTERN = pytz.timezone("America/New_York")

# REST base URLs -- note: tradovateapi.com, NOT tradovate.com
DEMO_REST_URL = "https://demo.tradovateapi.com/v1"
LIVE_REST_URL = "https://live.tradovateapi.com/v1"

# Market data WebSocket -- same URL for demo and live accounts
MD_WS_URL = "wss://md.tradovate.com/v1/websocket"

# Tradovate web app identity -- must match cid=1 registration
APP_ID      = "tradovate_trader(web)"
APP_VERSION = "3.260501.0"
DEVICE_ID   = "ninjakng-bot-001"  # unique device ID for this bot instance

# Heartbeat interval -- Tradovate requires a ping every 2.5 seconds or it drops the WS
WS_HEARTBEAT_INTERVAL = 2.5

# Re-authenticate this many seconds before the token expires
REAUTH_BUFFER_SECONDS = 300


def get_front_month_symbol(instrument="MNQ"):
    """
    Return the current front-month futures symbol.
    MNQ quarterly expiries: March (H), June (M), September (U), December (Z)
    Roll 5 calendar days before the 3rd Friday of the expiry month.
    Example call on 2026-05-03 returns 'MNQM6' (June 2026 contract).
    """
    today = date.today()
    quarterly_months = [3, 6, 9, 12]
    month_codes = {3: "H", 6: "M", 9: "U", 12: "Z"}

    def third_friday(year, month):
        # calendar.monthcalendar rows are [Mon..Sun]; index 4 is Friday
        cal = calendar.monthcalendar(year, month)
        fridays = [week[4] for week in cal if week[4] > 0]
        return date(year, month, fridays[2])  # 3rd Friday

    year = today.year
    for month in quarterly_months:
        expiry = third_friday(year, month)
        roll_date = expiry - timedelta(days=5)
        if today <= roll_date:
            year_code = str(year)[-1]
            return "%s%s%s" % (instrument, month_codes[month], year_code)

    # All this year's contracts have rolled -- start next year's March
    year_code = str(year + 1)[-1]
    return "%sH%s" % (instrument, year_code)


class _TradovateRateLimited(Exception):
    """Raised by _try_auth when Tradovate returns a rate-limit response.
    Signals authenticate() to stop all remaining attempts immediately."""
    def __init__(self, wait_minutes):
        self.wait_minutes = wait_minutes


class TradovateClient:
    """
    Core Tradovate API client.
    One instance handles: REST auth, order placement, account reads, and the MD WebSocket.
    """

    def __init__(self, username=None, password=None, account_id=None, env=None):
        """
        All args are optional -- defaults come from config / .env.
        username:   Tradovate login name
        password:   Tradovate password
        account_id: Account spec string -- e.g. MFFUEVBLDR591073001
        env:        "demo" for evaluation accounts, "live" for funded accounts
        """
        from config import (TRADOVATE_USERNAME, TRADOVATE_PASSWORD,
                            TRADOVATE_ACCOUNT_ID, TRADOVATE_ENV)
        self._username     = username   or TRADOVATE_USERNAME
        self._password     = password   or TRADOVATE_PASSWORD
        self._account_spec = account_id or TRADOVATE_ACCOUNT_ID
        self._env          = env        or TRADOVATE_ENV or "demo"

        self._base_url = DEMO_REST_URL if self._env == "demo" else LIVE_REST_URL

        # --- Authentication state ---
        self._access_token = None
        self._token_expiry = None
        self._reauth_timer = None

        # --- REST session reused across calls ---
        self._session = requests.Session()
        self._session.headers.update({"Content-Type": "application/json"})

        # --- WebSocket state ---
        self._ws = None
        self._ws_thread = None
        self._ws_connected = False
        self._ws_authorized = False
        self._ws_reconnect = True      # set False to stop the reconnect loop
        self._ws_auth_msg_id = None    # tracks the pending auth message ID

        # Thread-safe message ID counter for matching WS request/response pairs
        self._msg_id_lock = threading.Lock()
        self._msg_id_counter = 0

        # Pending WS requests: msg_id -> {"event": Event, "result": Any, "error": str|None}
        self._pending_lock = threading.Lock()
        self._pending_requests = {}

        # Active subscriptions: event name -> callback function
        self._subscriptions = {}

        self._heartbeat_timer = None

        log.info("TradovateClient created -- env=%s account=%s", env, account_id)

    # ------------------------------------------------------------------
    # AUTHENTICATION
    # ------------------------------------------------------------------

    def authenticate(self):
        """
        Authenticate against the Tradovate REST API.

        Priority order (stops at first success):
          1. enc=True cid=1  -- browser-style encryption, required for MFFU prop accounts
          2. cid=0 plain-text demo -- developer access, no encryption
          3. cid=0 plain-text live -- some prop accounts auth here
          4. TRADOVATE_TOKEN  -- static Bearer token (last resort, expires ~2h)

        All password methods schedule automatic re-auth 5 min before expiry.
        Method 4 also schedules re-auth so password auth is retried before it dies.
        Returns the access token string, or None on all failures.
        """
        from config import TRADOVATE_CID, TRADOVATE_DEVICE_ID, TRADOVATE_SEC, TRADOVATE_TOKEN

        demo_url = "%s/auth/accesstokenrequest" % DEMO_REST_URL
        live_url = "%s/auth/accesstokenrequest" % LIVE_REST_URL

        try:
            # --- Attempt 1: enc=True browser-style (required for MFFU prop accounts) ---
            if self._username and self._password and TRADOVATE_SEC:
                device_id = TRADOVATE_DEVICE_ID or DEVICE_ID
                data = self._try_auth(demo_url, {
                    "name":        self._username,
                    "password":    self._encrypt_password(self._password),
                    "enc":         True,
                    "appId":       APP_ID,
                    "appVersion":  APP_VERSION,
                    "deviceId":    device_id,
                    "cid":         int(TRADOVATE_CID or 1),
                    "sec":         TRADOVATE_SEC,
                    "environment": "demo",
                }, label="enc=True cid=1 demo")
                if data:
                    return self._finalize_auth(data)

            # --- Attempt 2: cid=0 plain-text against demo (developer access) ---
            if self._username and self._password:
                data = self._try_auth(demo_url, {
                    "name":        self._username,
                    "password":    self._password,
                    "appId":       "Sample App",
                    "appVersion":  "1.0",
                    "deviceId":    "ninjakng-device-001",
                    "cid":         0,
                    "sec":         "",
                }, label="cid=0 plain demo")
                if data:
                    return self._finalize_auth(data)

            # --- Attempt 3: cid=0 plain-text against live ---
            if self._username and self._password:
                data = self._try_auth(live_url, {
                    "name":        self._username,
                    "password":    self._password,
                    "appId":       "Sample App",
                    "appVersion":  "1.0",
                    "deviceId":    "ninjakng-device-001",
                    "cid":         0,
                    "sec":         "",
                }, label="cid=0 plain live")
                if data:
                    return self._finalize_auth(data)

        except _TradovateRateLimited as rl:
            log.warning(
                "Rate limited -- skipping remaining password auth methods. "
                "Falling back to static token. Retry in %d minutes.", rl.wait_minutes
            )

        # --- Attempt 3: static Bearer token (last resort) ---
        if TRADOVATE_TOKEN:
            log.warning(
                "API auth failed -- falling back to static TRADOVATE_TOKEN. "
                "Token expires ~2h. Will retry password auth before expiry."
            )
            self._access_token = TRADOVATE_TOKEN
            self._session.headers.update({"Authorization": "Bearer %s" % TRADOVATE_TOKEN})

            expiry = self._parse_token_expiry(TRADOVATE_TOKEN)
            if expiry:
                now = datetime.now(tz=timezone.utc)
                remaining = (expiry - now).total_seconds()
                delay = remaining - REAUTH_BUFFER_SECONDS
                if remaining <= 0:
                    log.error("Static TRADOVATE_TOKEN is EXPIRED -- auth will fail on next call")
                elif delay > 60:
                    self._schedule_reauth(delay)
                    log.info(
                        "Static token expires in %.0f min -- password re-auth scheduled in %.0fs",
                        remaining / 60, delay,
                    )
                else:
                    log.warning("Static token expires in %.0f minutes -- re-auth imminent", remaining / 60)
            else:
                log.info("Static token loaded (expiry unknown -- no auto-refresh scheduled)")

            self._fetch_account_id()
            return TRADOVATE_TOKEN

        log.error(
            "All auth methods failed. Set TRADOVATE_USERNAME + TRADOVATE_PASSWORD in .env "
            "or add TRADOVATE_TOKEN as a last-resort fallback."
        )
        return None

    def _encrypt_password(self, password):
        """
        Tradovate browser encryption: reverse the UTF-8 bytes, then base64-encode.
        Required for enc=True auth (MFFU prop accounts reject plain-text passwords).
        Verified against captured browser request: reversed bytes → base64 matches.
        """
        return base64.b64encode(password.encode("utf-8")[::-1]).decode("utf-8")

    def _try_auth(self, url, body, label):
        """
        POST one auth request. Returns full response dict on success (contains accessToken).
        Returns None on any failure so the caller can try the next method.
        """
        masked_body = dict(body)
        if "password" in masked_body:
            pw = str(masked_body["password"])
            masked_body["password"] = pw[:2] + "*" * (len(pw) - 2)
        log.debug("Auth [%s] POST %s body=%s", label, url, masked_body)

        try:
            resp = self._session.post(url, json=body, timeout=15)
            log.debug("Auth [%s] HTTP %d", label, resp.status_code)
            data = resp.json()
        except requests.RequestException as e:
            log.warning("Auth [%s] request failed: %s", label, str(e))
            return None

        if not data.get("accessToken"):
            log.debug("Auth [%s] full response: %s", label, data)
            if data.get("p-ticket") and "Rate limit" in str(data.get("p-message", "")):
                wait_mins = data.get("p-time", 60)
                log.error(
                    "Tradovate rate limit hit -- max 5 auth requests/hour. "
                    "Skipping remaining auth methods. Wait %d minutes.", wait_mins
                )
                raise _TradovateRateLimited(wait_mins)
            elif data.get("p-token"):
                log.error(
                    "Device approval required for auth [%s] -- "
                    "log into trader.tradovate.com and approve the device.", label
                )
            else:
                log.info("Auth [%s] rejected by Tradovate: %s", label, str(data)[:300])
            return None

        return data

    def _finalize_auth(self, data):
        """
        Store token from a successful auth response, schedule auto-refresh, fetch account ID.
        Returns the access token string.
        """
        token = data["accessToken"]
        self._access_token = token
        self._session.headers.update({"Authorization": "Bearer %s" % token})
        log.info("Token refreshed automatically")

        expiry_str = data.get("expirationTime")
        if expiry_str:
            try:
                expiry_dt = datetime.fromisoformat(expiry_str.replace("Z", "+00:00"))
                self._token_expiry = expiry_dt
                now_utc = datetime.now(tz=expiry_dt.tzinfo)
                delay = (expiry_dt - now_utc).total_seconds() - REAUTH_BUFFER_SECONDS
                if delay > 60:
                    self._schedule_reauth(delay)
                    log.info("Token expires at %s -- re-auth in %.0fs", expiry_str, delay)
            except Exception as e:
                log.warning("Could not parse token expiry '%s': %s", expiry_str, str(e))

        self._fetch_account_id()
        return token

    def _schedule_reauth(self, delay_seconds):
        """Schedule a background token refresh."""
        if self._reauth_timer:
            self._reauth_timer.cancel()
        self._reauth_timer = threading.Timer(delay_seconds, self._do_reauth)
        self._reauth_timer.daemon = True
        self._reauth_timer.start()

    def _do_reauth(self):
        """Execute the scheduled token refresh."""
        log.info("Scheduled token refresh running...")
        token = self.authenticate()
        # If WS is active, re-authorize with the new token
        if token and self._ws_connected:
            self._ws_authorize()

    def _fetch_account_id(self):
        """Get the numeric account ID -- needed for order API calls."""
        try:
            info = self.get_account_info()
            if info:
                self._account_id = info.get("id")
                log.info("Numeric account ID: %s", self._account_id)
        except Exception as e:
            log.warning("Could not fetch numeric account ID: %s", str(e))

    def _parse_token_expiry(self, token):
        """
        Extract expiry from a JWT Bearer token without verifying the signature.
        Returns a UTC-aware datetime, or None if the token isn't a parseable JWT.
        """
        try:
            parts = token.split('.')
            if len(parts) != 3:
                return None
            # JWT payload is base64url-encoded; pad to a multiple of 4
            padded = parts[1] + '=' * (4 - len(parts[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(padded))
            exp = claims.get('exp')
            if exp:
                return datetime.fromtimestamp(int(exp), tz=timezone.utc)
        except Exception:
            pass
        return None

    @property
    def access_token(self):
        return self._access_token

    def is_authenticated(self):
        """True if we hold a valid access token."""
        return bool(self._access_token)

    # ------------------------------------------------------------------
    # REST HELPERS
    # ------------------------------------------------------------------

    def _get(self, endpoint, params=None):
        """Authenticated GET. Returns parsed JSON or None."""
        if not self._access_token:
            log.error("Not authenticated -- call authenticate() first")
            return None
        url = "%s%s" % (self._base_url, endpoint)
        try:
            resp = self._session.get(url, params=params, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as e:
            log.error("GET %s failed: %s", endpoint, str(e))
            return None

    def _post(self, endpoint, body):
        """Authenticated POST. Returns parsed JSON or None."""
        if not self._access_token:
            log.error("Not authenticated -- call authenticate() first")
            return None
        url = "%s%s" % (self._base_url, endpoint)
        try:
            resp = self._session.post(url, json=body, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as e:
            log.error("POST %s failed: %s", endpoint, str(e))
            return None

    def _delete(self, endpoint):
        """Authenticated DELETE. Returns parsed JSON or None."""
        if not self._access_token:
            log.error("Not authenticated -- call authenticate() first")
            return None
        url = "%s%s" % (self._base_url, endpoint)
        try:
            resp = self._session.delete(url, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as e:
            log.error("DELETE %s failed: %s", endpoint, str(e))
            return None

    # ------------------------------------------------------------------
    # ACCOUNT AND POSITION QUERIES
    # ------------------------------------------------------------------

    def get_account_info(self):
        """
        Fetch account info from /account/list.
        Finds the account matching self._account_spec.
        Returns a single account dict, or None if not found.
        Fields include: id, name, userId, accountType, active, etc.
        """
        data = self._get("/account/list")
        if not data:
            return None

        # data is a list -- find our account by name (spec string)
        for acct in data:
            if acct.get("name") == self._account_spec:
                return acct

        # Fallback: match by numeric string ID
        for acct in data:
            if str(acct.get("id")) == self._account_spec:
                return acct

        log.warning("Account '%s' not found in list of %d accounts", self._account_spec, len(data))
        # Return first account so callers can still inspect balance
        return data[0] if data else None

    def get_cash_balance(self):
        """
        Fetch the current cash balance snapshot.
        Returns dict with cashBalance, realizedPnL, unrealizedPnL, etc.
        Returns None on failure.
        """
        if not self._account_id:
            self._fetch_account_id()
        if not self._account_id:
            return None

        return self._get(
            "/cashBalance/getcashbalancesnapshot",
            params={"accountId": self._account_id}
        )

    def get_positions(self):
        """
        Fetch all open positions for this account from /position/list.
        Returns list of position dicts (contractId, netPos, netPrice, openPnL, etc.).
        Returns empty list on failure or no positions.
        """
        data = self._get("/position/list")
        if not data:
            return []

        # Filter to only our account's positions
        account_positions = []
        for pos in data:
            if (pos.get("accountId") == self._account_id or
                    pos.get("accountSpec") == self._account_spec):
                if pos.get("netPos", 0) != 0:  # skip flat positions
                    account_positions.append(pos)

        return account_positions

    def get_contract_details(self, symbol):
        """
        Get contract details for a symbol like MNQM6.
        Returns dict with id (contractId), name, providerTickSize, etc.
        Returns None if not found.
        """
        return self._get("/contract/find", params={"name": symbol})

    # ------------------------------------------------------------------
    # ORDER PLACEMENT
    # ------------------------------------------------------------------

    def place_order(self, direction, contracts, order_type, price=None):
        """
        Place a single order via /order/placeorder.
        direction:  "BUY" or "SELL"
        contracts:  integer number of contracts
        order_type: "Market" or "Limit"
        price:      required when order_type is "Limit"
        Returns orderId string, or None on failure.
        """
        if not self._account_id:
            self._fetch_account_id()
        if not self._account_id:
            log.error("Cannot place order -- numeric account ID not available")
            return None

        symbol = get_front_month_symbol()
        body = {
            "accountSpec": self._account_spec,
            "accountId":   self._account_id,
            "action":      "Buy" if direction.upper() == "BUY" else "Sell",
            "symbol":      symbol,
            "orderQty":    contracts,
            "orderType":   order_type,
            "isAutomated": True,
        }
        if order_type == "Limit" and price is not None:
            body["price"] = price

        data = self._post("/order/placeorder", body)
        if not data:
            return None

        order_id = data.get("orderId") or data.get("id")
        log.info("Order placed: %s %s x%d type=%s -- orderId=%s",
                 direction, symbol, contracts, order_type, order_id)
        return str(order_id) if order_id else None

    def place_bracket_order(self, direction, contracts, stop_price):
        """
        Place a market order with a stop-loss bracket via /order/placeOSO.
        direction:   "BUY" or "SELL"
        contracts:   integer
        stop_price:  stop loss price level
        Returns orderId string, or None on failure.
        TPs are handled by trade_manager.py calling close_position_market().
        """
        if not self._account_id:
            self._fetch_account_id()
        if not self._account_id:
            log.error("Cannot place bracket order -- numeric account ID not available")
            return None

        symbol = get_front_month_symbol()
        exit_action = "Sell" if direction.upper() == "BUY" else "Buy"

        body = {
            "accountSpec": self._account_spec,
            "accountId":   self._account_id,
            "action":      "Buy" if direction.upper() == "BUY" else "Sell",
            "symbol":      symbol,
            "orderQty":    contracts,
            "orderType":   "Market",
            "isAutomated": True,
            "bracket1": {
                "action":    exit_action,
                "orderType": "Stop",
                "stopPrice": round(stop_price, 2),
                "orderQty":  contracts,
            }
        }

        data = self._post("/order/placeOSO", body)
        if not data:
            return None

        order_id = data.get("orderId") or data.get("id")
        log.info("Bracket order placed: %s %s x%d stop=%.2f -- orderId=%s",
                 direction, symbol, contracts, stop_price, order_id)
        return str(order_id) if order_id else None

    def cancel_order(self, order_id):
        """Cancel a pending order by its ID. Returns response dict or None."""
        data = self._delete("/order/cancelorder/%s" % order_id)
        if data:
            log.info("Order %s cancelled", order_id)
        return data

    def close_position_market(self, direction, contracts):
        """
        Close part or all of an open position with a market order.
        direction: direction of the CLOSING order (opposite of the open position)
        E.g. to close a LONG, pass direction="SELL"
        """
        return self.place_order(direction, contracts, "Market")

    # ------------------------------------------------------------------
    # WEBSOCKET -- MARKET DATA
    # ------------------------------------------------------------------

    def connect_websocket(self):
        """
        Start the market data WebSocket in a background daemon thread.
        The thread auto-reconnects if the connection drops.
        Returns True if the thread started OK.
        """
        try:
            import websocket as _websocket_lib  # noqa: F401 -- just to verify it's installed
        except ImportError:
            log.error("websocket-client not installed. Run: pip install websocket-client")
            return False

        if self._ws_thread and self._ws_thread.is_alive():
            return True  # already running

        self._ws_reconnect = True
        self._ws_thread = threading.Thread(target=self._ws_run_loop, name="tradovate-ws", daemon=True)
        self._ws_thread.start()
        log.info("WebSocket thread started")
        return True

    def _ws_run_loop(self):
        """Background thread: maintains the WebSocket connection with auto-reconnect."""
        import websocket

        while self._ws_reconnect:
            try:
                self._ws_connected = False
                self._ws_authorized = False

                log.info("Connecting to MD WebSocket: %s", MD_WS_URL)
                self._ws = websocket.WebSocketApp(
                    MD_WS_URL,
                    on_open=self._ws_on_open,
                    on_message=self._ws_on_message,
                    on_error=self._ws_on_error,
                    on_close=self._ws_on_close,
                )
                # run_forever blocks until disconnect; ping_interval=0 means we send our own heartbeat
                self._ws.run_forever(ping_interval=0)

            except Exception as e:
                log.error("WebSocket run error: %s", str(e))

            if self._ws_reconnect:
                log.info("WebSocket reconnecting in 5s...")
                time.sleep(5)

        log.info("WebSocket loop stopped")

    def _ws_on_open(self, ws):
        """TCP/WS connection established. Start heartbeat timer."""
        log.info("WebSocket TCP connection open")
        self._ws_connected = True
        self._start_heartbeat()
        # Note: SockJS 'o' frame (session open) arrives as a message, not here.
        # Authorization is sent from _ws_on_message when the 'o' frame arrives.

    def _ws_on_message(self, ws, message):
        """Handle all incoming WebSocket messages (SockJS framing protocol)."""
        try:
            if message == "o":
                # SockJS session open -- safe to authorize now
                log.debug("WS: SockJS session open")
                self._ws_authorize()
                return

            if message in ("h", "[]"):
                # Server heartbeat or our own heartbeat echo -- ignore
                return

            if message.startswith("a"):
                # SockJS data array -- strip 'a' prefix, parse JSON array of message strings
                items = json.loads(message[1:])
                for item in items:
                    try:
                        msg = json.loads(item)
                        self._dispatch_ws_message(msg)
                    except (json.JSONDecodeError, TypeError) as parse_err:
                        log.debug("WS item parse error: %s -- item: %s", str(parse_err), str(item)[:100])

            elif message.startswith("c"):
                # SockJS close frame
                log.info("WS: server sent close: %s", message[:80])

        except Exception as e:
            log.error("WS on_message exception: %s -- raw (first 200): %s", str(e), message[:200])

    def _dispatch_ws_message(self, msg):
        """
        Route a parsed WS message to the right handler.
        Response format:  {"s": status_code, "i": msg_id, "d": data}
        Event format:     {"e": event_name, "d": data}
        """
        msg_id     = msg.get("i")
        status     = msg.get("s", 200)
        data       = msg.get("d", {})
        event_name = msg.get("e")

        # Handle auth response specially so we can set the authorized flag
        if msg_id is not None and msg_id == self._ws_auth_msg_id:
            if status == 200:
                self._ws_authorized = True
                log.info("WebSocket authorized successfully")
            else:
                log.error("WebSocket authorization failed: status=%d data=%s", status, str(data)[:200])
            return

        # Resolve a pending synchronous request
        if msg_id is not None:
            with self._pending_lock:
                entry = self._pending_requests.get(msg_id)
            if entry:
                if status == 200:
                    entry["result"] = data
                    entry["error"]  = None
                else:
                    entry["result"] = None
                    entry["error"]  = "Tradovate status %d: %s" % (status, str(data)[:200])
                entry["event"].set()

        # Push subscription events to registered callbacks
        if event_name and event_name in self._subscriptions:
            try:
                self._subscriptions[event_name](data)
            except Exception as cb_err:
                log.error("Subscription callback error for '%s': %s", event_name, str(cb_err))

    def _ws_on_error(self, ws, error):
        log.error("WebSocket error: %s", str(error))

    def _ws_on_close(self, ws, close_status_code, close_msg):
        self._ws_connected = False
        self._ws_authorized = False
        self._stop_heartbeat()
        log.info("WebSocket closed (status=%s, msg=%s)", close_status_code, close_msg)

    def _ws_authorize(self):
        """Send an auth message on the WS. Non-blocking -- response handled in _dispatch."""
        if not self._access_token:
            log.warning("WS authorize called but no access token available")
            return
        msg_id = self._next_msg_id()
        self._ws_auth_msg_id = msg_id  # remember which ID is the auth response
        msg = "authorize\n%d\n%s" % (msg_id, json.dumps({"token": self._access_token}))
        self._ws_send_raw(json.dumps([msg]))
        log.debug("WS auth message sent (msg_id=%d)", msg_id)

    def _ws_send_raw(self, message):
        """Send a raw SockJS frame string."""
        if self._ws and self._ws_connected:
            try:
                self._ws.send(message)
            except Exception as e:
                log.error("WS send failed: %s", str(e))
        else:
            log.warning("WS send skipped -- not connected")

    def _next_msg_id(self):
        """Thread-safe incrementing message ID."""
        with self._msg_id_lock:
            self._msg_id_counter += 1
            return self._msg_id_counter

    def _ws_request(self, endpoint, body, timeout=20):
        """
        Send a WS request and block until the response arrives (or timeout).
        Returns the 'd' data dict from the response, or None on failure/timeout.
        """
        if not self._ws_connected or not self._ws_authorized:
            log.warning("WS not ready for request to '%s'", endpoint)
            return None

        msg_id = self._next_msg_id()
        event  = threading.Event()
        entry  = {"event": event, "result": None, "error": None}

        with self._pending_lock:
            self._pending_requests[msg_id] = entry

        try:
            msg = "%s\n%d\n%s" % (endpoint, msg_id, json.dumps(body))
            self._ws_send_raw(json.dumps([msg]))

            if event.wait(timeout):
                if entry["error"]:
                    log.error("WS request '%s' error: %s", endpoint, entry["error"])
                    return None
                return entry["result"]
            else:
                log.warning("WS request '%s' timed out after %ds", endpoint, timeout)
                return None
        finally:
            with self._pending_lock:
                self._pending_requests.pop(msg_id, None)

    def _start_heartbeat(self):
        """Begin sending periodic heartbeats to keep the WS alive."""
        self._send_heartbeat()

    def _send_heartbeat(self):
        """Send one heartbeat ping and schedule the next."""
        if not self._ws_reconnect:
            return
        if self._ws_connected and self._ws:
            try:
                self._ws.send("[]")
            except Exception:
                pass
        # Schedule next heartbeat
        self._heartbeat_timer = threading.Timer(WS_HEARTBEAT_INTERVAL, self._send_heartbeat)
        self._heartbeat_timer.daemon = True
        self._heartbeat_timer.start()

    def _stop_heartbeat(self):
        """Cancel the heartbeat timer."""
        if self._heartbeat_timer:
            self._heartbeat_timer.cancel()
            self._heartbeat_timer = None

    # ------------------------------------------------------------------
    # MARKET DATA (via WebSocket)
    # ------------------------------------------------------------------

    def get_bars(self, symbol, unit, unit_number, count=200):
        """
        Request historical OHLCV bars from the MD WebSocket.
        symbol:      e.g. "MNQM6"
        unit:        "Minute" (Tradovate uses Minute for all bar types)
        unit_number: bar size -- 5 for M5, 60 for H1, 240 for H4
        count:       number of bars to return
        Returns list of bar dicts (timestamp, open, high, low, close, upVolume, downVolume).
        Returns empty list if WS not ready or request fails.
        """
        if not self._ws_authorized:
            log.warning("WS not authorized -- cannot fetch bars for %s", symbol)
            return []

        body = {
            "symbol": symbol,
            "chartDescription": {
                "underlyingType":   "MinuteBar",
                "elementSize":      unit_number,
                "elementSizeUnit":  "UnderlyingUnits",
                "withHistogram":    False
            },
            "timeRange": {
                "asMuchAsElements": count
            }
        }

        result = self._ws_request("md/getChart", body, timeout=20)
        if not result:
            return []

        # Response data: {"charts": [{"id": N, "td": N, "bars": [...]}]}
        charts = result.get("charts", [])
        if not charts:
            log.warning("No chart data returned for %s", symbol)
            return []

        bars = charts[0].get("bars", [])
        log.info("Fetched %d bars for %s (%s%d)", len(bars), symbol, unit, unit_number)
        return bars

    def subscribe_to_quotes(self, symbol, callback):
        """
        Subscribe to real-time quote ticks for a symbol via the MD WebSocket.
        callback: function(data) called on each quote update
        Returns True on success, False on failure.
        """
        if not self._ws_authorized:
            log.warning("WS not authorized -- cannot subscribe to quotes for %s", symbol)
            return False

        # Register callback -- Tradovate sends "md/subscribeQuote" event frames
        self._subscriptions["md/subscribeQuote"] = callback

        body = {"symbol": symbol}
        result = self._ws_request("md/subscribeQuote", body, timeout=10)
        if result is not None:
            log.info("Subscribed to real-time quotes for %s", symbol)
            return True
        else:
            log.warning("Quote subscription for %s failed or timed out", symbol)
            return False

    def wait_for_ws_ready(self, timeout=15):
        """
        Block until the WebSocket is connected and authorized (or timeout).
        Returns True if ready, False if timed out.
        Useful at startup before making the first get_bars call.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._ws_authorized:
                return True
            time.sleep(0.2)
        log.warning("WebSocket not ready after %ds", timeout)
        return False

    # ------------------------------------------------------------------
    # CLEANUP
    # ------------------------------------------------------------------

    def disconnect(self):
        """Cleanly shut down the WebSocket and cancel all background timers."""
        self._ws_reconnect = False
        self._stop_heartbeat()
        if self._reauth_timer:
            self._reauth_timer.cancel()
        if self._ws:
            try:
                self._ws.close()
            except Exception:
                pass
        log.info("TradovateClient disconnected")
