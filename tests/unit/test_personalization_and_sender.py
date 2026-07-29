"""
tests/unit/test_personalization_and_sender.py
Unit tests for AI email personalization and sender rate limiting.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


class TestPersonalization:
    """Tests for cold email generation."""

    @pytest.mark.asyncio
    async def test_fallback_subjects_generated(self):
        from app.modules.ai_engine.personalization import _fallback_subjects
        subjects = _fallback_subjects("Apex Digital")
        assert len(subjects) == 5
        assert all(isinstance(s, str) for s in subjects)
        assert all(len(s) > 0 for s in subjects)

    @pytest.mark.asyncio
    async def test_followup_subjects_all_steps(self):
        from app.modules.ai_engine.personalization import _generate_followup_subjects
        for step in [1, 2, 3]:
            subjects = await _generate_followup_subjects("TestCo", step)
            assert len(subjects) == 5
            assert all(isinstance(s, str) and len(s) > 0 for s in subjects)

    @pytest.mark.asyncio
    async def test_generate_cold_email_structure(self):
        mock_body = "Noticed you specialize in SEO. We help agencies like yours..."
        mock_subjects = '{"subjects": ["Test sub 1", "Test sub 2", "Test sub 3", "Test sub 4", "Test sub 5"]}'

        with patch("app.modules.ai_engine.personalization.call_ai",
                   new=AsyncMock(return_value=mock_body)), \
             patch("app.modules.ai_engine.personalization.call_ai_json",
                   new=AsyncMock(return_value={"subjects": ["Test sub 1", "Test sub 2", "Test sub 3", "Test sub 4", "Test sub 5"]})):
            from app.modules.ai_engine.personalization import generate_cold_email
            result = await generate_cold_email(
                company_name="Apex Digital",
                website_url="https://apexdigital.io",
                services_scraped=["SEO", "PPC"],
                country="USA",
            )

        assert result.body == mock_body
        assert len(result.subjects) == 5
        assert result.selected_subject in result.subjects
        assert 1 <= result.subject_variant <= 5

    @pytest.mark.asyncio
    async def test_generate_followup_uses_correct_step(self):
        mock_body = "Just circling back on my last note..."

        with patch("app.modules.ai_engine.personalization.call_ai",
                   new=AsyncMock(return_value=mock_body)):
            from app.modules.ai_engine.personalization import generate_followup_email
            result = await generate_followup_email(
                company_name="TestCo",
                country="UK",
                services_scraped=["Social Media"],
                followup_step=1,
            )

        assert result.body == mock_body
        assert len(result.subjects) == 5


class TestEmailSenderRateLimiting:
    """Tests for daily send limit enforcement."""

    @pytest.mark.asyncio
    async def test_can_send_when_under_limit(self):
        mock_redis = AsyncMock()
        mock_redis.get.return_value = b"5"  # 5 sent today

        from app.modules.email_agent.sender import EmailSender
        sender = EmailSender(mock_redis)

        with patch.object(sender, "get_daily_sent_count", return_value=5):
            assert await sender.can_send_today() is True

    @pytest.mark.asyncio
    async def test_cannot_send_when_at_limit(self):
        mock_redis = AsyncMock()

        from app.modules.email_agent.sender import EmailSender
        from app.core.config import settings
        sender = EmailSender(mock_redis)

        with patch.object(sender, "get_daily_sent_count", return_value=settings.EMAIL_DAILY_LIMIT):
            assert await sender.can_send_today() is False

    @pytest.mark.asyncio
    async def test_daily_count_from_redis(self):
        mock_redis = AsyncMock()
        mock_redis.get.return_value = b"12"

        from app.modules.email_agent.sender import EmailSender
        sender = EmailSender(mock_redis)
        count = await sender.get_daily_sent_count()
        assert count == 12

    @pytest.mark.asyncio
    async def test_daily_count_zero_when_no_key(self):
        mock_redis = AsyncMock()
        mock_redis.get.return_value = None

        from app.modules.email_agent.sender import EmailSender
        sender = EmailSender(mock_redis)
        count = await sender.get_daily_sent_count()
        assert count == 0

    def test_body_hash_is_deterministic(self):
        from app.modules.email_agent.sender import EmailSender
        mock_redis = AsyncMock()
        sender = EmailSender(mock_redis)

        body = "Hello, this is a test email body."
        h1 = sender.compute_body_hash(body)
        h2 = sender.compute_body_hash(body)
        assert h1 == h2
        assert len(h1) == 64

    def test_different_bodies_different_hash(self):
        from app.modules.email_agent.sender import EmailSender
        mock_redis = AsyncMock()
        sender = EmailSender(mock_redis)
        assert sender.compute_body_hash("body one") != sender.compute_body_hash("body two")

    def test_unsubscribe_link_in_plain_body(self):
        from app.modules.email_agent.sender import EmailSender
        mock_redis = AsyncMock()
        sender = EmailSender(mock_redis)
        result = sender._add_footer_plain("Main body content", "https://unsub.url/token", "Alice")
        assert "Hi Alice," in result
        assert "Main body content" in result
        assert "https://unsub.url/token" in result
        assert "FBIP" in result

    def test_html_email_has_tracking_pixel(self):
        from app.modules.email_agent.sender import EmailSender
        mock_redis = AsyncMock()
        sender = EmailSender(mock_redis)
        html = sender._build_html(
            "Test body", "https://unsub.url", "https://track.url", "Bob"
        )
        assert "https://track.url" in html
        assert "width=\"1\"" in html
        assert "Hi Bob," in html
        assert "https://unsub.url" in html
