"""
tests/unit/test_email_extractor.py
Unit tests for multi-stage email extraction pipeline.
"""
import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from app.modules.scraper.email_extractor import (
    _extract_emails_from_soup,
    _is_valid_email,
    _select_primary,
    _is_generic_and_others_exist,
    extract_domain,
    EMAIL_REGEX,
)


class TestEmailValidation:
    def test_valid_email(self):
        assert _is_valid_email("hello@example.com") is True

    def test_valid_email_subdomain(self):
        assert _is_valid_email("team@mail.agency.co.uk") is True

    def test_invalid_no_at(self):
        assert _is_valid_email("notanemail") is False

    def test_invalid_no_domain(self):
        assert _is_valid_email("user@") is False

    def test_invalid_image_extension(self):
        assert _is_valid_email("image@site.png") is False

    def test_invalid_too_long(self):
        assert _is_valid_email("a" * 250 + "@b.com") is False

    def test_empty_string(self):
        assert _is_valid_email("") is False


class TestSelectPrimary:
    def test_prefers_contact_prefix(self):
        emails = {"random@ex.com", "contact@ex.com", "info@ex.com"}
        assert _select_primary(emails) == "contact@ex.com"

    def test_prefers_hello(self):
        emails = {"sales@ex.com", "hello@ex.com"}
        assert _select_primary(emails) == "hello@ex.com"

    def test_filters_noreply_when_alternatives(self):
        emails = {"noreply@ex.com", "team@ex.com"}
        result = _select_primary(emails)
        assert result == "team@ex.com"

    def test_returns_noreply_when_only_option(self):
        emails = {"noreply@ex.com"}
        result = _select_primary(emails)
        assert result == "noreply@ex.com"

    def test_empty_set(self):
        assert _select_primary(set()) is None

    def test_single_email(self):
        assert _select_primary({"only@ex.com"}) == "only@ex.com"


class TestEmailRegex:
    def test_extracts_basic_email(self):
        text = "Contact us at info@example.com for more details"
        matches = EMAIL_REGEX.findall(text)
        assert "info@example.com" in matches

    def test_extracts_multiple_emails(self):
        text = "Email hello@foo.com or sales@bar.co.uk"
        matches = EMAIL_REGEX.findall(text)
        assert len(matches) == 2

    def test_ignores_image_urls(self):
        text = "background: url(image@2x.png)"
        matches = EMAIL_REGEX.findall(text)
        # Should not match image paths
        assert not any("png" in m for m in matches)

    def test_extracts_from_mailto(self):
        html = '<a href="mailto:contact@agency.com?subject=Hello">Contact</a>'
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")
        found = _extract_emails_from_soup(soup)
        assert "contact@agency.com" in found


class TestDomainExtraction:
    def test_simple_domain(self):
        from app.modules.scraper.lead_service import extract_domain
        assert extract_domain("https://apexdigital.io") == "apexdigital.io"

    def test_strips_www(self):
        from app.modules.scraper.lead_service import extract_domain
        result = extract_domain("https://www.myagency.com/about")
        assert result == "myagency.com"

    def test_handles_subdomain(self):
        from app.modules.scraper.lead_service import extract_domain
        result = extract_domain("https://app.agency.co.uk")
        assert result == "agency.co.uk"
