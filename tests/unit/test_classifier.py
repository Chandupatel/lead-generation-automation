"""
tests/unit/test_classifier.py
Unit tests for AI reply classifier — objection detection, auto-reply detection.
"""
import pytest
from unittest.mock import AsyncMock, patch

from app.modules.ai_engine.classifier import (
    _detect_objections,
    _is_aggressive_or_legal,
    classify_reply,
)
from app.db.models import ReplyClassificationEnum
from app.modules.email_agent.receiver import GmailReceiver


class TestObjectionDetection:
    def test_detects_pricing_objection(self):
        text = "This sounds expensive for our budget right now."
        objections = _detect_objections(text)
        assert "pricing" in objections

    def test_detects_trust_objection(self):
        text = "We've never heard of you before. Do you have any examples?"
        objections = _detect_objections(text)
        assert "trust" in objections

    def test_detects_capacity_objection(self):
        text = "We handle all development in-house already."
        objections = _detect_objections(text)
        assert "capacity" in objections

    def test_detects_timeline_objection(self):
        text = "Not right now, maybe next quarter."
        objections = _detect_objections(text)
        assert "timeline" in objections

    def test_detects_multiple_objections(self):
        text = "We already use another vendor and it's too expensive to switch."
        objections = _detect_objections(text)
        assert len(objections) >= 1

    def test_no_objections_in_positive_reply(self):
        text = "This sounds great! Let's set up a call."
        objections = _detect_objections(text)
        assert objections == []


class TestAggressiveDetection:
    def test_detects_legal_threat(self):
        assert _is_aggressive_or_legal("I will take legal action if you email me again.")

    def test_detects_attorney_mention(self):
        assert _is_aggressive_or_legal("Please have your attorney contact me.")

    def test_detects_harassment_claim(self):
        assert _is_aggressive_or_legal("This is harassment, I'm reporting you to the FTC.")

    def test_normal_reply_not_aggressive(self):
        assert not _is_aggressive_or_legal("Thanks for reaching out, not interested.")

    def test_polite_rejection_not_aggressive(self):
        assert not _is_aggressive_or_legal("We're not looking for this right now, but thanks!")


class TestAutoReplyDetection:
    def test_detects_out_of_office(self):
        receiver = GmailReceiver()
        headers = {}
        body = "I am currently out of the office and will return on Monday."
        assert receiver._is_auto_reply(headers, body)

    def test_detects_auto_submitted_header(self):
        receiver = GmailReceiver()
        headers = {"auto-submitted": "auto-replied"}
        body = "Some body"
        assert receiver._is_auto_reply(headers, body)

    def test_detects_vacation_message(self):
        receiver = GmailReceiver()
        headers = {}
        body = "I am currently on vacation and will be back next week."
        assert receiver._is_auto_reply(headers, body)

    def test_normal_reply_not_auto(self):
        receiver = GmailReceiver()
        headers = {}
        body = "Hi, thanks for reaching out. Let's chat!"
        assert not receiver._is_auto_reply(headers, body)

    def test_no_submit_header_not_auto(self):
        receiver = GmailReceiver()
        headers = {"auto-submitted": "no"}
        body = "Regular human reply"
        assert not receiver._is_auto_reply(headers, body)


@pytest.mark.asyncio
class TestClassifyReply:
    async def test_classifies_interested(self, mock_groq):
        mock_groq.return_value = '{"classification": "interested", "confidence": 0.92, "rationale": "Explicitly asked for a call"}'

        with patch("app.modules.ai_engine.classifier.call_ai_json",
                   new=AsyncMock(return_value={"classification": "interested", "confidence": 0.92, "rationale": "Explicitly asked for a call"})):
            result = await classify_reply("This sounds great! Let's set up a call this week.")

        assert result.classification == ReplyClassificationEnum.INTERESTED
        assert result.confidence > 0.7
        assert not result.needs_human_review

    async def test_flags_low_confidence_for_review(self, mock_groq):
        mock_groq.return_value = '{"classification": "interested", "confidence": 0.50, "rationale": "Unclear"}'

        with patch("app.modules.ai_engine.classifier.call_ai_json",
                   new=AsyncMock(return_value={"classification": "interested", "confidence": 0.50, "rationale": "Unclear"})):
            result = await classify_reply("Maybe... I'm not sure.")

        assert result.needs_human_review

    async def test_flags_aggressive_without_ai(self):
        result = await classify_reply("I will sue you if you email me again!")
        assert result.is_aggressive_or_legal
        assert result.needs_human_review
