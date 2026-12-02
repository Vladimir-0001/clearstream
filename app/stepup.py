"""Step-up re-authentication for destructive administrator actions (docs/SECURITY.md, CONTRACTS.md).

Administrators keep 90-day app and TV sessions on purpose: the owner administers from the iPhone app. So that a
lost or borrowed phone is not the whole house, the actions that cannot be undone also ask for the password, once
per ``RECENT_AUTH_SECONDS``: deleting an account, setting a member's password, removing a source, deleting a
finished download's files. A password sign-in counts for its first ten minutes; otherwise the client confirms it
with ``POST /api/auth/reauth`` and retries.

Use ``RecentAuthDep`` in place of ``AdminCsrfDep`` on such a route, or call ``require_recent_auth`` inside one
when only some requests are destructive (e.g. a delete that also removes files).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from app.deps import AdminCsrfDep, StateDep, session_token
from app.security import Session

RECENT_AUTH_SECONDS = 10 * 60
REAUTH_DETAIL = "Confirm your password to continue."


REAUTH_HEADER = "X-Reauth-Required"


class ReauthRequired(HTTPException):
    def __init__(self) -> None:
        # A plain-text detail keeps older clients readable; the header tells the web app to prompt and retry.
        super().__init__(status.HTTP_403_FORBIDDEN, REAUTH_DETAIL, headers={REAUTH_HEADER: "password"})


def require_recent_auth(request: Request, state: StateDep, session: Session) -> Session:
    """Refuse with 403 ``reauth`` unless this session's password was typed in the last ten minutes. Bearer
    sessions (TV apps) cannot show a password prompt, and must not be able to do these actions at all."""
    token, bearer = session_token(request, state.settings)
    if not state.settings.step_up_auth:  # CLEARSTREAM_STEP_UP_AUTH: off until the web prompt ships
        return session
    if bearer or not state.auth.password_checked_within(token, RECENT_AUTH_SECONDS):
        raise ReauthRequired
    return session


def _recent_admin(request: Request, state: StateDep, session: AdminCsrfDep) -> Session:
    return require_recent_auth(request, state, session)


RecentAuthDep = Annotated[Session, Depends(_recent_admin)]
