"""Request bodies."""
from pydantic import BaseModel, Field, EmailStr
from typing import Optional
from farmhand import config as cfg

class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    name: str = Field(..., min_length=1, max_length=cfg.MAX_NAME)

class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)

class AuthOut(BaseModel):
    token: str
    user: dict

class GoogleIdTokenIn(BaseModel):
    id_token: str = Field(..., min_length=10, max_length=4096)

class GoogleSessionIn(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=1024)

class FarmIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=cfg.MAX_NAME)
    location: Optional[str] = Field(None, max_length=cfg.MAX_NAME)
    size_acres: Optional[float] = Field(None, ge=0)
    description: Optional[str] = Field(None, max_length=cfg.MAX_TEXT)
    currency: Optional[str] = Field(None, max_length=8)
    default_unit: Optional[str] = Field(None, max_length=24)

class FarmUpdateIn(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=cfg.MAX_NAME)
    location: Optional[str] = Field(None, max_length=cfg.MAX_NAME)
    size_acres: Optional[float] = Field(None, ge=0)
    description: Optional[str] = Field(None, max_length=cfg.MAX_TEXT)
    currency: Optional[str] = Field(None, max_length=8)
    default_unit: Optional[str] = Field(None, max_length=24)
    logo: Optional[str] = Field(None, max_length=cfg.MAX_B64_IMAGE)

class UserSettingsIn(BaseModel):
    primary_currency: Optional[str] = Field(None, max_length=8)
    picture: Optional[str] = Field(None, max_length=cfg.MAX_B64_IMAGE)
    background_image: Optional[str] = Field(None, max_length=cfg.MAX_B64_IMAGE)

class ProduceIn(BaseModel):
    farm_id: str = Field(..., max_length=64)
    name: str = Field(..., min_length=1, max_length=cfg.MAX_NAME)
    category: str = Field(..., min_length=1, max_length=64)
    quantity: float = Field(..., ge=0)
    unit: Optional[str] = Field(None, max_length=24)
    low_stock_threshold: Optional[float] = Field(0, ge=0)
    notes: Optional[str] = Field(None, max_length=cfg.MAX_TEXT)

class SellerIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=cfg.MAX_NAME)
    contact: Optional[str] = Field(None, max_length=cfg.MAX_NAME)
    location: Optional[str] = Field(None, max_length=cfg.MAX_NAME)
    currency: Optional[str] = Field(None, max_length=8)

class SellerCurrencyIn(BaseModel):
    currency: str = Field(..., max_length=8)

class SaleIn(BaseModel):
    farm_id: str = Field(..., max_length=64)
    produce_id: str = Field(..., max_length=64)
    seller_id: str = Field(..., max_length=64)
    quantity: float
    rate: float  # per unit
    notes: Optional[str] = Field(None, max_length=cfg.MAX_TEXT)

class SaleUpdateIn(BaseModel):
    quantity: Optional[float] = Field(None, gt=0)
    rate: Optional[float] = Field(None, gt=0)
    notes: Optional[str] = Field(None, max_length=cfg.MAX_TEXT)

class VoidIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=200)

class ProduceUpdateIn(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=cfg.MAX_NAME)
    category: Optional[str] = Field(None, min_length=1, max_length=64)
    quantity: Optional[float] = Field(None, ge=0)          # set stock to an exact count
    unit: Optional[str] = Field(None, min_length=1, max_length=24)
    low_stock_threshold: Optional[float] = Field(None, ge=0)
    notes: Optional[str] = Field(None, max_length=cfg.MAX_TEXT)

class RestockIn(BaseModel):
    quantity: float = Field(..., gt=0)
    note: Optional[str] = Field(None, max_length=200)

class InvestmentIn(BaseModel):
    farm_id: str = Field(..., max_length=64)
    category: str = Field(..., min_length=1, max_length=64)
    amount: float = Field(..., gt=0)
    currency: Optional[str] = Field(None, max_length=8)
    description: Optional[str] = Field(None, max_length=cfg.MAX_TEXT)

class PostIn(BaseModel):
    content: str = Field(..., min_length=1, max_length=cfg.MAX_TEXT)
    image_base64: Optional[str] = Field(None, max_length=cfg.MAX_B64_IMAGE)

class ForgotPasswordIn(BaseModel):
    email: EmailStr

class ResetPasswordIn(BaseModel):
    email: EmailStr
    code: str = Field(..., min_length=6, max_length=6)
    new_password: str = Field(..., min_length=8, max_length=128)

class ChangePasswordIn(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)

class DeleteAccountIn(BaseModel):
    password: Optional[str] = Field(None, max_length=128)  # required for email accounts
    confirm: str = Field(..., max_length=16)               # must be "DELETE"

class ReportIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=64)
    details: Optional[str] = Field(None, max_length=1000)

class ChatIn(BaseModel):
    session_id: Optional[str] = Field(None, max_length=128)
    message: str = Field(..., min_length=1, max_length=cfg.MAX_TEXT)
    image_base64: Optional[str] = Field(None, max_length=cfg.MAX_B64_IMAGE)
