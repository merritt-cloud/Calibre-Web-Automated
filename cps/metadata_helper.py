# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2025 Calibre-Web contributors
# Copyright (C) 2024-2025 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

import json
import re

from cps import logger, db
from cps.search_metadata import cl as metadata_providers
import sys
sys.path.insert(1, '/app/calibre-web-automated/scripts/')
from cwa_db import CWA_DB

log = logger.create()

# Identifiers that name exactly one book or edition. A search result never
# replaces one the book already has with a different value: an exact id (from
# the file or an earlier exact lookup) beats a fuzzy match.
EXACT_IDENTIFIERS = ('hardcover-id', 'isbn')
# The other Hardcover identifiers describe the same Hardcover book as
# hardcover-id, so they are only taken from a result that agrees with it.
HARDCOVER_IDENTIFIERS = ('hardcover-id', 'hardcover-slug', 'hardcover-edition')

# How many of a provider's title-search results are checked for a plausible
# match before moving on to the next provider.
PLAUSIBLE_SCAN_LIMIT = 10
# The share of title words the book and a result must have in common, measured
# against the longer of the two titles.
TITLE_WORD_OVERLAP = 0.6


def _find_provider(provider_id):
    for p in metadata_providers:
        if p.__id__ == provider_id:
            return p
    return None


def _identifier_values(book, id_type):
    """The book's values for one identifier type, as stripped strings."""
    return [str(i.val).strip() for i in (book.identifiers or [])
            if (i.type or '').lower() == id_type and i.val is not None and str(i.val).strip()]


def _normalize_isbn(value):
    return ''.join(ch for ch in str(value or '') if ch.isalnum()).upper()


def _exact_hardcover_lookup(book, enabled_map):
    """The Hardcover edition for a book that carries a numeric hardcover-id, or
    None when it has none, Hardcover is off, or the lookup finds nothing."""
    hardcover_ids = [v for v in _identifier_values(book, 'hardcover-id') if v.isdigit()]
    if not hardcover_ids or not enabled_map.get('hardcover', True):
        return None
    provider = _find_provider('hardcover')
    if not provider or not provider.active:
        return None
    hardcover_id = hardcover_ids[0]
    log.info(f"[metadata] exact Hardcover lookup for book {book.id} (hardcover-id {hardcover_id})")
    try:
        editions = provider.search(f"hardcover-id:{hardcover_id}", "", "en") or []
    except Exception as e:
        log.warning(f"[metadata] exact Hardcover lookup failed for book {book.id}: {e}; falling back to title search")
        return None
    if not editions:
        log.info(f"[metadata] Hardcover has nothing for hardcover-id {hardcover_id}; falling back to title search")
        return None
    return _pick_hardcover_edition(book, editions)


# Edition formats as the Hardcover provider names them, best first; audiobooks
# and unknown formats come back as "".
EDITION_FORMAT_ORDER = ('E-Book', 'Physical Book')


def _pick_hardcover_edition(book, editions):
    """The edition to apply. Hardcover lists a book's editions in no useful
    order (translations often first), so: the edition whose ISBN the book
    already has; else one whose title matches the book's own, so it is in the
    book's language, an e-book before a print edition before the rest; else
    the first e-book; else the first."""
    book_isbns = {_normalize_isbn(v) for v in _identifier_values(book, 'isbn')} - {''}
    for edition in editions:
        if _normalize_isbn((edition.identifiers or {}).get('isbn')) in book_isbns:
            return edition

    def format_rank(edition):
        fmt = getattr(edition, 'format', '') or ''
        return EDITION_FORMAT_ORDER.index(fmt) if fmt in EDITION_FORMAT_ORDER else len(EDITION_FORMAT_ORDER)

    same_title = [e for e in editions if _plausible_match(book, e)]
    if same_title:
        return min(same_title, key=format_rank)  # min keeps the first of equal rank
    return next((e for e in editions if format_rank(e) == 0), editions[0])


def _title_words(title):
    """Lower-case title words, with possessive 's and one-letter words dropped,
    so "Hitchhiker's" and IBDb's "Hitchhiker S" compare equal."""
    text = (title or '').lower().replace('’', "'")
    text = re.sub(r"'s\b", '', text)
    return {w for w in re.split(r'[\W_]+', text) if len(w) > 1}


def _surnames(names):
    result = set()
    for name in names or []:
        name = (name or '').strip().lower()
        if not name:
            continue
        # Calibre's sort form "Adams, Douglas" puts the surname first.
        surname = name.split(',')[0] if ',' in name else name.split()[-1]
        result.add(re.sub(r'[\W_]+', '', surname))
    return result - {''}


