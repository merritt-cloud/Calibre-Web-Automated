# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""Automatic metadata fetch on import: exact Hardcover lookup by hardcover-id,
protection of exact identifiers, and the plausibility check on title-search
results (cps/metadata_helper.py)."""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Identifier:
    def __init__(self, val, id_type, book=None):
        self.val = val
        self.type = id_type
        self.book = book


class Comment:
    def __init__(self, text, book=None):
        self.text = text
        self.book = book


class Named:
    def __init__(self, name, sort=None):
        self.name = name
        self.sort = sort


class Session:
    """Records adds; like the real Comments relationship, a new comment
    shows up on its book."""

    def __init__(self, book=None):
        self.added = []
        self.commits = 0
        self.book = book

    def add(self, obj):
        self.added.append(obj)
        if isinstance(obj, Comment) and self.book is not None and obj.book == self.book.id:
            self.book.comments.append(obj)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def close(self):
        pass


def record(title, authors, description="", identifiers=None, **kw):
    return Obj(
        title=title,
        authors=authors,
        description=description,
        publisher=kw.get("publisher", ""),
        tags=kw.get("tags", []),
        series=kw.get("series", ""),
        series_index=kw.get("series_index", ""),
        publishedDate=kw.get("publishedDate", ""),
        rating=kw.get("rating", 0),
        identifiers=identifiers or {},
        cover=kw.get("cover", ""),
    )


class Provider:
    """A metadata provider whose answers are set per query."""

    def __init__(self, provider_id, answers=None, active=True):
        self.__id__ = provider_id
        self.__name__ = provider_id.title()
        self.active = active
        self.answers = answers or {}
        self.queries = []

    def search(self, query, generic_cover="", locale="en"):
        self.queries.append(query)
        answer = self.answers.get(query, [])
        if isinstance(answer, Exception):
            raise answer
        return answer


def make_book(title, authors, identifiers=(), description=""):
    return Obj(
        id=10,
        title=title,
        authors=[Named(a) for a in authors],
        identifiers=[Identifier(v, t, 10) for t, v in identifiers],
        comments=[Comment(description, 10)] if description else [],
        publishers=[],
        tags=[],
        series=[],
        ratings=[],
        series_index="1.0",
        pubdate=None,
    )


SETTINGS = {
    "auto_metadata_fetch_enabled": True,
    "auto_metadata_smart_application": False,
    "metadata_provider_hierarchy": json.dumps(["hardcover", "ibdb"]),
    "metadata_providers_enabled": "{}",
}


@pytest.fixture
def helper(monkeypatch):
    """Load cps/metadata_helper.py against stub cps, db and cwa_db modules."""
    state = Obj(book=None, settings=dict(SETTINGS), session=None, logs=[])

    class CalibreDB:
        session_factory = object()

        def __init__(self, expire_on_commit=False, init=True):
            self.session = Session(state.book)
            state.session = self.session

        def get_book(self, book_id):
            return state.book

        def get_author_by_name(self, name):
            return None

        def get_publisher_by_name(self, name):
            return None

        def get_tag_by_name(self, name):
            return None

        def get_series_by_name(self, name):
            return None

    db_module = types.ModuleType("cps.db")
    db_module.CalibreDB = CalibreDB
    db_module.Identifiers = Identifier
    db_module.Comments = Comment
    db_module.Authors = Named
    db_module.Publishers = Named
    db_module.Series = Named
    db_module.Tags = lambda name: Named(name)
    db_module.Ratings = lambda rating: Obj(rating=rating)

    class Log:
        def __getattr__(self, level):
            return lambda msg, *a, **k: state.logs.append((level, msg % a if a else msg))

    logger_module = types.ModuleType("cps.logger")
    logger_module.create = Log

    search_module = types.ModuleType("cps.search_metadata")
    search_module.cl = []

    cps_module = types.ModuleType("cps")
    cps_module.db = db_module
    cps_module.logger = logger_module

    cwa_db_module = types.ModuleType("cwa_db")
    cwa_db_module.CWA_DB = lambda: Obj(get_cwa_settings=lambda: state.settings)

    for name, module in {
        "cps": cps_module,
        "cps.db": db_module,
        "cps.logger": logger_module,
        "cps.search_metadata": search_module,
        "cwa_db": cwa_db_module,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    path = Path(__file__).resolve().parents[2] / "cps" / "metadata_helper.py"
    spec = importlib.util.spec_from_file_location("metadata_helper_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.state = state
    return module


def identifiers_of(book):
    return {i.type: i.val for i in book.identifiers}


NOVEL = "Seconds before Earth is demolished to make way for a galactic freeway..."
RADIO = "This is a dynamic remastering of the second BBC Radio 4 full-cast serial..."


def test_book_with_hardcover_id_uses_exact_lookup_and_no_title_search(helper):
    helper.state.book = make_book(
        "The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"],
        identifiers=[("hardcover-id", "427798"), ("isbn", "9780345391803")],
    )
    editions = [
        record("The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"], NOVEL,
               {"hardcover-id": 427798, "hardcover-edition": 1, "isbn": "9781415927694"}),
        record("The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"], NOVEL,
               {"hardcover-id": 427798, "hardcover-edition": 2, "isbn": "9780345391803"}),
    ]
    hardcover = Provider("hardcover", {"hardcover-id:427798": editions})
    ibdb = Provider("ibdb")
    helper.metadata_providers = [hardcover, ibdb]

    assert helper.fetch_and_apply_metadata(10) is True

    assert hardcover.queries == ["hardcover-id:427798"]
    assert ibdb.queries == []
    book = helper.state.book
    assert book.comments[0].text == NOVEL
    # The edition whose ISBN the book already has wins over the first one.
    assert identifiers_of(book)["hardcover-edition"] == "2"
    assert identifiers_of(book)["isbn"] == "9780345391803"
    assert any("exact Hardcover lookup for book 10 (hardcover-id 427798)" in m for _, m in helper.state.logs)


def test_exact_lookup_prefers_an_ebook_in_the_books_own_language(helper):
    # Hardcover's real edition order for 427798 on Dec 11, 2026: translations first.
    helper.state.book = make_book("The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"],
                                  identifiers=[("hardcover-id", "427798")])

    def edition(number, title, fmt, isbn):
        e = record(title, ["Douglas Adams"], NOVEL,
                   {"hardcover-id": 427798, "hardcover-edition": number, "isbn": isbn})
        e.format = fmt
        return e

    editions = [
        edition(32022273, "À Boleia pela Galáxia", "Physical Book", "9789897730160"),
        edition(33405172, "O Guia Definitivo Do Mochileiro das Galáxias", "E-Book", "9788580411737"),
        edition(33478476, "The Hitchhiker's Guide to the Galaxy", "", None),
        edition(30000001, "The Hitchhiker's Guide to the Galaxy", "Physical Book", "9780345391803"),
        edition(30000002, "The Hitchhiker's Guide to the Galaxy", "E-Book", "9780307417138"),
    ]
    helper.metadata_providers = [Provider("hardcover", {"hardcover-id:427798": editions})]

    assert helper.fetch_and_apply_metadata(10) is True
    ids = identifiers_of(helper.state.book)
    assert ids["hardcover-edition"] == "30000002"
    assert ids["isbn"] == "9780307417138"
    assert helper.state.book.title == "The Hitchhiker's Guide to the Galaxy"


def test_exact_lookup_takes_first_edition_without_isbn_match(helper):
    helper.state.book = make_book("Project Hail Mary", ["Andy Weir"], identifiers=[("hardcover-id", "1")])
    editions = [
        record("Project Hail Mary", ["Andy Weir"], "Ryland Grace...", {"hardcover-id": 1, "hardcover-edition": 7}),
        record("Project Hail Mary", ["Andy Weir"], "Ryland Grace...", {"hardcover-id": 1, "hardcover-edition": 8}),
    ]
    helper.metadata_providers = [Provider("hardcover", {"hardcover-id:1": editions})]

    assert helper.fetch_and_apply_metadata(10) is True
    assert identifiers_of(helper.state.book)["hardcover-edition"] == "7"


@pytest.mark.parametrize("answer", [[], RuntimeError("Hardcover is down")])
def test_exact_lookup_with_no_answer_falls_back_to_title_search(helper, answer):
    helper.state.book = make_book(
        "Project Hail Mary", ["Andy Weir"], identifiers=[("hardcover-id", "1")],
    )
    query = "Project Hail Mary Andy Weir"
    hardcover = Provider("hardcover", {"hardcover-id:1": answer, query: []})
    ibdb = Provider("ibdb", {query: [record("Project Hail Mary", ["Andy Weir"], "Ryland Grace...")]})
    helper.metadata_providers = [hardcover, ibdb]

    assert helper.fetch_and_apply_metadata(10) is True
    assert hardcover.queries == ["hardcover-id:1", query]
    assert ibdb.queries == [query]
    assert helper.state.book.comments[0].text == "Ryland Grace..."


def test_title_search_result_never_replaces_the_books_own_hardcover_id_or_isbn(helper):
    helper.state.book = make_book(
        "Project Hail Mary", ["Andy Weir"],
        identifiers=[("hardcover-id", "1"), ("hardcover-slug", "project-hail-mary"), ("isbn", "9780593135204")],
    )
    query = "Project Hail Mary Andy Weir"
    other = record("Project Hail Mary", ["Andy Weir"], "Ryland Grace...",
                   {"hardcover-id": 999, "hardcover-slug": "project-hail-mary-deluxe", "isbn": "9798217374274"})
    helper.metadata_providers = [Provider("hardcover", {"hardcover-id:1": [], query: [other]})]

    assert helper.fetch_and_apply_metadata(10) is True
    ids = identifiers_of(helper.state.book)
    assert ids["hardcover-id"] == "1"
    assert ids["hardcover-slug"] == "project-hail-mary"
    assert ids["isbn"] == "9780593135204"
    assert helper.state.book.comments[0].text == "Ryland Grace..."


def test_book_without_hardcover_id_searches_by_title_as_before(helper):
    helper.state.book = make_book("Project Hail Mary", ["Andy Weir"])
    query = "Project Hail Mary Andy Weir"
    hardcover = Provider("hardcover", {query: [
        record("Project Hail Mary", ["Andy Weir"], "Ryland Grace...", {"hardcover-id": 1, "isbn": "9780593135204"}),
    ]})
    ibdb = Provider("ibdb")
    helper.metadata_providers = [hardcover, ibdb]

    assert helper.fetch_and_apply_metadata(10) is True
    assert hardcover.queries == [query]
    assert ibdb.queries == []
    ids = identifiers_of(helper.state.book)
    assert ids["hardcover-id"] == "1"
    assert ids["isbn"] == "9780593135204"
    assert helper.state.book.title == "Project Hail Mary"


@pytest.mark.parametrize("value", ["", "abc", "12a"])
def test_non_numeric_hardcover_id_is_ignored(helper, value):
    helper.state.book = make_book("Project Hail Mary", ["Andy Weir"], identifiers=[("hardcover-id", value)])
    hardcover = Provider("hardcover")
    helper.metadata_providers = [hardcover]

    helper.fetch_and_apply_metadata(10)
    assert hardcover.queries == ["Project Hail Mary Andy Weir"]


def test_exact_lookup_skipped_when_hardcover_is_disabled(helper):
    helper.state.settings["metadata_providers_enabled"] = json.dumps({"hardcover": False})
    helper.state.book = make_book("Project Hail Mary", ["Andy Weir"], identifiers=[("hardcover-id", "1")])
    hardcover = Provider("hardcover", {"hardcover-id:1": [record("Project Hail Mary", ["Andy Weir"], "x")]})
    helper.metadata_providers = [hardcover]

    helper.fetch_and_apply_metadata(10)
    assert hardcover.queries == []


def test_title_search_skips_other_books_and_takes_the_first_plausible_hit(helper):
    # Hardcover's real answer on Dec 11, 2026: the novel was the 7th hit.
    helper.state.book = make_book("The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"])
    query = "The Hitchhiker's Guide to the Galaxy Douglas Adams"
    hits = [
        record("And Another Thing...", ["Eoin Colfer"], "Sixth novel..."),
        record("Don't Panic: Douglas Adams & the Hitchhiker's Guide to the Galaxy", ["Neil Gaiman"], "Bio..."),
        record("Douglas Adams' The Hitchhiker's Guide to the Galaxy, Book 3 of 3", ["Douglas Adams"], ""),
        record("The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"], NOVEL, {"hardcover-id": 427798}),
    ]
    helper.metadata_providers = [Provider("hardcover", {query: hits})]

    assert helper.fetch_and_apply_metadata(10) is True
    book = helper.state.book
    assert book.comments[0].text == NOVEL
    assert [a.name for a in book.authors] == ["Douglas Adams"]
    assert identifiers_of(book)["hardcover-id"] == "427798"


def test_title_search_refuses_the_radio_scripts_and_moves_on(helper):
    # IBDb's real answer on Dec 11, 2026 (its title spelling included).
    helper.state.book = make_book("The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"])
    query = "The Hitchhiker's Guide to the Galaxy Douglas Adams"
    ibdb = Provider("ibdb", {query: [
        record("The Hitchhiker S Guide to the Galaxy: Secondary Phase: Special Edition "
               "(Hitchhiker S Guide to the Galaxy BBC Radio)", ["Douglas Adams"], RADIO),
    ]})
    google = Provider("google", {query: [
        record("The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"], NOVEL),
    ]})
    helper.state.settings["metadata_provider_hierarchy"] = json.dumps(["ibdb", "google"])
    helper.metadata_providers = [ibdb, google]

    assert helper.fetch_and_apply_metadata(10) is True
    assert helper.state.book.comments[0].text == NOVEL
    assert helper.state.book.title == "The Hitchhiker's Guide to the Galaxy"


def test_nothing_plausible_applies_nothing(helper):
    helper.state.book = make_book("The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"])
    query = "The Hitchhiker's Guide to the Galaxy Douglas Adams"
    helper.metadata_providers = [Provider("ibdb", {query: [record("And Another Thing...", ["Eoin Colfer"], "x")]})]

    assert helper.fetch_and_apply_metadata(10) is False
    assert helper.state.book.comments == []
    assert [a.name for a in helper.state.book.authors] == ["Douglas Adams"]


@pytest.mark.parametrize("book_title, book_author, hit_title, hit_authors, plausible", [
    ("Project Hail Mary : a novel", "Andy Weir", "Project Hail Mary (Deluxe Edition): A Novel", ["Andy Weir"], True),
    ("Project Hail Mary : a novel", "Andy Weir", "Project Hail Mary", ["Vanessa Valentinuzzi", "Andy Weir"], True),
    ("The Hitchhiker's Guide to the Galaxy", "Douglas Adams", "The Hitchhiker S Guide to the Galaxy", ["Douglas Adams"], True),
    # The title as CWA had it on Dec 11, 2026, with a curly apostrophe.
    ("The Hitchhiker’s Guide to the Galaxy", "Douglas Adams", "The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"], True),
    ("The Hitchhiker’s Guide to the Galaxy", "Douglas Adams",
     "The Hitchhiker S Guide to the Galaxy: Secondary Phase: Special Edition (Hitchhiker S Guide to the Galaxy BBC Radio)",
     ["Douglas Adams"], False),
    ("The Hitchhiker's Guide to the Galaxy", "Adams, Douglas", "The Hitchhiker's Guide to the Galaxy", ["Douglas Adams"], True),
    ("The Hitchhiker's Guide to the Galaxy", "Douglas Adams", "The Hitchhiker's Guide to the Galaxy", ["Eoin Colfer"], False),
    ("The Hitchhiker's Guide to the Galaxy", "Douglas Adams",
     "The Hitchhiker's Guide to the Galaxy: The Complete Radio Series (BBC Radio Full-Cast Audio Drama)", ["Douglas Adams"], False),
    ("Dune", "Frank Herbert", "Dune", [], True),
])
def test_plausibility_rule(helper, book_title, book_author, hit_title, hit_authors, plausible):
    book = make_book(book_title, [book_author])
    assert helper._plausible_match(book, record(hit_title, hit_authors)) is plausible
