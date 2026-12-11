# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""A file whose name ends with " [hardcover-id N]" (Shelfmark writes it for a
book requested from Hardcover) is imported with that identifier, and the tag
never reaches the book's title, author or file name."""

import subprocess
import types
from pathlib import Path
from unittest import mock

import pytest


pytestmark = pytest.mark.unit


@pytest.fixture
def ingest_processor(monkeypatch, tmp_path):
    scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
    monkeypatch.syspath_prepend(str(scripts_dir))
    monkeypatch.setenv("CWA_INGEST_BATCH_DIRTY_FILE", str(tmp_path / "batch_dirty"))
    import ingest_processor as module
    return module


class StubDb:
    def __init__(self):
        self.imports = []
        self.conversions = []

    def import_add_entry(self, title, backup_enabled):
        self.imports.append(title)

    def conversion_add_entry(self, title, input_format, target_format, backup_enabled):
        self.conversions.append(title)


def build_processor(module, tmp_path, ingest_name):
    ingest = tmp_path / "ingest"
    ingest.mkdir()
    source = ingest / ingest_name
    source.write_bytes(b"book")
    processor = object.__new__(module.NewBookProcessor)
    processor.target_format = "epub"
    processor.input_format = source.suffix[1:]
    processor.is_kindle_epub_fixer = False
    processor.cwa_settings = {
        "auto_ingest_automerge": "new_record",
        "auto_backup_imports": False,
        "auto_backup_conversions": False,
    }
    processor.metadata_db = str(tmp_path / "metadata.db")
    processor.tmp_conversion_dir = str(tmp_path / "conversion") + "/"
    processor.staging_dir = str(tmp_path / "conversion" / "staging")
    processor.calibre_env = {}
    processor.library_dir = str(tmp_path / "library")
    processor.last_added_book_id = None
    processor.last_added_book_ids = []
    processor.db = StubDb()
    processor.filepath = str(source)
    processor.filename = source.name
    Path(processor.staging_dir).mkdir(parents=True)
    Path(processor.library_dir).mkdir()
    return processor, source


def added(stdout="Added book ids: 7\n"):
    return subprocess.CompletedProcess(args=["calibredb"], returncode=0, stdout=stdout, stderr="")


def import_with(module, processor, book_path):
    with mock.patch.object(module.subprocess, "run", return_value=added()) as run, \
        mock.patch.object(module, "gdrive_sync_if_enabled"), \
        mock.patch.object(module, "mark_ingest_batch_dirty"), \
        mock.patch.object(processor, "fetch_metadata_if_enabled"), \
        mock.patch.object(processor, "trigger_auto_send_if_enabled"), \
        mock.patch.object(processor, "generate_book_checksums"):
        processor.add_book_to_library(str(book_path))
    return run.call_args.args[0]


@pytest.mark.parametrize("stem, expected", [
    ("Saga, Volume 1 - Brian K. Vaughan [hardcover-id 427798]", ("Saga, Volume 1 - Brian K. Vaughan", "427798")),
    ("Project Hail Mary - Andy Weir [hardcover-id 8]", ("Project Hail Mary - Andy Weir", "8")),
    ("Project Hail Mary - Andy Weir", ("Project Hail Mary - Andy Weir", None)),
    # Only at the very end, exactly as Shelfmark writes it.
    ("[hardcover-id 427798] Project Hail Mary", ("[hardcover-id 427798] Project Hail Mary", None)),
    ("Project Hail Mary [hardcover-id 427798] - Andy Weir", ("Project Hail Mary [hardcover-id 427798] - Andy Weir", None)),
    ("Project Hail Mary[hardcover-id 427798]", ("Project Hail Mary[hardcover-id 427798]", None)),
    ("Project Hail Mary [hardcover-id 1234567890123]", ("Project Hail Mary [hardcover-id 1234567890123]", None)),
    ("Project Hail Mary [hardcover-id abc]", ("Project Hail Mary [hardcover-id abc]", None)),
    ("Project Hail Mary [Hardcover-ID 427798]", ("Project Hail Mary [Hardcover-ID 427798]", None)),
    ("Project Hail Mary [hardcover-id ٤٢٧]", ("Project Hail Mary [hardcover-id ٤٢٧]", None)),
    # A name that is nothing but the tag keeps it: there would be no name left.
    (" [hardcover-id 427798]", (" [hardcover-id 427798]", None)),
])
def test_split_hardcover_tag(ingest_processor, stem, expected):
    assert ingest_processor.split_hardcover_tag(stem) == expected


def test_shortening_a_long_name_keeps_the_tag(ingest_processor):
    name = "A" * 200 + " - Some Author [hardcover-id 427798].cbz"
    short = ingest_processor.shorten_ingest_name(name, 150)
    assert len(short) <= 150
    assert short.endswith(" [hardcover-id 427798].cbz")
    assert short.startswith("A" * 100)


