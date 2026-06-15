import streamlit as st
from datetime import date

from helpers import api_post, api_error, navigate, refresh


def render():
    st.markdown("<div class='section-title'>➕ Ajouter un client</div>", unsafe_allow_html=True)
    col_msg, col_btn = st.columns([3, 1])
    with col_msg:
        st.markdown(
            "<div class='section-sub'>Saisissez un client unique. Pour importer plusieurs clients à la fois, "
            "utilisez <b>Import clients</b> dans le pipeline ETL.</div>",
            unsafe_allow_html=True
        )
    with col_btn:
        if st.button("📥 Import CSV / Excel", use_container_width=True):
            navigate("etl")
            st.rerun()

    tab_id, tab_addr, tab_fin = st.tabs(["👤 Identité", "📍 Adresse", "💰 Finances"])

    with tab_id:
        col1, col2 = st.columns(2)
        with col1:
            full_name   = st.text_input("Nom complet *",       placeholder="Mohamed Alami", key="a_name")
            national_id = st.text_input("CIN / Passeport *",   placeholder="AB123456",      key="a_cin")
            phone       = st.text_input("Téléphone",           placeholder="+216 XX XXX XXX", key="a_phone")
        with col2:
            dob = st.date_input(
                "Date de naissance *",
                value=date(1990, 1, 1),
                min_value=date(1920, 1, 1),
                max_value=date(date.today().year - 18, date.today().month, date.today().day),
                key="a_dob"
            )
            email       = st.text_input("Email",         placeholder="client@email.com", key="a_email")
            client_type = st.selectbox("Type de client", ["Individual", "Corporate"],    key="a_type")

    with tab_addr:
        col1, col2 = st.columns(2)
        with col1:
            address = st.text_input("Adresse", placeholder="15 Avenue Habib Bourguiba", key="a_addr")
            city    = st.text_input("Ville",   placeholder="Tunis",                    key="a_city")
        with col2:
            region      = st.text_input("Région",      placeholder="Grand Tunis", key="a_region")
            postal_code = st.text_input("Code postal", placeholder="1000",        key="a_postal")
        country = st.text_input("Pays", value="Tunisia", key="a_country")

    with tab_fin:
        col1, col2, col3 = st.columns(3)
        with col1:
            income      = st.number_input("Revenu mensuel (TND) *", min_value=0.0, value=5000.0, step=500.0, key="a_income")
            acc_balance = st.number_input("Solde compte (TND)",      min_value=0.0, value=0.0,   step=1000.0, key="a_balance")
        with col2:
            credit_score = st.number_input("Score crédit (0-850)", min_value=0, max_value=850, value=600, key="a_score")
            emp_status   = st.selectbox("Statut emploi *",
                ["Employed", "Self-Employed", "Unemployed", "Retired", "Student"], key="a_emp")
        with col3:
            employer   = st.text_input("Employeur",  placeholder="Entreprise",  key="a_employer")
            occupation = st.text_input("Profession", placeholder="Ingénieur",   key="a_job")

        col1, col2 = st.columns(2)
        with col1:
            status_client = st.selectbox("Statut client", ["Active", "Inactive", "Suspended"], key="a_status")
        with col2:
            notes = st.text_area("Notes internes", height=80, key="a_notes")

    st.markdown("---")
    col1, col2, col3 = st.columns([2, 1, 1])
    with col1:
        save_btn = st.button("➕ Enregistrer le client", type="primary", use_container_width=True, key="a_save")
    with col3:
        if st.button("📋 Voir la liste", type="secondary", use_container_width=True, key="a_tolist"):
            navigate("list")
            st.rerun()

    if save_btn:
        errors = []
        if not full_name:   errors.append("Nom complet requis")
        if not national_id: errors.append("CIN / Passeport requis")
        if income <= 0:     errors.append("Revenu doit être supérieur à 0")

        if errors:
            for e in errors:
                st.error(f"❌ {e}")
        else:
            payload = {
                "full_name":         full_name,
                "date_of_birth":     str(dob),
                "national_id":       national_id,
                "phone_number":      phone or None,
                "email":             email or None,
                "address":           address or None,
                "city":              city or None,
                "region":            region or None,
                "postal_code":       postal_code or None,
                "country":           country or "Tunisia",
                "client_type":       client_type,
                "income":            income,
                "account_balance":   acc_balance,
                "credit_score":      credit_score,
                "employment_status": emp_status,
                "employer_name":     employer or None,
                "occupation":        occupation or None,
                "status":            status_client,
                "notes":             notes or None,
            }
            try:
                with st.spinner("Enregistrement..."):
                    r = api_post("/clients/", payload)
                if r.status_code == 201:
                    res = r.json()
                    refresh()
                    st.success(f"✅ Client **{res['full_name']}** enregistré avec succès !")
                    st.markdown(f"""
                    <div class='info-box' style='border-left:4px solid #22c55e'>
                        <div style='display:flex; gap:32px; flex-wrap:wrap'>
                            <div>
                                <div style='font-size:0.75rem; color:#94a3b8'>ID CLIENT</div>
                                <div style='font-weight:700; font-size:1.1rem'>#{res["id"]}</div>
                            </div>
                            <div>
                                <div style='font-size:0.75rem; color:#94a3b8'>N° COMPTE</div>
                                <div style='font-weight:700'>{res.get("account_number","—")}</div>
                            </div>
                            <div>
                                <div style='font-size:0.75rem; color:#94a3b8'>TYPE</div>
                                <div style='font-weight:700'>{res.get("client_type","—")}</div>
                            </div>
                        </div>
                    </div>
                    """, unsafe_allow_html=True)
                    col1, col2 = st.columns(2)
                    with col1:
                        if st.button("📋 Voir dans la liste", type="primary", use_container_width=True):
                            navigate("list")
                            st.rerun()
                    with col2:
                        if st.button("💳 Analyser son crédit", type="secondary", use_container_width=True):
                            navigate("credit", res["id"])
                            st.rerun()
                    st.balloons()
                else:
                    st.error(f"❌ {api_error(r)}")
            except Exception as e:
                st.error(f"❌ Erreur: {e}")