def _plausible_match(book, result):
    """Whether a title-search result could be this book: most title words in
    common (against the longer title, so "... Secondary Phase: Special
    Edition (BBC Radio)" is not the novel) and, when both list authors, a
    surname in common."""
    book_words, result_words = _title_words(book.title), _title_words(result.title)
    if not book_words or not result_words:
        return False
    if len(book_words & result_words) / max(len(book_words), len(result_words)) < TITLE_WORD_OVERLAP:
        return False
    book_surnames = _surnames(a.name for a in (book.authors or []))
    result_surnames = _surnames(result.authors)
    if book_surnames and result_surnames and not book_surnames & result_surnames:
        return False
    return True


def fetch_and_apply_metadata(book_id: int, user_enabled: bool = False) -> bool:
    """
    Fetch metadata for a newly ingested book and apply it if settings allow.
    
    Args:
        book_id: The ID of the book to fetch metadata for
        user_enabled: Deprecated parameter - metadata fetching is now admin-controlled only
        
    Returns:
        bool: True if metadata was successfully fetched and applied, False otherwise
    """
    try:
        if not db.CalibreDB.session_factory:
            log.error("CalibreDB not initialized; skipping metadata fetch")
            return False

        # Check global settings (admin-controlled only)
        cwa_db = CWA_DB()
        cwa_settings = cwa_db.get_cwa_settings()
        
        if not cwa_settings.get('auto_metadata_fetch_enabled', False):
            log.debug("Auto metadata fetch disabled by administrator")
            return False
            
        # Get the book
        calibre_db_instance = db.CalibreDB(expire_on_commit=False, init=True)
        book = calibre_db_instance.get_book(book_id)
        if not book:
            log.error(f"Book with ID {book_id} not found")
            return False
            
        # Create search query from book title and author
        search_query = book.title
        if book.authors:
            author_names = [author.name for author in book.authors]
            search_query += " " + " ".join(author_names)
            
        log.info(f"Fetching metadata for: {search_query}")
        
        # Get provider hierarchy
        try:
            provider_hierarchy = json.loads(cwa_settings.get('metadata_provider_hierarchy', '["google","douban","dnb","ibdb","comicvine"]'))
        except (json.JSONDecodeError, TypeError):
            provider_hierarchy = ["google", "douban", "dnb", "ibdb", "comicvine"]

        # Global provider enablement map
        enabled_map = _parse_metadata_providers_enabled(
            cwa_settings.get('metadata_providers_enabled', '{}')
        )

        # A book that arrives with a hardcover-id (written into the file by
        # whatever requested it) is looked up exactly; the title search below
        # runs only when that finds nothing.
        exact = _exact_hardcover_lookup(book, enabled_map)
        if exact is not None and _apply_metadata_to_book(book, exact, calibre_db_instance):
            log.info(f"[metadata] applied Hardcover edition {exact.identifiers.get('hardcover-edition', '?')} "
                     f"to book {book.id}: {exact.title}")
            calibre_db_instance.session.close()
            return True

        # Try each provider in order
        metadata_found = False
        for provider_id in provider_hierarchy:
            # Check if explicitly disabled (default is enabled if not specified)
            is_enabled = enabled_map.get(provider_id, True)
            if not is_enabled:
                log.debug(f"Provider {provider_id} is globally disabled")
                continue
            try:
                provider = _find_provider(provider_id)
                if not provider or not provider.active:
                    continue

                log.debug(f"Trying metadata provider: {provider.__name__}")

                # Search for metadata
                results = provider.search(search_query, "", "en")
                if not results or len(results) == 0:
                    continue

                # The first hit is often another book (a sequel, a book about
                # this one, an audio drama): take the first plausible one of
                # the top few, or none from this provider.
                metadata = next((r for r in results[:PLAUSIBLE_SCAN_LIMIT] if _plausible_match(book, r)), None)
                if metadata is None:
                    log.info(f"[metadata] {provider.__name__}: no plausible match for book {book.id} "
                             f"in its top {PLAUSIBLE_SCAN_LIMIT} results (first was: {results[0].title})")
                    continue

                # Apply metadata to book
                if _apply_metadata_to_book(book, metadata, calibre_db_instance):
                    log.info(f"Successfully applied metadata from {provider.__name__} for book: {book.title}")
                    metadata_found = True
                    break
                    
            except Exception as e:
                log.warning(f"Error fetching metadata from provider {provider_id}: {e}")
                continue
                
        calibre_db_instance.session.close()
        return metadata_found
        
    except Exception as e:
        log.error(f"Error in fetch_and_apply_metadata: {e}", exc_info=True)
        return False


