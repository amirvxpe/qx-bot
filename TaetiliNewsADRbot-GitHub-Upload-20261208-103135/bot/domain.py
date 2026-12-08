import hashlib
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import jdatetime
from pydantic import BaseModel, ConfigDict, Field, field_validator

TEHRAN = ZoneInfo("Asia/Tehran")
PROVINCES = (
    "آذربایجان شرقی",
    "آذربایجان غربی",
    "اردبیل",
    "اصفهان",
    "البرز",
    "ایلام",
    "بوشهر",
    "تهران",
    "چهارمحال و بختیاری",
    "خراسان جنوبی",
    "خراسان رضوی",
    "خراسان شمالی",
    "خوزستان",
    "زنجان",
    "سمنان",
    "سیستان و بلوچستان",
    "فارس",
    "قزوین",
    "قم",
    "کردستان",
    "کرمان",
    "کرمانشاه",
    "کهگیلویه و بویراحمد",
    "گلستان",
    "گیلان",
    "لرستان",
    "مازندران",
    "مرکزی",
    "هرمزگان",
    "همدان",
    "یزد",
)
SECTORS = {
    "school": "مدارس",
    "university": "دانشگاه‌ها",
    "office": "ادارات",
    "bank": "بانک‌ها",
    "exam": "امتحانات",
}
STATUSES = {
    "closed": "🔴 تعطیل",
    "remote": "🟠 غیرحضوری",
    "open": "🟢 دایر / تکذیب تعطیلی",
    "delayed": "🟡 شروع با تأخیر",
}
SHIFTS = {"all": "همهٔ نوبت‌ها", "morning": "صبح", "afternoon": "عصر", "evening": "شب"}
AUDIENCES = {
    "all": "همهٔ مقاطع / مشمولان",
    "kindergarten": "مهدکودک و پیش‌دبستانی",
    "primary": "ابتدایی",
    "secondary": "متوسطه",
    "special": "آموزش استثنایی",
    "other": "گروه خاص (طبق شرح)",
}


def now_utc() -> datetime:
    return datetime.now(UTC)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(
        str.maketrans("يك۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "یک01234567890123456789")
    )
    text = re.sub(r"[\u200c\u200d\u200e\u200f\u202a-\u202e\u2066-\u2069ـ]", " ", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(text: str) -> str:
    text = re.sub(r"(?:https?://|t\.me/|@)\S+", "", text)
    return digest(normalize(text))


def clean_text(text: str) -> str:
    """Plain text only; remove handles/URLs, not human-readable source attribution."""
    text = re.sub(r"(?:https?://|t\.me/|@)\S+", "", text)
    return re.sub(r"[\u202a-\u202e\u2066-\u2069]", "", text).strip()


def jalali(day: date) -> str:
    return jdatetime.date.fromgregorian(date=day).strftime("%Y/%m/%d")


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    province: str
    city: str = Field(max_length=70, description="Empty means whole province, not unspecified city")
    day: date
    sector: Literal["school", "university", "office", "bank", "exam"]
    status: Literal["closed", "remote", "open", "delayed"]
    shift: Literal["all", "morning", "afternoon", "evening"]
    audience: Literal["all", "kindergarten", "primary", "secondary", "special", "other"]
    scope: str = Field(max_length=160, description="Exact restrictions/exceptions; empty for all")
    details: str = Field(min_length=3, max_length=650)
    evidence: str = Field(min_length=8, max_length=1200)

    @field_validator("province")
    @classmethod
    def known_province(cls, value: str) -> str:
        matching = {normalize(p): p for p in PROVINCES}
        if normalize(value) not in matching:
            raise ValueError("Unknown province")
        return matching[normalize(value)]

    @property
    def key(self) -> str:
        return digest(
            "|".join(
                normalize(x)
                for x in (
                    self.province,
                    self.city,
                    self.day.isoformat(),
                    self.sector,
                    self.shift,
                    self.audience,
                    self.scope,
                )
            )
        )


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claims: list[Claim] = Field(max_length=24)


def validate_evidence(claim: Claim, text: str, published: datetime) -> bool:
    # Model output is untrusted. Reject invented quotes and implausible dates.
    return (
        len(normalize(claim.evidence)) >= 8
        and normalize(claim.evidence) in normalize(text)
        and published.astimezone(TEHRAN).date() - timedelta(days=1)
        <= claim.day
        <= published.astimezone(TEHRAN).date() + timedelta(days=7)
        and not re.search(r"https?://|@\w", claim.city + claim.scope + claim.details)
    )


def relevant(text: str) -> bool:
    t = normalize(text)
    return any(
        x in t for x in ("تعطیل", "غیرحضوری", "غیر حضوری", "تاخیر", "تأخیر", "دایر", "لغو امتحان")
    )
