from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from bot.domain import (
    PROVINCES,
    Claim,
    clean_text,
    content_hash,
    jalali,
    normalize,
    now_utc,
    relevant,
    validate_evidence,
)


def test_provinces():
    assert len(PROVINCES) == len(set(PROVINCES)) == 31


def test_normalization():
    assert normalize("تهران\u200c تعطيل ۱۴۰۵") == "تهران تعطیل 1405"
    assert content_hash("مدارس تعطیل @channel") == content_hash("مدارس تعطیل https://t.me/other")


def test_clean_handles_not_attribution():
    assert clean_text("منبع: ایرنا @foo https://t.me/x").strip() == "منبع: ایرنا"


def test_jalali():
    assert jalali(date(2025, 3, 21)) == "1404/01/01"


def test_evidence_validation(claim):
    assert validate_evidence(claim, claim.evidence, now_utc())
    assert not validate_evidence(claim, "تهران فردا تعطیل میشه؟", now_utc())
    future = claim.model_copy(update={"day": now_utc().date() + timedelta(days=20)})
    assert not validate_evidence(future, future.evidence, now_utc())
    invisible = claim.model_copy(update={"evidence": "\u200c" * 12})
    assert not validate_evidence(invisible, claim.evidence, now_utc())


def test_unknown_province_and_invalid_status(claim):
    payload = claim.model_dump()
    payload["province"] = "مریخ"
    with pytest.raises(ValidationError):
        Claim.model_validate(payload)
    payload["province"] = "تهران"
    payload["status"] = "probably"
    with pytest.raises(ValidationError):
        Claim.model_validate(payload)


def test_semantic_scope_distinction(claim):
    assert claim.key != claim.model_copy(update={"city": ""}).key
    assert claim.key != claim.model_copy(update={"shift": "afternoon"}).key
    assert claim.key != claim.model_copy(update={"audience": "primary"}).key
    assert claim.key == claim.model_copy(update={"status": "closed"}).key


@pytest.mark.parametrize(
    "text", ["مدارس غیرحضوری شد", "تعطیلی تکذیب شد", "ادارات دایر هستند", "شروع با تأخیر"]
)
def test_relevance(text):
    assert relevant(text)