def _apply_metadata_to_book(book, metadata, calibre_db_instance) -> bool:
    """
    Apply fetched metadata to a book record.
    
    Args:
        book: The book database record
        metadata: The metadata record from provider
        calibre_db_instance: Database instance
        
    Returns:
        bool: True if metadata was successfully applied
    """
    try:
        # Get CWA settings to check smart application preference and field selections
        cwa_db = CWA_DB()
        cwa_settings = cwa_db.get_cwa_settings()
        use_smart_application = cwa_settings.get('auto_metadata_smart_application', False)
        
        updated = False
        
        # Update title - only if enabled in settings
        if (cwa_settings.get('auto_metadata_update_title', True) and 
            metadata.title and metadata.title.strip()):
            if use_smart_application:
                if len(metadata.title.strip()) > len(book.title.strip()):
                    book.title = metadata.title.strip()
                    updated = True
            else:
                book.title = metadata.title.strip()
                updated = True
            
        # Update authors - only if enabled in settings
        if (cwa_settings.get('auto_metadata_update_authors', True) and 
            metadata.authors and len(metadata.authors) > 0):
            # Clear existing authors
            book.authors.clear()
            for author_name in metadata.authors:
                if author_name and author_name.strip():
                    author = calibre_db_instance.get_author_by_name(author_name.strip())
                    if not author:
                        author = db.Authors(author_name.strip(), author_name.strip())
                        calibre_db_instance.session.add(author)
                    book.authors.append(author)
            updated = True
            
        # Update description - only if enabled in settings
        if (cwa_settings.get('auto_metadata_update_description', True) and 
            metadata.description and metadata.description.strip()):
            current_description = book.comments[0].text if book.comments else ""
            if use_smart_application:
                if len(metadata.description.strip()) > len(current_description):
                    if book.comments:
                        book.comments[0].text = metadata.description.strip()
                    else:
                        comment = db.Comments(metadata.description.strip(), book.id)
                        calibre_db_instance.session.add(comment)
                    updated = True
            else:
                if book.comments:
                    book.comments[0].text = metadata.description.strip()
                else:
                    comment = db.Comments(metadata.description.strip(), book.id)
                    calibre_db_instance.session.add(comment)
                updated = True
            
        # Update publisher - only if enabled in settings
        if (cwa_settings.get('auto_metadata_update_publisher', True) and 
            metadata.publisher and metadata.publisher.strip()):
            if use_smart_application:
                if not book.publishers or len(book.publishers) == 0:
                    publisher = calibre_db_instance.get_publisher_by_name(metadata.publisher.strip())
                    if not publisher:
                        publisher = db.Publishers(metadata.publisher.strip(), metadata.publisher.strip())
                        calibre_db_instance.session.add(publisher)
                    book.publishers = [publisher]
                    updated = True
            else:
                # Clear existing publishers and add new one
                book.publishers.clear()
                publisher = calibre_db_instance.get_publisher_by_name(metadata.publisher.strip())
                if not publisher:
                    publisher = db.Publishers(metadata.publisher.strip(), metadata.publisher.strip())
                    calibre_db_instance.session.add(publisher)
                book.publishers = [publisher]
                updated = True
                
        # Update tags if available and enabled in settings
        if (cwa_settings.get('auto_metadata_update_tags', True) and 
            hasattr(metadata, 'tags') and metadata.tags):
            for tag_name in metadata.tags:
                if tag_name and tag_name.strip():
                    tag = calibre_db_instance.get_tag_by_name(tag_name.strip())
                    if not tag:
                        tag = db.Tags(name=tag_name.strip())
                        calibre_db_instance.session.add(tag)
                    if tag not in book.tags:
                        book.tags.append(tag)
            updated = True
            
        # Update series if available and enabled in settings
        if (cwa_settings.get('auto_metadata_update_series', True) and 
            hasattr(metadata, 'series') and metadata.series and metadata.series.strip()):
            series = calibre_db_instance.get_series_by_name(metadata.series.strip())
            if not series:
                series = db.Series(metadata.series.strip(), metadata.series.strip())
                calibre_db_instance.session.add(series)
            book.series.clear()
            book.series.append(series)
            
            # Set series index if available
            if hasattr(metadata, 'series_index') and metadata.series_index:
                try:
                    # Convert to float first to validate, then store as string (DB column is String)
                    float_value = float(metadata.series_index)
                    book.series_index = str(float_value)
                except (ValueError, TypeError):
                    book.series_index = '1.0'
            updated = True
            
        # Update published date if available and enabled in settings
        if (cwa_settings.get('auto_metadata_update_published_date', True) and 
            hasattr(metadata, 'publishedDate') and metadata.publishedDate):
            try:
                from datetime import datetime
                if isinstance(metadata.publishedDate, str):
                    # Try to parse various date formats
                    for fmt in ['%Y-%m-%d', '%Y-%m', '%Y']:
                        try:
                            book.pubdate = datetime.strptime(metadata.publishedDate, fmt).date()
                            updated = True
                            break
                        except ValueError:
                            continue
                elif hasattr(metadata.publishedDate, 'date'):
                    book.pubdate = metadata.publishedDate.date()
                    updated = True
            except Exception as e:
                log.warning(f"Error parsing published date: {e}")
                
        # Update rating if available and enabled in settings
        if (cwa_settings.get('auto_metadata_update_rating', True) and 
            hasattr(metadata, 'rating') and metadata.rating):
            try:
                rating_value = float(metadata.rating)
                if 0 <= rating_value <= 10:  # Calibre uses 0-10 scale
                    if book.ratings:
                        book.ratings[0].rating = int(rating_value * 2)  # Convert to Calibre's 0-10 scale
                    else:
                        rating = db.Ratings(rating=int(rating_value * 2))
                        calibre_db_instance.session.add(rating)
                        book.ratings = [rating]
                    updated = True
            except (ValueError, TypeError):
                pass
                
        # Update identifiers if available and enabled in settings
        if (cwa_settings.get('auto_metadata_update_identifiers', True) and 
            hasattr(metadata, 'identifiers') and metadata.identifiers):
            # A result for a different Hardcover book than the one the book
            # already names brings none of its Hardcover identifiers.
            book_hardcover_ids = _identifier_values(book, 'hardcover-id')
            result_hardcover_id = str(metadata.identifiers.get('hardcover-id') or '').strip()
            other_hardcover_book = bool(book_hardcover_ids and result_hardcover_id
                                        and result_hardcover_id not in book_hardcover_ids)
            for identifier_type, identifier_value in metadata.identifiers.items():
                identifier_value = str(identifier_value).strip() if identifier_value is not None else ''
                if not identifier_type or not identifier_value:
                    continue
                if other_hardcover_book and identifier_type in HARDCOVER_IDENTIFIERS:
                    log.info(f"[metadata] kept book {book.id}'s hardcover-id {book_hardcover_ids[0]}; "
                             f"not taking {identifier_type} {identifier_value} from a search result")
                    continue
                # Check if identifier already exists
                existing = next((i for i in book.identifiers
                                 if (i.type or '').lower() == identifier_type.lower()), None)
                if existing is not None:
                    current = str(existing.val).strip() if existing.val is not None else ''
                    if identifier_type in EXACT_IDENTIFIERS and current:
                        same = (_normalize_isbn(current) == _normalize_isbn(identifier_value)
                                if identifier_type == 'isbn' else current == identifier_value)
                        if not same:
                            log.info(f"[metadata] kept book {book.id}'s {identifier_type} {current}; "
                                     f"not replacing it with {identifier_value}")
                            continue
                    existing.val = identifier_value
                else:
                    new_identifier = db.Identifiers(identifier_value, identifier_type, book.id)
                    calibre_db_instance.session.add(new_identifier)
                    book.identifiers.append(new_identifier)
                updated = True
        
        # Handle cover image - only if enabled in settings
        if (cwa_settings.get('auto_metadata_update_cover', True) and 
            hasattr(metadata, 'cover') and metadata.cover):
            # TODO: Implement cover resolution checking for smart mode
            # For now, just apply the cover in normal mode
            if not use_smart_application:
                # Apply cover (implementation depends on how covers are handled in Calibre-Web)
                pass
        
        if updated:
            calibre_db_instance.session.commit()
            
        return updated
        
    except Exception as e:
        log.error(f"Error applying metadata to book {getattr(book, 'id', 'unknown')}: {e}")
        calibre_db_instance.session.rollback()
        return False


def _parse_metadata_providers_enabled(raw_value):
    """Lightweight parser for metadata_providers_enabled without importing cwa_functions."""
    try:
        if raw_value is None:
            return {}
        if isinstance(raw_value, bytes):
            raw_value = raw_value.decode('utf-8', errors='ignore')
        if isinstance(raw_value, str):
            s = raw_value.strip()
            if not s:
                return {}
            if s.startswith("'") and s.endswith("'"):
                s = s[1:-1]
            if not s:
                return {}
            data = json.loads(s)
            return data if isinstance(data, dict) else {}
        if isinstance(raw_value, dict):
            return raw_value
        return {}
    except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
        return {}
