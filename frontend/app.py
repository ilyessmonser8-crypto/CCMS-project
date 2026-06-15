import streamlit as st
import requests
import json as _json
import base64
import sys
import os

# Make frontend/ importable as a package root so page modules resolve helpers correctly
sys.path.insert(0, os.path.dirname(__file__))

from helpers import (
    API_URL, API_TIMEOUT,
    api_get, api_error, navigate,
    load_clients, load_loans, refresh,
)
import _pages.dashboard   as pg_dashboard
import _pages.bi          as pg_bi
import _pages.add_client  as pg_add
import _pages.client_list as pg_list
import _pages.credit      as pg_credit

# ══════════════════════════════════════════════════════════════
# CONFIG
# ══════════════════════════════════════════════════════════════
st.set_page_config(
    page_title="Atijari Bank",
    page_icon="🏦",
    layout="wide",
    initial_sidebar_state="expanded"
)

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap');
* { font-family: 'Inter', sans-serif; }

[data-testid="stSidebar"] { background: #0d1b2a; }
[data-testid="stSidebar"] .stMarkdown p { color: #a8c0d8 !important; }
[data-testid="stSidebar"] h1,
[data-testid="stSidebar"] h2,
[data-testid="stSidebar"] h3 { color: white !important; }

.stApp { background: #f6f8fb; color: #111827; }
.block-container { padding: 1.5rem 2rem; }
.stButton > button {
    border-radius: 8px; font-weight: 600;
    transition: all 0.2s; border: none; min-height: 42px;
}
.stButton > button[kind="primary"] {
    background: #003d99 !important; color: white !important;
}
.stButton > button[kind="primary"]:hover {
    background: #0052cc !important;
    box-shadow: 0 4px 15px rgba(0,61,153,0.4) !important;
}
.stButton > button[kind="secondary"] {
    background: #f0f4f8 !important; color: #374151 !important;
    border: 1.5px solid #d1d9e6 !important;
}
.stButton > button[kind="secondary"]:hover { background: #e2e8f0 !important; }
[data-testid="stSidebar"] .stButton > button[kind="secondary"] {
    background: rgba(255,255,255,0.08) !important;
    color: #e5edf6 !important;
    border: 1px solid rgba(255,255,255,0.14) !important;
}
[data-testid="stSidebar"] .stButton > button[kind="secondary"]:hover {
    background: rgba(255,255,255,0.15) !important; color: #ffffff !important;
}
[data-testid="stSidebar"] .stButton > button[kind="primary"] {
    background: #2563eb !important; color: #ffffff !important;
    border: 1px solid #60a5fa !important;
}

[data-testid="stMetricValue"] { color: #0f3f8f !important; font-weight: 700; }
[data-testid="stMetricLabel"] { color: #475569 !important; }
#MainMenu, footer { visibility: hidden; }

[data-baseweb="tab-list"] { gap: 8px; }
[data-baseweb="tab"] {
    background: #eef2f7; border-radius: 8px;
    color: #1f2937; font-weight: 600;
}
[aria-selected="true"][data-baseweb="tab"] { background: #dbeafe; color: #0f3f8f; }

.approved { color: #15803d; background: #dcfce7; padding: 3px 12px;
            border-radius: 20px; font-weight: 600; font-size: 0.82rem; }
.rejected { color: #b91c1c; background: #fee2e2; padding: 3px 12px;
            border-radius: 20px; font-weight: 600; font-size: 0.82rem; }
.pending  { color: #b45309; background: #fef3c7; padding: 3px 12px;
            border-radius: 20px; font-weight: 600; font-size: 0.82rem; }
.none     { color: #6b7280; background: #f3f4f6; padding: 3px 12px;
            border-radius: 20px; font-weight: 600; font-size: 0.82rem; }

.info-box {
    background: #1e293b; border: 1px solid #334155;
    border-radius: 12px; padding: 20px 24px; margin-bottom: 12px;
    box-shadow: 0 1px 6px rgba(0,0,0,0.2); color: #f1f5f9;
}
.info-box b { color: #f1f5f9; }
.section-title {
    font-size: 1.55rem; font-weight: 800;
    color: #0f172a; margin: 4px 0 6px; line-height: 1.25;
}
.section-sub {
    font-size: 0.95rem; color: #475569;
    margin-bottom: 20px; line-height: 1.5;
}
.stMarkdown h1, .stMarkdown h2,
.stMarkdown h3, .stMarkdown h4 { color: #0f172a; }
</style>
""", unsafe_allow_html=True)

# ══════════════════════════════════════════════════════════════
# SESSION STATE
# ══════════════════════════════════════════════════════════════
_defaults = {
    "token":         None,
    "username":      "",
    "role":          "agent",
    "page":          "dashboard",
    "credit_client": None,
    "bi_data":       None,
    "bi_amount":     50000.0,
    "bi_tab":        0,
}
for k, v in _defaults.items():
    if k not in st.session_state:
        st.session_state[k] = v

# ══════════════════════════════════════════════════════════════
# LOGIN GATE
# ══════════════════════════════════════════════════════════════
if not st.session_state.token:
    st.markdown("<br>", unsafe_allow_html=True)
    _, c2, _ = st.columns([1, 1, 1])
    with c2:
        st.markdown("""
        <div style='text-align:center; padding: 30px 0 20px'>
            <div style='font-size:3.5rem'>🏦</div>
            <div style='font-size:1.9rem; font-weight:700; color:#0d1b2a'>Atijari Bank</div>
            <div style='color:#6b7280; font-size:0.9rem; margin-top:6px'>
                Système de gestion des clients &amp; crédits
            </div>
        </div>
        """, unsafe_allow_html=True)

        with st.form("login_form"):
            st.markdown("### 🔐 Connexion")
            username = st.text_input("Nom d'utilisateur", placeholder="admin")
            password = st.text_input("Mot de passe", type="password", placeholder="••••••••")
            login_btn = st.form_submit_button("Se connecter", type="primary", use_container_width=True)

        if login_btn:
            if not username or not password:
                st.error("Veuillez remplir tous les champs.")
            else:
                try:
                    r = requests.post(
                        f"{API_URL}/token",
                        data={"username": username.strip(), "password": password},
                        timeout=15
                    )
                    if r.status_code == 200:
                        token = r.json()["access_token"]
                        st.session_state.token    = token
                        st.session_state.username = username.strip()
                        try:
                            b64 = token.split(".")[1]
                            b64 += "=" * (4 - len(b64) % 4)
                            st.session_state.role = _json.loads(
                                base64.b64decode(b64)
                            ).get("role", "agent")
                        except Exception:
                            st.session_state.role = "agent"
                        st.session_state.page = "dashboard"
                        st.rerun()
                    else:
                        body = r.text
                        st.error(f"❌ {api_error(r, 'Identifiants incorrects')} (HTTP {r.status_code})\n{body}")
                except requests.exceptions.ConnectionError:
                    st.error("❌ Backend inaccessible — lancez: uvicorn main:app --reload")
    st.stop()

# ══════════════════════════════════════════════════════════════
# LOAD DATA
# ══════════════════════════════════════════════════════════════
clients   = load_clients(st.session_state.token)
all_loans = load_loans(st.session_state.token)
if clients is None or all_loans is None:
    st.error("❌ Backend inaccessible ou trop lent. Vérifiez que l'API tourne sur http://127.0.0.1:8000")
    if st.button("🔄 Réessayer", key="retry_backend"):
        refresh()
        st.rerun()
    st.stop()

loans_by_client: dict = {}
for ln in all_loans:
    loans_by_client.setdefault(ln["client_id"], []).append(ln)

# ══════════════════════════════════════════════════════════════
# SIDEBAR
# ══════════════════════════════════════════════════════════════
with st.sidebar:
    st.markdown("""
    <div style='text-align:center; padding:24px 0 16px'>
        <div style='font-size:2.5rem'>🏦</div>
        <div style='font-size:1.1rem; font-weight:700; color:white'>Atijari Bank</div>
    </div>
    """, unsafe_allow_html=True)

    role = st.session_state.role
    badge_color = "#22c55e" if role == "admin" else "#3b82f6"
    st.markdown(f"""
    <div style='background:rgba(255,255,255,0.07); border-radius:10px;
                padding:10px 14px; margin-bottom:20px'>
        <div style='color:#94a3b8; font-size:0.75rem'>Connecté</div>
        <div style='color:white; font-weight:600'>{st.session_state.username}</div>
        <div style='color:{badge_color}; font-size:0.78rem; margin-top:2px'>
            {"🔴 Administrateur" if role=="admin" else "🟢 Agent"}
        </div>
    </div>
    """, unsafe_allow_html=True)

    st.markdown("<div style='color:#94a3b8; font-size:0.75rem; font-weight:600; margin-bottom:8px'>NAVIGATION</div>", unsafe_allow_html=True)

    nav_pages = [
        ("dashboard", "🏠  Tableau de bord"),
        ("bi",        "📊  BI & Analyse de masse"),
        ("add",       "➕  Ajouter client"),
        ("list",      "📋  Liste des clients"),
        ("credit",    "💳  Décision de crédit"),
    ]
    if role == "admin":
        nav_pages.append(("etl", "⚙️  ETL Pipeline"))

    for page_key, page_label in nav_pages:
        is_active = st.session_state.page == page_key
        if st.button(
            page_label,
            key=f"nav_btn_{page_key}",
            use_container_width=True,
            type="primary" if is_active else "secondary"
        ):
            navigate(page_key)
            st.rerun()

    st.markdown("<hr style='border-color:#1e3a5f; margin:16px 0'>", unsafe_allow_html=True)

    col1, col2 = st.columns(2)
    with col1:
        if st.button("🔄 Refresh", use_container_width=True, help="Rafraîchir"):
            refresh()
            st.rerun()
    with col2:
        if st.button("🚪 Quitter", use_container_width=True, help="Déconnexion"):
            st.session_state.token = None
            st.session_state.page  = "dashboard"
            refresh()
            st.rerun()

    st.markdown(f"""
    <div style='text-align:center; color:#475569; font-size:0.72rem; margin-top:20px'>
        {len(clients)} clients · {len(all_loans)} crédits
    </div>
    """, unsafe_allow_html=True)

    try:
        r_model = api_get("/model/info/")
        if r_model and r_model.status_code == 200:
            minfo = r_model.json()
            mode_color = "#22c55e" if minfo.get("mode") == "ml" else "#f59e0b"
            metrics_html = ""
            if minfo.get("metrics"):
                m = minfo["metrics"]
                metrics_html = (
                    f"<div style='color:#94a3b8;font-size:0.68rem;margin-top:3px'>"
                    f"AUC: {m.get('pd_auc','—')} · Seuil: {minfo.get('decision_threshold', 0.30):.0%}</div>"
                )
            st.markdown(f"""
            <div style='background:rgba(255,255,255,0.05);border-radius:8px;
                        padding:8px 12px;margin-top:8px;border:1px solid rgba(255,255,255,0.08)'>
                <div style='color:#94a3b8;font-size:0.68rem;font-weight:600'>MODÈLE ACTIF</div>
                <div style='color:{mode_color};font-size:0.78rem;font-weight:600'>
                    {minfo.get("mode","scorecard").upper()} — {minfo.get("version","—")}
                </div>
                {metrics_html}
            </div>
            """, unsafe_allow_html=True)
    except Exception:
        pass

# ══════════════════════════════════════════════════════════════
# PAGE ROUTING
# ══════════════════════════════════════════════════════════════
current = st.session_state.page

if current == "dashboard":
    pg_dashboard.render(clients, all_loans, loans_by_client)

elif current == "bi":
    pg_bi.render(clients)

elif current == "add":
    pg_add.render()

elif current == "list":
    pg_list.render(clients, loans_by_client, role)

elif current == "credit":
    pg_credit.render(clients, all_loans)

elif current == "etl":
    if role != "admin":
        st.error("⛔ Accès réservé aux administrateurs.")
    else:
        import admin_elt
        admin_elt.render(
            API_URL,
            st.session_state.token,
            on_import_success=refresh,
            on_navigate=lambda: (navigate("list"), st.rerun()),
        )