def test_shortening_a_long_untagged_name_is_unchanged_behaviour(ingest_processor):
    name = "B" * 200 + ".epub"
    assert ingest_processor.shorten_ingest_name(name, 150) == "B" * 145 + ".epub"
    assert ingest_processor.shorten_ingest_name("short.epub", 150) == "short.epub"


def test_a_tagged_book_is_imported_with_its_hardcover_id_under_a_clean_name(ingest_processor, tmp_path):
    processor, source = build_processor(
        ingest_processor, tmp_path, "Project Hail Mary - Andy Weir [hardcover-id 427798].epub")
    command = import_with(ingest_processor, processor, source)

    assert command[:2] == ["calibredb", "add"]
    assert Path(command[2]).name == "Project Hail Mary - Andy Weir.epub"
    assert command[command.index("--identifier") + 1] == "hardcover-id:427798"
    assert processor.db.imports == ["Project Hail Mary - Andy Weir"]


def test_an_untagged_book_is_imported_as_before(ingest_processor, tmp_path):
    processor, source = build_processor(ingest_processor, tmp_path, "Project Hail Mary - Andy Weir.epub")
    command = import_with(ingest_processor, processor, source)

    assert "--identifier" not in command
    assert Path(command[2]).name == "Project Hail Mary - Andy Weir.epub"


def test_a_converted_book_keeps_the_id_from_the_ingest_files_name(ingest_processor, tmp_path):
    processor, _ = build_processor(
        ingest_processor, tmp_path, "Saga, Volume 1 - Brian K. Vaughan [hardcover-id 427798].cbz")
    converted = Path(processor.tmp_conversion_dir) / "Saga, Volume 1 - Brian K. Vaughan.epub"
    converted.write_bytes(b"epub")
    command = import_with(ingest_processor, processor, converted)

    assert command[command.index("--identifier") + 1] == "hardcover-id:427798"
    assert Path(command[2]).name == "Saga, Volume 1 - Brian K. Vaughan.epub"


def test_conversion_reads_a_copy_without_the_tag(ingest_processor, tmp_path):
    processor, source = build_processor(
        ingest_processor, tmp_path, "Saga, Volume 1 - Brian K. Vaughan [hardcover-id 427798].cbz")
    with mock.patch.object(ingest_processor.subprocess, "run", return_value=added("")) as run:
        ok, target = processor.convert_book()

    assert ok
    convert = run.call_args.args[0]
    assert convert[0] == "ebook-convert"
    # ebook-convert names a book without metadata after its file: the copy it
    # reads, and the file it writes, carry no tag.
    assert Path(convert[1]).name == "Saga, Volume 1 - Brian K. Vaughan.cbz"
    assert Path(convert[1]).read_bytes() == b"book"
    assert Path(target).name == "Saga, Volume 1 - Brian K. Vaughan.epub"
    assert processor.db.conversions == ["Saga, Volume 1 - Brian K. Vaughan"]
    # The ingest file itself is left for the usual backup and delete.
    assert source.exists()


def test_conversion_of_an_untagged_book_reads_the_ingest_file(ingest_processor, tmp_path):
    processor, source = build_processor(ingest_processor, tmp_path, "Saga, Volume 1 - Brian K. Vaughan.cbz")
    with mock.patch.object(ingest_processor.subprocess, "run", return_value=added("")) as run:
        processor.convert_book()
    assert run.call_args.args[0][1] == str(source)


def test_a_tagged_audiobook_is_imported_with_its_hardcover_id(ingest_processor, tmp_path, monkeypatch):
    processor, source = build_processor(
        ingest_processor, tmp_path, "Project Hail Mary - Andy Weir [hardcover-id 427798].m4b")
    meta = [None, None, "", "", None, None, "", "", None, "", None, None, []]
    # The audiobook module is loaded by initialize_runtime(); a stub stands in.
    monkeypatch.setattr(ingest_processor, "audiobook", types.SimpleNamespace(get_audio_file_info=lambda *a: meta))
    with mock.patch.object(ingest_processor.subprocess, "run", return_value=added()) as run, \
        mock.patch.object(ingest_processor, "gdrive_sync_if_enabled"), \
        mock.patch.object(ingest_processor, "mark_ingest_batch_dirty"), \
        mock.patch.object(processor, "fetch_metadata_if_enabled"), \
        mock.patch.object(processor, "trigger_auto_send_if_enabled"), \
        mock.patch.object(processor, "generate_book_checksums"):
        processor.add_book_to_library(str(source), False, ".m4b")
    command = run.call_args.args[0]

    assert command[command.index("--identifier") + 1] == "hardcover-id:427798"
    # With no title in the audio file, the title comes from the clean name.
    assert command[command.index("--title") + 1] == "Project Hail Mary - Andy Weir"
