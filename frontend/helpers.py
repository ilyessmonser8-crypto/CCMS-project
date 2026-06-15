"""Shared utilities: API calls, caching, navigation, formatting."""
import streamlit as st
import requests

API_URL     = "http://127.0.0.1:8000"
API_TIMEOUT = 30


# ── API helpers ───────────────────────────────────────────────────────────────

def api_headers():
    return {"Authorization": f"Bearer {st.session_state.token}"}

def api_get(path, params=None):
    return requests.get(f"{API_URL}{path}", headers=api_headers(), params=params, timeout=API_TIMEOUT)

def api_post(path, data):
    return requests.post(f"{API_URL}{path}", headers=api_headers(), json=data, timeout=API_TIMEOUT)

def api_put(path, data):
    return requests.put(f"{API_URL}{path}", headers=api_headers(), json=data, timeout=API_TIMEOUT)

def api_delete(path):
    return requests.delete(f"{API_URL}{path}", headers=api_headers(), timeout=API_TIMEOUT)

def api_error(r, default="Erreur"):
    if r.status_code == 401:
        try:
            detail = r.json().get("detail", "")
            if detail == "Incorrect username or password":
                return "Identifiants incorrects"
        except Exception:
            pass
        return "Session expirée."
    try:
        d = r.json().get("detail", default)
        if isinstance(d, list):  d = d[0]
        if isinstance(d, dict):  d = d.get("msg", str(d))
        return str(d)
    except Exception:
        return f"{default} (HTTP {r.status_code})"


# ── Data loading (cached) ─────────────────────────────────────────────────────

@st.cache_data(ttl=15)
def load_clients(_tok):
    try:
        r = requests.get(
            f"{API_URL}/clients/",
            headers={"Authorization": f"Bearer {_tok}"}, timeout=API_TIMEOUT
        )
        return r.json() if r.status_code == 200 else []
    except requests.exceptions.RequestException:
        return None

@st.cache_data(ttl=15)
def load_loans(_tok):
    try:
        r = requests.get(
            f"{API_URL}/loans/",
            headers={"Authorization": f"Bearer {_tok}"}, timeout=API_TIMEOUT
        )
        return r.json() if r.status_code == 200 else []
    except requests.exceptions.RequestException:
        return None

def refresh():
    load_clients.clear()
    load_loans.clear()


# ── Navigation ────────────────────────────────────────────────────────────────

def navigate(page, credit_client=None):
    st.session_state.prev_page = st.session_state.get("page", "list")
    st.session_state.page = page
    if credit_client is not None:
        st.session_state.credit_client = credit_client


# ── Formatting ────────────────────────────────────────────────────────────────

def status_badge(s):
    if s == "Approved": return "✅ Approuvé",  "#15803d", "#dcfce7"
    if s == "Rejected": return "❌ Refusé",    "#b91c1c", "#fee2e2"
    if s == "Pending":  return "⏳ En attente","#b45309", "#fef3c7"
    return "🔘 Aucun crédit", "#6b7280", "#f3f4f6"

def score_info(s):
    s = s or 0
    if s >= 750: return "Excellent", "#15803d"
    if s >= 700: return "Bon",       "#16a34a"
    if s >= 600: return "Correct",   "#d97706"
    if s >= 500: return "Faible",    "#dc2626"
    return "Très Faible", "#991b1b"
