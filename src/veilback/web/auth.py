"""Own Entra OIDC sign-in for the surveys web app (RULES W2): its own app registration (own client id/secret),
authorization-code + PKCE flow, self-contained: nothing is imported from the host application (W1)."""
import hmac
import secrets
import threading
import time

import msal

SIGN_IN_SCOPES = ["User.Read"]
_FLOW_TTL_SECONDS = 600
_MAX_FLOWS = 500


class SignInError(Exception):
    """The Entra exchange failed or returned no usable identity."""


def build_msal_app(client_id, tenant_id, client_secret):
    return msal.ConfidentialClientApplication(
        client_id, authority=f"https://login.microsoftonline.com/{tenant_id}", client_credential=client_secret,
    )


class FlowStash:
    """Server-side stash of the in-flight auth flow by `state` (the PKCE verifier never goes to the browser)."""

    def __init__(self, max_entries=_MAX_FLOWS):
        self._flows = {}  # insertion order = age order
        self._max = max_entries
        self._lock = threading.Lock()

    def put(self, flow, nonce):
        with self._lock:
            now = time.monotonic()
            self._flows = {s: v for s, v in self._flows.items() if now - v[2] < _FLOW_TTL_SECONDS}
            self._flows[flow["state"]] = (flow, nonce, now)
            while len(self._flows) > self._max:  # oldest out
                self._flows.pop(next(iter(self._flows)))

    def pop(self, state):
        with self._lock:
            item = self._flows.pop(state, None)
        if item is None or time.monotonic() - item[2] >= _FLOW_TTL_SECONDS:
            return None
        return item[0], item[1]


def pick_test_user(picked, directory_emails) -> str:
    """Test mode only: 'pick a test user'. Returns the lower-cased email when it is a person in
    the directory copy; anything else is refused. There is no Entra here, so web.py only wires this up when
    `Settings.test_mode` is set (which `load_settings` refuses on a prod-looking environment)."""
    email = str(picked or "").strip().lower()
    if email not in {e.lower() for e in directory_emails}:
        raise SignInError("not a test user")
    return email


def start_sign_in(msal_app, redirect_uri, stash):
    """Returns (auth_uri, nonce); the caller sets `nonce` as the pre-auth cookie."""
    flow = msal_app.initiate_auth_code_flow(SIGN_IN_SCOPES, redirect_uri=redirect_uri, prompt="select_account")
    nonce = secrets.token_urlsafe(24)
    stash.put(flow, nonce)
    return flow["auth_uri"], nonce


def complete_sign_in(msal_app, stash, query_params, nonce, tenant_id) -> str:
    """Returns the verified email (lower-cased) from the signature-validated ID token. `nonce` is the pre-auth
    cookie value the presenting browser sent; it must be the one issued when this `state` was started (604(a)).
    The token's `tid` must equal the configured tenant (604(b))."""
    popped = stash.pop(query_params.get("state", ""))
    if popped is None:
        raise SignInError("unknown or expired sign-in state")
    flow, expected = popped
    if not nonce or not hmac.compare_digest(str(nonce), expected):
        raise SignInError("sign-in was not started by this browser")
    result = msal_app.acquire_token_by_auth_code_flow(flow, dict(query_params))
    if "error" in result:
        raise SignInError(result["error"])
    claims = result.get("id_token_claims") or {}
    if str(claims.get("tid", "")).lower() != str(tenant_id).lower():
        raise SignInError("token is from another tenant")
    email = claims.get("email")
    if not email or not isinstance(email, str):
        raise SignInError("no email claim in the ID token")
    upn = claims.get("preferred_username")
    if upn and str(upn).lower() != email.lower():
        raise SignInError("email claim and preferred_username disagree")
    return email.lower()
