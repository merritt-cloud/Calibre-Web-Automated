# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""OAUTH_AUTO_REDIRECT: GET /login goes straight to the generic OIDC provider,
except for /login?local=1, after logout, and when an error is waiting."""

import ast
import os

import pytest

from cps import oauth_auto_redirect as auto

pytestmark = pytest.mark.unit

HERE = os.path.dirname(__file__)
CPS = os.path.normpath(os.path.join(HERE, "..", "..", "cps"))


def _decide(**overrides):
    params = dict(is_enabled=True, login_type_is_oauth=True, generic_active=True,
                  args={}, flashes=[])
    params.update(overrides)
    return auto.should_redirect(**params)


@pytest.mark.parametrize("value", ["true", "TRUE", " 1 ", "yes", "on"])
def test_enabled_by_the_environment(value):
    assert auto.enabled({"OAUTH_AUTO_REDIRECT": value})


@pytest.mark.parametrize("environ", [{}, {"OAUTH_AUTO_REDIRECT": ""},
                                     {"OAUTH_AUTO_REDIRECT": "false"},
                                     {"OAUTH_AUTO_REDIRECT": "0"},
                                     {"OAUTH_AUTO_REDIRECT": "generic"}])
def test_off_unless_the_environment_says_so(environ):
    assert not auto.enabled(environ)


def test_redirects_when_on_with_oauth_and_the_generic_provider():
    assert _decide()


@pytest.mark.parametrize("overrides", [
    {"is_enabled": False},
    {"login_type_is_oauth": False},
    {"generic_active": False},
])
def test_never_redirects_without_all_three(overrides):
    assert not _decide(**overrides)


@pytest.mark.parametrize("args", [{"local": "1"}, {"local": ""}, {"local": "0"},
                                  {"local": "1", "next": "/book/1"}])
def test_local_shows_the_page(args):
    # Any value: the argument's presence is the break-glass switch.
    assert not _decide(args=args)


def test_other_arguments_still_redirect():
    assert _decide(args={"next": "/book/1"})


def test_a_waiting_error_shows_the_page_so_a_failure_cannot_loop():
    assert not _decide(flashes=[("message", "Please log in to access this page."),
                                ("error", "OAuth authentication failed.")])


def test_the_please_log_in_notice_alone_still_redirects():
    # Flask-Login flashes it (category "message") on every redirect to /login.
    assert _decide(flashes=[("message", "Please log in to access this page.")])


@pytest.mark.parametrize("target", ["/", "/book/12", "/search?query=a%20b", "/shelf/3#top"])
def test_local_next_keeps_paths_on_this_site(target):
    assert auto.local_next(target) == target


@pytest.mark.parametrize("target", [
    None, "", "book/12", "https://evil.example/", "//evil.example/x",
    "/\\evil.example", "\\\\evil.example", "/x\r\nLocation: https://evil.example",
    "/x\tz", "javascript:alert(1)", 12,
])
def test_local_next_refuses_anything_else(target):
    assert auto.local_next(target) is None


def test_local_next_refuses_logout():
    assert auto.local_next("/logout", exclude_paths=("/logout",)) is None
    assert auto.local_next("/logout?next=/", exclude_paths=("/logout",)) is None


# Wiring: web.py and oauth_bb.py can't be imported without the whole app, so the
# calls are checked in their source.

def _function(path, name):
    with open(os.path.join(CPS, path), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    return next(node for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef) and node.name == name)


def _source(path, name):
    with open(os.path.join(CPS, path), encoding="utf-8") as fh:
        return ast.get_source_segment(fh.read(), _function(path, name))


def test_login_view_tries_the_redirect_in_oauth_mode():
    assert "_auto_redirect_to_generic_oauth()" in _source("web.py", "login")


def test_the_redirect_starts_flask_dances_generic_login():
    src = _source("web.py", "_auto_redirect_to_generic_oauth")
    assert "url_for('generic.login')" in src
    assert "oauth_auto_redirect.should_redirect(" in src
    assert "oauth_auto_redirect.local_next(" in src
    assert "url_for('web.logout')" in src


def test_logout_lands_on_the_local_page_when_on():
    src = _source("web.py", "logout")
    assert "oauth_auto_redirect.enabled()" in src
    assert "oauth_auto_redirect.BYPASS_ARG" in src


def test_a_successful_sign_in_returns_to_the_remembered_page():
    src = _source("oauth_bb.py", "bind_oauth_or_register")
    assert "session.pop(oauth_auto_redirect.NEXT_SESSION_KEY, None)" in src
    assert "get_redirect_location(" in src


def test_error_waiting():
    assert auto.error_waiting([("message", "Please log in"), ("error", "Login failed")])
    assert not auto.error_waiting([("message", "Please log in"), ("success", "Hi")])
    assert not auto.error_waiting(None)


def test_a_failed_callback_goes_to_the_login_page_not_the_provider():
    # Flask-Dance sends a failed callback to /link/generic (redirect_to); with the
    # redirect on it must not start the sign-in again while an error is waiting.
    src = _source("oauth_bb.py", "generic_login")
    guard = src.index("oauth_auto_redirect.error_waiting(session.get('_flashes'))")
    assert src.index("oauth_auto_redirect.enabled()") < guard
    assert guard < src.index("return redirect(url_for('web.login'))") < src.index('return redirect(url_for("generic.login"))')
