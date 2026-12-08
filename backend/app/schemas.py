from decimal import Decimal
from enum import StrEnum
import re
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Condition(StrEnum):
    CLOSE_BELOW = "CLOSE_BELOW"
    CLOSE_ABOVE = "CLOSE_ABOVE"
    CROSSING_DOWN = "CROSSING_DOWN"
    CROSSING_UP = "CROSSING_UP"


class Frequency(StrEnum):
    ONCE = "ONCE"
    RECURRING = "RECURRING"


Email = Annotated[str, Field(min_length=3, max_length=254)]
Password = Annotated[SecretStr, Field(min_length=12, max_length=128)]
ExistingPassword = Annotated[SecretStr, Field(min_length=1, max_length=128)]
Token = Annotated[SecretStr, Field(min_length=24, max_length=128)]
Timezone = Annotated[str, Field(min_length=1, max_length=80)]


def normalize_email(value):
    value = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", value, re.ASCII):
        raise ValueError("Enter a valid email address.")
    return value


class EmailBody(Input):
    email: Email

    @field_validator("email")
    @classmethod
    def normalize(cls, value):
        return normalize_email(value)


class Credentials(EmailBody):
    password: ExistingPassword


class Registration(EmailBody):
    password: Password
    invite: Token


class PasswordChange(Input):
    current_password: ExistingPassword
    new_password: Password


class ResetConfirm(Input):
    token: Token
    password: Password


class ConfirmPassword(Input):
    password: ExistingPassword


class Preferences(Input):
    timezone: Timezone

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Enter an IANA timezone, such as Australia/Brisbane.") from None
        return value


class WebhookBody(Input):
    webhook_url: Annotated[SecretStr, Field(min_length=1, max_length=300)]


class InviteBody(Input):
    hours: int = Field(24, ge=1, le=168)


class UserStatus(Input):
    status: Literal["ACTIVE", "SUSPENDED"]


class MarketInput(Input):
    chart_symbol: Annotated[str, Field(max_length=80)] | None = None
    provider: Annotated[str, Field(max_length=16)] | None = None
    market_type: Annotated[str, Field(max_length=24)] | None = None
    instrument_id: Annotated[str, Field(max_length=48)] | None = None
    price_basis: Annotated[str, Field(max_length=12)] = "last"
    candle_alignment: Annotated[str, Field(max_length=12)] = "UTC"
    timeframe: Annotated[str, Field(min_length=1, max_length=8)]


class AlertInput(MarketInput):
    provider: Annotated[str, Field(min_length=1, max_length=16)]
    market_type: Annotated[str, Field(min_length=1, max_length=24)]
    instrument_id: Annotated[str, Field(min_length=2, max_length=48)]
    target_price: Annotated[Decimal, Field(gt=0, max_digits=38, decimal_places=18)]
    condition: Condition
    frequency: Frequency = Frequency.ONCE
    label: Annotated[str, Field(max_length=100)] | None = None

    @field_validator("target_price", mode="before")
    @classmethod
    def price_string(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r"\d{1,38}(?:\.\d{1,18})?", value, re.ASCII):
            raise ValueError("Send a positive decimal price as a string.")
        return value
