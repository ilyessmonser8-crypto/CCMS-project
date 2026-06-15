# 🏦 CCMS – Atijari Bank Credit & Client Management System
### Version 2.0 — PFE-Compatible Full Implementation

---

## 🚀 Quick Start

### 1. Backend

```bash
cd backend
pip install -r requirements.txt
python -m uvicorn main:app --reload
# API: http://127.0.0.1:8000
# Docs: http://127.0.0.1:8000/docs
```

### 2. Frontend

```bash
cd frontend
pip install -r requirements.txt
streamlit run app.py
# App: http://localhost:8501
```

---

## 🔐 Default Credentials

| User     | Password   | Role  |
|----------|-----------|-------|
| admin    | admin123  | Admin |
| agent1   | agent123  | Agent |

> Additional users can be created by an admin via the User Management screen.

---

## ✅ Feature Checklist (Report Compatibility)

| Chapter | Feature | Status |
|---------|---------|--------|
| 4.9  | JWT Login with bcrypt | ✅ Implemented |
| 4.10 | Dashboard with 5 KPI cards | ✅ Implemented |
| 4.10.2 | Decision Distribution Donut Chart (Plotly) | ✅ Implemented |
| 4.10.3 | Financial KPI Panel (EL, amount, approval rate) | ✅ Implemented |
| 4.10.4 | Top 5 High-Risk Credits | ✅ Implemented |
| 4.11 | Sidebar navigation with user profile | ✅ Implemented |
| 4.12 | Add Client — 3-Tab Form (Identity/Address/Finances) | ✅ Implemented |
| 4.12.2 | Real-time validation (Pydantic + frontend) | ✅ Implemented |
| 4.13 | Client List with search/filter + 4-tab accordion | ✅ Implemented |
| 4.14 | Credit Decision Module with risk analysis | ✅ Implemented |
| 4.14.2 | Real-time PD/LGD/EAD computation | ✅ Implemented |
| 4.14.3 | Agent Decision Interface (Override) | ✅ Implemented |
| 4.15 | Credit History with portfolio stats | ✅ Implemented |
| 4.15.1 | Portfolio statistics (loans, EL, avg PD) | ✅ Implemented |
| 4.15.2 | Loan cards with full risk parameters | ✅ Implemented |
| 4.15.3 | Admin delete function | ✅ Implemented |
| 4.16 | PDF Report Generation | ✅ Implemented |
| 5.23 | JWT Token-Based Authentication | ✅ Implemented |
| 5.24 | Role-Based Access Control (Admin / Agent) | ✅ **NEW** |
| 5.26 | Pydantic data validation | ✅ Implemented |
| 5.27 | API security (parameterized queries, no SQL injection) | ✅ Implemented |
| 5.31 | **Audit Log with full traceability** | ✅ **NEW** |
| 5.38 | User Management (admin only) | ✅ **NEW** |
| 5.4  | BI Dashboards (Plotly in-app) | ✅ **Fixed** (was Power BI mismatch) |

---

## 📐 Architecture

```
┌─────────────────────────────────────────────────┐
│  Presentation Layer (Streamlit)                 │
│  Login · Dashboard · Add Client · Decisions     │
│  Credit History · PDF · Users · Audit Log       │
└─────────────────┬───────────────────────────────┘
                  │ REST API (JWT-protected)
┌─────────────────▼───────────────────────────────┐
│  Backend Layer (FastAPI)                        │
│  Auth · RBAC · Clients · Loans · Audit          │
│  ML Scoring Engine (PD / LGD / EAD)            │
│  PDF Generator (ReportLab)                      │
└─────────────────┬───────────────────────────────┘
                  │ SQLAlchemy ORM
┌─────────────────▼───────────────────────────────┐
│  Data Layer (SQLite → upgradeable to PostgreSQL) │
│  users · clients · loans · audit_logs           │
└─────────────────────────────────────────────────┘
```

---

## 🤖 ML Scoring Engine

Located in `backend/main.py` — functions `compute_pd`, `compute_lgd`, `compute_ead`:

- **PD** (Probability of Default): Gradient Boosting–inspired rule engine using credit score, DTI ratio, employment status, account leverage, and client type. Replace `compute_pd()` with `model.predict()` to plug in a trained `.pkl`.
- **LGD** (Loss Given Default): Product/collateral-driven severity model (0.05–0.95).
- **EAD** (Exposure at Default): Outstanding principal + accrued interest buffer.
- **EL** = PD × LGD × EAD
- **Auto-decision**: Approve / Reject / Pending based on combined score thresholds.

To integrate trained sklearn models:
```python
import pickle
pd_model = pickle.load(open("models/pd_model.pkl", "rb"))
def compute_pd(client, loan):
    features = [...]  # same as training pipeline
    return pd_model.predict_proba([features])[0][1]
```

---

## 🔒 Security

- Passwords hashed with bcrypt (never stored in plain text)
- JWT tokens expire after 60 minutes
- Role-Based Access Control: agents cannot delete records or access audit log
- Pydantic validates all inputs (no SQL injection via ORM)
- No internal error details exposed to client

---

## 📦 API Endpoints

| Method | Endpoint | Access |
|--------|----------|--------|
| POST | /token | Public |
| POST | /register/ | Admin only |
| GET  | /users/ | Admin only |
| DELETE | /users/{id} | Admin only |
| POST | /clients/ | All authenticated |
| GET  | /clients/ | All authenticated |
| PUT  | /clients/{id} | All authenticated |
| DELETE | /clients/{id} | Admin only |
| POST | /loans/ | All authenticated |
| GET  | /loans/ | All authenticated |
| PUT  | /loans/{id}/decision | All authenticated |
| DELETE | /loans/{id} | Admin only |
| GET  | /stats/ | All authenticated |
| GET  | /clients/{id}/report/ | All authenticated |
| GET  | /audit/ | Admin only |

---

## 🔮 Future Extensions

- [ ] Plug in trained sklearn/XGBoost `.pkl` models for PD/LGD/EAD
- [ ] Migrate SQLite → PostgreSQL for production
- [ ] Docker containerization
- [ ] Alembic database migrations
- [ ] Power BI / Tableau integration via CSV export endpoint
- [ ] IFRS 9 staging logic (Stage 1/2/3)
- [ ] Macroeconomic scenario overlays
