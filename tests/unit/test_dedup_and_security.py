"""
tests/unit/test_dedup_and_security.py
Unit tests for deduplication hashing, security utilities, and state machine.
"""
import pytest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from app.modules.scraper.lead_service import compute_dedup_hash
from app.core.security import (
    hash_password,
    verify_password,
    create_access_token,
    decode_token,
    generate_unsubscribe_token,
    verify_unsubscribe_token,
    UserRole,
    has_permission,
)


class TestDedupHash:
    def test_same_inputs_same_hash(self):
        h1 = compute_dedup_hash("example.com", "hello@example.com")
        h2 = compute_dedup_hash("example.com", "hello@example.com")
        assert h1 == h2

    def test_case_insensitive(self):
        h1 = compute_dedup_hash("Example.COM", "Hello@Example.COM")
        h2 = compute_dedup_hash("example.com", "hello@example.com")
        assert h1 == h2

    def test_different_emails_different_hash(self):
        h1 = compute_dedup_hash("example.com", "hello@example.com")
        h2 = compute_dedup_hash("example.com", "sales@example.com")
        assert h1 != h2

    def test_no_email_uses_domain_only(self):
        h1 = compute_dedup_hash("example.com", None)
        h2 = compute_dedup_hash("example.com", "")
        assert h1 == h2

    def test_returns_64_char_hex(self):
        h = compute_dedup_hash("domain.com", "e@d.com")
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)


class TestPasswordHashing:
    def test_hash_and_verify(self):
        password = "SecurePass123!"
        hashed = hash_password(password)
        assert verify_password(password, hashed)

    def test_wrong_password_fails(self):
        hashed = hash_password("correct-password")
        assert not verify_password("wrong-password", hashed)

    def test_hash_is_not_plaintext(self):
        password = "MyPassword"
        hashed = hash_password(password)
        assert hashed != password
        assert len(hashed) > 20


class TestJWT:
    def test_create_and_decode_token(self):
        token = create_access_token(subject="user@test.com", role=UserRole.ADMIN)
        payload = decode_token(token)
        assert payload["sub"] == "user@test.com"
        assert payload["role"] == "admin"
        assert payload["type"] == "access"

    def test_invalid_token_raises(self):
        from jose import JWTError
        with pytest.raises(JWTError):
            decode_token("not.a.valid.token")

    def test_token_has_jti(self):
        token = create_access_token(subject="test@test.com", role=UserRole.READ_ONLY)
        payload = decode_token(token)
        assert "jti" in payload


class TestRBAC:
    def test_admin_has_all_permissions(self):
        assert has_permission(UserRole.ADMIN, "leads:read")
        assert has_permission(UserRole.ADMIN, "leads:write")
        assert has_permission(UserRole.ADMIN, "*")

    def test_read_only_cannot_write(self):
        assert has_permission(UserRole.READ_ONLY, "leads:read")
        assert not has_permission(UserRole.READ_ONLY, "leads:write")
        assert not has_permission(UserRole.READ_ONLY, "*")

    def test_campaign_manager_permissions(self):
        assert has_permission(UserRole.CAMPAIGN_MANAGER, "campaigns:write")
        assert has_permission(UserRole.CAMPAIGN_MANAGER, "analytics:read")
        assert not has_permission(UserRole.CAMPAIGN_MANAGER, "*")


class TestUnsubscribeToken:
    def test_generate_and_verify(self):
        token = generate_unsubscribe_token("test@example.com", "lead-123")
        assert verify_unsubscribe_token("test@example.com", "lead-123", token)

    def test_wrong_email_fails(self):
        token = generate_unsubscribe_token("real@example.com", "lead-123")
        assert not verify_unsubscribe_token("fake@example.com", "lead-123", token)

    def test_wrong_lead_id_fails(self):
        token = generate_unsubscribe_token("test@example.com", "lead-real")
        assert not verify_unsubscribe_token("test@example.com", "lead-fake", token)

    def test_tampered_token_fails(self):
        token = generate_unsubscribe_token("test@example.com", "lead-123")
        tampered = token[:-4] + "0000"
        assert not verify_unsubscribe_token("test@example.com", "lead-123", tampered)


class TestFollowupEvaluator:
    """Test the follow-up state machine evaluation logic."""

    def _make_campaign(self, step: int, days_ago: int, status: str = "awaiting_reply"):
        from unittest.mock import MagicMock
        campaign = MagicMock()
        campaign.current_step = step
        campaign.status = status
        campaign.last_contacted_at = datetime.now(tz=timezone.utc) - timedelta(days=days_ago)
        return campaign

    def test_no_action_before_day4(self):
        from app.modules.followup.evaluator import FollowupEvaluator
        evaluator = FollowupEvaluator(MagicMock())
        campaign = self._make_campaign(step=1, days_ago=3)
        assert evaluator._evaluate_campaign(campaign) is None

    def test_followup1_due_at_day4(self):
        from app.modules.followup.evaluator import FollowupEvaluator
        evaluator = FollowupEvaluator(MagicMock())
        campaign = self._make_campaign(step=1, days_ago=4)
        assert evaluator._evaluate_campaign(campaign) == 2

    def test_followup2_due_at_day8(self):
        from app.modules.followup.evaluator import FollowupEvaluator
        evaluator = FollowupEvaluator(MagicMock())
        campaign = self._make_campaign(step=2, days_ago=8)
        assert evaluator._evaluate_campaign(campaign) == 3

    def test_followup3_due_at_day12(self):
        from app.modules.followup.evaluator import FollowupEvaluator
        evaluator = FollowupEvaluator(MagicMock())
        campaign = self._make_campaign(step=3, days_ago=12)
        assert evaluator._evaluate_campaign(campaign) == 4

    def test_mark_cold_at_day13(self):
        from app.modules.followup.evaluator import FollowupEvaluator
        evaluator = FollowupEvaluator(MagicMock())
        campaign = self._make_campaign(step=4, days_ago=13)
        assert evaluator._evaluate_campaign(campaign) == -1

    def test_interested_campaign_ignored(self):
        from app.modules.followup.evaluator import FollowupEvaluator
        evaluator = FollowupEvaluator(MagicMock())
        campaign = self._make_campaign(step=1, days_ago=10, status="interested")
        assert evaluator._evaluate_campaign(campaign) is None

    def test_unsubscribed_campaign_ignored(self):
        from app.modules.followup.evaluator import FollowupEvaluator
        evaluator = FollowupEvaluator(MagicMock())
        campaign = self._make_campaign(step=2, days_ago=10, status="unsubscribed")
        assert evaluator._evaluate_campaign(campaign) is None
