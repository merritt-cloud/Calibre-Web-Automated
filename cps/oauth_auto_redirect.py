# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""Send the login page straight to the generic OIDC provider (merritt-cloud fork).

Off unless the environment sets OAUTH_AUTO_REDIRECT=true. When it is on, the
login type is OAuth and the generic provider is active, GET /login skips CWA's
own page and starts the generic provider's sign-in (Flask-Dance's
/login/generic), remembering a same-site ``next`` for after the sign-in.

CWA's own page, with the password form and the sign-in button, still shows:

- for ``/login?local=1`` (any value of ``local``): the break-glass way in;
- after logout, which goes to ``/login?local=1``, so a provider session that is
  still alive doesn't sign the user straight back in;
- when an error message is waiting, so a failed sign-in shows its message
  instead of starting the sign-in again. A failure in the generic provider's
  callback goes to /link/generic (Flask-Dance's ``redirect_to``), which with this
  on sends it to /login instead of back to the provider, where a live provider
  session would answer at once and loop.
"""

import os
from urllib.parse import urlsplit

ENV_VAR = "OAUTH_AUTO_REDIRECT"
BYPASS_ARG = "local"
NEXT_SESSION_KEY = "oauth_auto_redirect_next"

_TRUE = {"1", "true", "yes", "on"}


def enabled(environ=None):
    """True when the environment turns the redirect on."""
    environ = os.environ if environ is None else environ
    return str(environ.get(ENV_VAR, "")).strip().lower() in _TRUE


def should_redirect(*, is_enabled, login_type_is_oauth, generic_active, args, flashes):
    """Whether GET /login goes straight to the generic provider.

    ``args`` is the request's query arguments, ``flashes`` the session's waiting
    flash messages as (category, message) pairs.
    """
    if not (is_enabled and login_type_is_oauth and generic_active):
        return False
    if BYPASS_ARG in args:
        return False
    return not error_waiting(flashes)


def error_waiting(flashes):
    """True when an error flash message is waiting to be shown."""
    return any(category == "error" for category, _message in (flashes or ()))


def local_next(target, exclude_paths=()):
    """``target`` if it is a path on this site to return to after sign-in, else None.

    Only a path that starts with a single ``/`` qualifies: no scheme, no host,
    no ``//`` or backslash (both read as another host by browsers), no control
    characters, and not one of ``exclude_paths`` (logout, which would sign the
    user out again).
    """
    if not isinstance(target, str) or not target.startswith("/"):
        return None
    if target.startswith("//") or "\\" in target:
        return None
    if any(ord(char) < 0x20 or ord(char) == 0x7f for char in target):
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    if parts.path in exclude_paths:
        return None
    return target
