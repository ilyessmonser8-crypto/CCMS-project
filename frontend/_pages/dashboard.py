import streamlit as st
import pandas as pd
import plotly.graph_objects as go

from helpers import api_get, api_error, navigate, status_badge


def render(clients, all_loans, loans_by_client):
    st.markdown("<div class='section-title'>🏠 Tableau de bord</div>", unsafe_allow_html=True)
    st.markdown("<div class='section-sub'>Vue globale du portefeuille clients et crédits</div>", unsafe_allow_html=True)

    approved = [l for l in all_loans if l.get("status") == "Approved"]
    rejected = [l for l in all_loans if l.get("status") == "Rejected"]
    pending  = [l for l in all_loans if l.get("status") == "Pending"]

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("👥 Clients",     len(clients))
    c2.metric("📋 Crédits",     len(all_loans))
    c3.metric("✅ Approuvés",   len(approved))
    c4.metric("❌ Refusés",     len(rejected))
    c5.metric("⏳ En attente",  len(pending))

    st.markdown("---")

    st.markdown("<div class='section-title'>🔍 Analyse de masse des clients</div>", unsafe_allow_html=True)
    st.markdown("<div class='section-sub'>Simulez un montant de prêt pour tous les clients et vérifiez la décision prévisionnelle.</div>", unsafe_allow_html=True)

    amt_col, btn_col = st.columns([2, 1])
    with amt_col:
        mass_amount = st.number_input(
            "Montant de prêt simulé (TND)",
            min_value=1000.0,
            step=1000.0,
            value=50000.0,
            key="mass_amount",
        )
    with btn_col:
        if st.button("📊 Analyser tous les clients", type="primary", key="mass_analysis_run"):
            try:
                r = api_get("/clients/mass_analysis/", params={"amount": mass_amount})
                if r.status_code == 200:
                    st.session_state.mass_analysis = r.json()
                else:
                    st.error(api_error(r))
                    st.session_state.pop("mass_analysis", None)
            except Exception as ex:
                st.error(f"❌ {ex}")
                st.session_state.pop("mass_analysis", None)

    mass_data = st.session_state.get("mass_analysis")
    if mass_data:
        st.markdown("---")
        st.markdown("### Résultats de l'analyse de masse")
        cols = st.columns(4)
        cols[0].metric("Clients analysés", mass_data.get("total_clients", 0))
        cols[1].metric("Approuvés", mass_data.get("summary", {}).get("Approved", 0))
        cols[2].metric("En attente", mass_data.get("summary", {}).get("Pending", 0))
        cols[3].metric("Refusés", mass_data.get("summary", {}).get("Rejected", 0))

        df = pd.DataFrame(mass_data.get("results", []))
        if not df.empty:
            df = df.sort_values("probability_of_default", ascending=False)
            st.dataframe(df.head(20), use_container_width=True)
            csv = df.to_csv(index=False).encode("utf-8")
            st.download_button(
                "⬇️ Télécharger les résultats CSV",
                data=csv,
                file_name="mass_analysis_results.csv",
                mime="text/csv",
                use_container_width=True,
            )
            if st.button("📊 Ouvrir le BI Dashboard complet", type="primary", use_container_width=True):
                st.session_state.bi_data   = mass_data
                st.session_state.bi_amount = mass_amount
                navigate("bi")
                st.rerun()

    if all_loans:
        col1, col2 = st.columns(2)
        with col1:
            fig = go.Figure(go.Pie(
                labels=["Approuvés", "Refusés", "En attente"],
                values=[len(approved), len(rejected), len(pending)],
                marker_colors=["#22c55e", "#ef4444", "#f59e0b"],
                hole=0.5,
                textinfo="percent+label"
            ))
            fig.update_layout(
                title="Répartition des décisions",
                showlegend=False,
                margin=dict(t=50, b=0, l=0, r=0),
                height=300
            )
            st.plotly_chart(fig, use_container_width=True)

        with col2:
            total_amt  = sum(l.get("amount", 0) or 0 for l in all_loans)
            total_el   = sum(l.get("expected_loss", 0) or 0 for l in all_loans)
            taux_appro = len(approved) / len(all_loans) * 100 if all_loans else 0
            score_moy  = int(sum(c.get("credit_score", 0) or 0 for c in clients) / len(clients)) if clients else 0

            st.markdown(f"""
            <div class='info-box'>
                <div style='display:grid; grid-template-columns:1fr 1fr; gap:20px'>
                    <div>
                        <div style='font-size:0.75rem; color:#94a3b8; font-weight:600'>MONTANT TOTAL</div>
                        <div style='font-size:1.3rem; font-weight:700; color:#f1f5f9'>{total_amt:,.0f} TND</div>
                    </div>
                    <div>
                        <div style='font-size:0.75rem; color:#94a3b8; font-weight:600'>PERTE ATTENDUE</div>
                        <div style='font-size:1.3rem; font-weight:700; color:#f87171'>{total_el:,.0f} TND</div>
                    </div>
                    <div>
                        <div style='font-size:0.75rem; color:#94a3b8; font-weight:600'>TAUX APPROBATION</div>
                        <div style='font-size:1.3rem; font-weight:700; color:#4ade80'>{taux_appro:.1f}%</div>
                    </div>
                    <div>
                        <div style='font-size:0.75rem; color:#94a3b8; font-weight:600'>SCORE CRÉDIT MOY.</div>
                        <div style='font-size:1.3rem; font-weight:700; color:#f1f5f9'>{score_moy}</div>
                    </div>
                </div>
            </div>
            """, unsafe_allow_html=True)

        st.markdown("#### ⚠️ Top 5 crédits à risque élevé")
        top5 = sorted(all_loans, key=lambda x: x.get("expected_loss", 0), reverse=True)[:5]
        for ln in top5:
            client = next((c for c in clients if c["id"] == ln["client_id"]), None)
            name   = client["full_name"] if client else "—"
            lbl, lc, lbg = status_badge(ln.get("status"))
            st.markdown(f"""
            <div style='background:white; border:1px solid #e5e7eb; border-left:4px solid {lc};
                        border-radius:10px; padding:12px 18px; margin-bottom:8px;
                        display:flex; justify-content:space-between; align-items:center'>
                <div>
                    <span style='font-weight:600'>{name}</span>
                    <span style='color:#6b7280; font-size:0.85rem; margin-left:12px'>
                        Montant: {ln.get("amount", 0):,.0f} TND
                    </span>
                </div>
                <div style='display:flex; gap:16px; align-items:center'>
                    <span style='color:#dc2626; font-weight:600'>
                        Perte: {ln.get("expected_loss", 0):,.0f} TND
                    </span>
                    <span style='background:{lbg}; color:{lc}; border-radius:20px;
                                 padding:3px 12px; font-weight:600; font-size:0.82rem'>{lbl}</span>
                </div>
            </div>
            """, unsafe_allow_html=True)
    else:
        st.info("Ajoutez des clients et des crédits pour voir les statistiques.")
        col1, col2 = st.columns(2)
        with col1:
            if st.button("➕ Ajouter un client", type="primary", use_container_width=True):
                navigate("add")
                st.rerun()
        with col2:
            if st.button("💳 Analyser un crédit", type="secondary", use_container_width=True):
                navigate("credit")
                st.rerun()
