from pydantic import BaseModel, Field, validator, EmailStr
from datetime import date, datetime
from typing import Optional
import re

class UserCreate(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=6)
    role: str = Field("agent", description="agent or admin")

    @validator('username')
    def username_alphanumeric(cls, v):
        if not v.replace('_', '').replace('-', '').isalnum():
            raise ValueError('Le nom d\'utilisateur doit être alphanumérique')
        return v

    @validator('role')
    def validate_role(cls, v):
        if v not in {"admin", "agent"}:
            raise ValueError("Le rôle doit être 'admin' ou 'agent'")
        return v

class ClientCreate(BaseModel):
    # --- Informations Personnelles ---
    full_name: str = Field(..., min_length=3, max_length=100)
    date_of_birth: Optional[date] = Field(None, description="Date de naissance (obligatoire pour les particuliers)")
    national_id: str = Field(..., min_length=4, max_length=20, description="CIN ou Passeport")
    phone_number: Optional[str] = Field(None, min_length=10)
    email: Optional[EmailStr] = None

    # --- Localisation ---
    address: Optional[str] = Field(None, max_length=500)
    city: Optional[str] = Field(None, max_length=100)
    region: Optional[str] = Field(None, max_length=100)
    postal_code: Optional[str] = Field(None, max_length=20)
    country: str = Field("Tunisia", max_length=100)

    # --- Informations Bancaires & Professionnelles ---
    client_type: str = Field(..., description="Individual or Corporate")
    account_number: Optional[str] = Field(None, max_length=50)
    account_balance: float = Field(0.0, ge=0)
    credit_score: int = Field(..., ge=0, le=850)
    # ge=0: Unemployed/Students may have income=0; flagged separately in the warehouse
    income: float = Field(..., ge=0)
    employment_status: str
    employer_name: Optional[str] = Field(None, max_length=200)
    occupation: Optional[str] = Field(None, max_length=100)

    status: str = Field("Active")
    notes: Optional[str] = Field(None, max_length=1000)

    @validator('full_name')
    def validate_name(cls, v):
        # Allow letters, spaces, accents, and common corporate name chars (-, &, ., ', ,)
        if not re.match(r"^[a-zA-Z0-9\sÀ-ÿ\-&.',()/]+$", v):
            raise ValueError("Le nom contient des caractères non autorisés.")
        return v.strip()

    @validator('date_of_birth')
    def validate_majority(cls, v):
        if v is None:
            return v  # Corporate/legal entities may not have a personal DOB
        today = date.today()
        age = today.year - v.year - ((today.month, today.day) < (v.month, v.day))
        if age < 18:
            raise ValueError("Le client doit être majeur (minimum 18 ans).")
        return v

    @validator('national_id')
    def validate_cin_format(cls, v):
        if not re.match(r'^[A-Z0-9]+$', v.upper()):
            raise ValueError("Le CIN doit être alphanumérique (Lettres et Chiffres uniquement).")
        return v.upper()

    @validator('client_type')
    def validate_types(cls, v):
        allowed = ["Individual", "Corporate"]
        if v not in allowed:
            raise ValueError(f"Le type doit être : {', '.join(allowed)}")
        return v

    @validator('employment_status')
    def validate_emp_status(cls, v):
        allowed = ["Employed", "Self-Employed", "Unemployed", "Retired", "Student"]
        if v not in allowed:
            raise ValueError(f"Statut professionnel invalide. Choisissez parmi : {', '.join(allowed)}")
        return v

    @validator('status')
    def validate_status(cls, v):
        allowed = ["Active", "Inactive", "Suspended"]
        if v not in allowed:
            raise ValueError(f"Statut invalide. Choisissez parmi : {', '.join(allowed)}")
        return v


class ClientUpdate(BaseModel):
    """All fields optional for PATCH-style updates."""
    full_name: Optional[str] = Field(None, min_length=3, max_length=100)
    phone_number: Optional[str] = Field(None, max_length=30)
    email: Optional[EmailStr] = None
    address: Optional[str] = Field(None, max_length=500)
    city: Optional[str] = Field(None, max_length=100)
    region: Optional[str] = Field(None, max_length=100)
    postal_code: Optional[str] = Field(None, max_length=20)
    country: Optional[str] = Field(None, max_length=100)
    account_balance: Optional[float] = Field(None, ge=0)
    credit_score: Optional[int] = Field(None, ge=0, le=850)
    income: Optional[float] = Field(None, gt=0)
    employment_status: Optional[str] = None
    employer_name: Optional[str] = Field(None, max_length=200)
    occupation: Optional[str] = Field(None, max_length=100)
    status: Optional[str] = None
    notes: Optional[str] = Field(None, max_length=1000)

    @validator('employment_status')
    def validate_emp_status(cls, v):
        if v is None:
            return v
        allowed = ["Employed", "Self-Employed", "Unemployed", "Retired", "Student"]
        if v not in allowed:
            raise ValueError(f"Statut professionnel invalide. Choisissez parmi : {', '.join(allowed)}")
        return v

    @validator('status')
    def validate_status(cls, v):
        if v is None:
            return v
        allowed = ["Active", "Inactive", "Suspended"]
        if v not in allowed:
            raise ValueError(f"Statut invalide. Choisissez parmi : {', '.join(allowed)}")
        return v


class ClientResponse(BaseModel):
    id: int
    full_name: str
    date_of_birth: Optional[date] = None
    national_id: Optional[str] = None
    phone_number: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    region: Optional[str] = None
    postal_code: Optional[str] = None
    country: Optional[str] = None
    client_type: str
    account_number: Optional[str] = None
    account_balance: Optional[float] = None
    credit_score: Optional[int] = None
    income: Optional[float] = None
    employment_status: Optional[str] = None
    employer_name: Optional[str] = None
    occupation: Optional[str] = None
    status: Optional[str] = None
    notes: Optional[str] = None
    registration_date: Optional[datetime] = None

    class Config:
        from_attributes = True


class LoanCreate(BaseModel):
    client_id: int = Field(..., gt=0)
    amount: float = Field(..., gt=0)


class AuditLogResponse(BaseModel):
    id: int
    user_id: Optional[int]
    action: str
    details: Optional[str]
    timestamp: Optional[datetime]

    class Config:
        from_attributes = True
