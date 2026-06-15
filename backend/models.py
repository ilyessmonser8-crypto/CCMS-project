from sqlalchemy import Column, Integer, String, Float, ForeignKey, Date, DateTime, Boolean
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True)
    hashed_pw = Column(String, name="hashed_pw")
    role = Column(String, default="agent") # 'agent' ou 'admin'

class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    action = Column(String)
    details = Column(String)
    timestamp = Column(DateTime(timezone=True), server_default=func.now())

class Client(Base):
    __tablename__ = "clients"
    id = Column(Integer, primary_key=True, index=True)
    # Basic Information
    full_name = Column(String, nullable=False)
    date_of_birth = Column(Date)
    national_id = Column(String, unique=True, index=True)
    phone_number = Column(String)
    email = Column(String, unique=True, index=True)
    
    # Address Information
    address = Column(String)
    city = Column(String)
    region = Column(String)
    postal_code = Column(String)
    country = Column(String, default="Tunisia")
    
    # Banking Information
    client_type = Column(String, nullable=False)  # Individual, Corporate
    account_number = Column(String, unique=True, index=True)
    account_balance = Column(Float, default=0.0)
    credit_score = Column(Integer)  # 0-850 scale
    income = Column(Float)
    employment_status = Column(String)  # Employed, Self-Employed, Unemployed, Retired, Student
    employer_name = Column(String)
    occupation = Column(String)
    
    # Status & Metadata
    status = Column(String, default="Active")  # Active, Inactive, Suspended
    registration_date = Column(DateTime(timezone=True), server_default=func.now())
    last_updated = Column(DateTime(timezone=True), onupdate=func.now())
    notes = Column(String)  # Internal notes
    
    loans = relationship("Loan", back_populates="client")

class Loan(Base):
    __tablename__ = "loans"
    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(Integer, ForeignKey("clients.id"))
    amount = Column(Float)
    status = Column(String)
    probability_of_default = Column(Float)
    loss_given_default = Column(Float)
    exposure_at_default = Column(Float)
    expected_loss = Column(Float)
    model_version = Column(String)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    client = relationship("Client", back_populates="loans")
