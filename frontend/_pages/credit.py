import streamlit as st
import plotly.graph_objects as go

from helpers import api_get, api_post, api_error, navigate, refresh, status_badge, score_info


def render(clients, all_loans):
    loans_by_client = {}
    for ln in all_loans:
        loans_by_client.setdefault(ln["client_id"], []).append(ln)

    def get_latest_loan(cid):
        ls = loans_by_client.get(cid, [])
        return ls[-1] if ls else None

    col_back, _ = st.columns([1, 6])
    with col_back:
        if st.button("← Retour", type="secondary", use_container_width=True, key="credit_back"):
            prev = st.session_state.get("prev_page", "list")
            navigate(prev)
            st.rerun()
    st.markdown("<div class='section-title'>💳 Décision de Crédit</div>", unsafe_allow_html=True)
    st.markdown("<div class='section-sub'>Analysez le risque et prenez une décision éclairée</div>", unsafe_allow_html=True)

    if not clients:
        st.warning("Aucun client disponible.")
        if st.button("➕ Ajouter un client", type="primary"):
            navigate("add")
            st.rerun()
        st.stop()

    presel_id = st.session_state.credit_client
    client_options = [f"ID {c['id']} — {c['full_name']}" for c in clients]
    default_idx = 0
    if presel_id:
        for i, c in enumerate(clients):
            if c["id"] == presel_id:
                default_idx = i
                break
        st.session_state.credit_client = None

    col1, col2 = st.columns([2, 1])
    with col1:
        sel_idx = st.selectbox(
            "Sélectionner le client",
            range(len(client_options)),
            index=default_idx,
            format_func=lambda i: client_options[i],
            key="credit_sel"
        )
        sc = clients[sel_idx]
    with col2:
        amount = st.number_input("Montant demandé (TND)", min_value=100.0,
                                 value=50000.0, step=1000.0, key="credit_amount")

    cr = sc.get("credit_score") or 0
    cr_label, cr_color = score_info(cr)
    ll = get_latest_loan(sc["id"])
    prev_lbl, prev_color, prev_bg = status_badge(ll["status"] if ll else None)

    st.markdown(f"""
    <div class='info-box' style='border-left:4px solid #003d99'>
        <div style='font-size:0.75rem; font-weight:600; color:#94a3b8; margin-bottom:10px'>PROFIL DU CLIENT</div>
        <div style='display:flex; gap:32px; flex-wrap:wrap; align-items:center'>
            <div>
                <div style='font-weight:700; font-size:1.05rem'>{sc.get("full_name","—")}</div>
                <div style='color:#6b7280; font-size:0.85rem'>{sc.get("employment_status","—")} · {sc.get("city","—")}</div>
            </div>
            <div style='display:flex; gap:24px; flex-wrap:wrap; font-size:0.9rem'>
                <div>
                    <div style='color:#94a3b8; font-size:0.72rem'>REVENU</div>
                    <b style='color:#f1f5f9'>{sc.get("income",0) or 0:,.0f} TND</b>
                </div>
                <div>
                    <div style='color:#94a3b8; font-size:0.72rem'>SOLDE</div>
                    <b style='color:#f1f5f9'>{sc.get("account_balance",0) or 0:,.0f} TND</b>
                </div>
                <div>
                    <div style='color:#94a3b8; font-size:0.72rem'>SCORE CRÉDIT</div>
                    <b style='color:{cr_color}'>{cr} — {cr_label}</b>
                </div>
                <div>
                    <div style='color:#94a3b8; font-size:0.72rem'>DERNIER CRÉDIT</div>
                    <span style='background:{prev_bg}; color:{prev_color}; border-radius:16px;
                                 padding:2px 10px; font-size:0.8rem; font-weight:600'>{prev_lbl}</span>
                </div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)

    st.markdown("---")
    _, btn_col, _ = st.columns([1, 2, 1])
    with btn_col:
        analyse = st.button("🔍 Analyser le risque de crédit",
                            type="primary", use_container_width=True, key="credit_analyse")

    if analyse:
        try:
            with st.spinner("Calcul du scoring..."):
                r = api_get("/loans/preview/", params={"client_id": sc["id"], "amount": amount})
            if r.status_code == 200:
                st.session_state["preview"]     = r.json()
                st.session_state["preview_cid"] = sc["id"]
            else:
                st.error(f"❌ {api_error(r)}")
                st.session_state.pop("preview", None)
        except Exception as e:
            st.error(f"❌ {e}")

    prev = st.session_state.get("preview")
    if not (prev and st.session_state.get("preview_cid") == sc["id"]):
        return

    rec  = prev.get("recommendation")
    pd_v = prev.get("probability_of_default", 0)
    lgd  = prev.get("loss_given_default", 0)
    ead  = prev.get("exposure_at_default", amount)
    debt = prev.get("debt_ratio", 0)
    el   = prev.get("expected_loss", 0)
    mo   = prev.get("monthly_installment", 0)

    lbl_r, color_r, bg_r = status_badge(rec)
    icon  = {"Approved": "✅", "Rejected": "❌", "Pending": "⏳"}.get(rec, "🔘")
    title = {"Approved": "CRÉDIT ACCORDÉ", "Rejected": "CRÉDIT REFUSÉ", "Pending": "ANALYSE REQUISE"}.get(rec, "—")
    msg   = {
        "Approved": "Profil à faible risque — le crédit respecte les critères d'octroi.",
        "Rejected": "Profil à risque élevé — le crédit ne répond pas aux critères.",
        "Pending":  "Risque modéré — une analyse complémentaire est recommandée.",
    }.get(rec, "")

    st.markdown("---")
    st.markdown(f"""
    <div style='background:{bg_r}; border:2px solid {color_r}; border-radius:14px;
                padding:24px; text-align:center; margin:16px 0'>
        <div style='font-size:2.8rem'>{icon}</div>
        <div style='font-size:1.6rem; font-weight:700; color:{color_r}; margin-top:6px'>{title}</div>
        <div style='color:{color_r}; margin-top:8px; font-size:0.95rem'>{msg}</div>
    </div>
    """, unsafe_allow_html=True)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Probabilité de défaut", f"{pd_v:.1%}")
    m2.metric("Perte en cas de défaut", f"{lgd:.1%}")
    m3.metric("Exposition au défaut",   f"{ead:,.0f} TND")
    m4.metric("Perte attendue",         f"{el:,.0f} TND")

    m5, m6 = st.columns(2)
    m5.metric("Taux d'endettement", f"{debt:.1%}")
    m6.metric("Mensualité estimée", f"{mo:,.0f} TND")

    mv     = prev.get("model_version", "—")
    istage = prev.get("ifrs9_stage") or ("Stage 1" if pd_v < 0.05 else "Stage 2" if pd_v < 0.30 else "Stage 3")
    st.caption(f"Modèle actif : {mv}  ·  IFRS 9 : {istage}")

    col1, col2 = st.columns(2)
    with col1:
        fig = go.Figure(go.Indicator(
            mode="gauge+number",
            value=pd_v * 100,
            title={"text": "Probabilité de Défaut (%)", "font": {"size": 13}},
            gauge={
                "axis": {"range": [0, 100], "ticksuffix": "%"},
                "bar":  {"color": color_r, "thickness": 0.25},
                "steps": [
                    {"range": [0,  30], "color": "#dcfce7"},
                    {"range": [30, 60], "color": "#fef3c7"},
                    {"range": [60,100], "color": "#fee2e2"},
                ],
                "threshold": {"line": {"color": "#1e293b", "width": 3}, "value": pd_v * 100}
            },
            number={"suffix": "%", "valueformat": ".1f", "font": {"size": 28}}
        ))
        fig.update_layout(height=240, margin=dict(t=50, b=10, l=20, r=20))
        st.plotly_chart(fig, use_container_width=True)

    with col2:
        st.markdown("<div class='info-box'>", unsafe_allow_html=True)
        st.markdown("**⚠️ Facteurs de risque**")
        for f in (prev.get("risk_factors") or []):
            st.markdown(f"<div style='color:#b91c1c; font-size:0.88rem; margin:3px 0'>🔴 {f}</div>",
                        unsafe_allow_html=True)
        if not prev.get("risk_factors"):
            st.markdown("<div style='color:#15803d; font-size:0.88rem'>🟢 Aucun facteur majeur</div>",
                        unsafe_allow_html=True)
        st.markdown("**✅ Points positifs**")
        for f in (prev.get("positive_factors") or []):
            st.markdown(f"<div style='color:#15803d; font-size:0.88rem; margin:3px 0'>🟢 {f}</div>",
                        unsafe_allow_html=True)
        if not prev.get("positive_factors"):
            st.markdown("<div style='color:#6b7280; font-size:0.88rem'>Aucun point notable</div>",
                        unsafe_allow_html=True)
        st.markdown("</div>", unsafe_allow_html=True)

    st.markdown("---")
    st.markdown("#### Décision finale de l'agent")
    col1, col2, col3 = st.columns([2, 1, 2])
    with col1:
        if st.button("✅ CONFIRMER ET SOUMETTRE LE CRÉDIT",
                     type="primary", use_container_width=True, key="credit_confirm"):
            try:
                r = api_post("/loans/", {"client_id": sc["id"], "amount": amount})
                if r.status_code == 201:
                    res = r.json()
                    _, fc, _ = status_badge(res.get("status"))
                    st.success("✅ Crédit soumis avec succès !")
                    st.markdown(f"""
                    <div class='info-box' style='border-left:4px solid {fc}'>
                        <div style='display:flex; gap:24px; flex-wrap:wrap'>
                            <div>
                                <div style='font-size:0.72rem; color:#94a3b8'>DÉCISION</div>
                                <b style='color:{fc}'>{res.get("status","—")}</b>
                            </div>
                            <div>
                                <div style='font-size:0.72rem; color:#94a3b8'>MONTANT</div>
                                <b style='color:#f1f5f9'>{res.get("amount",0):,.0f} TND</b>
                            </div>
                            <div>
                                <div style='font-size:0.72rem; color:#94a3b8'>PERTE ATTENDUE</div>
                                <b style='color:#f1f5f9'>{res.get("expected_loss",0):,.0f} TND</b>
                            </div>
                            <div>
                                <div style='font-size:0.72rem; color:#94a3b8'>PD / LGD</div>
                                <b style='color:#f1f5f9'>{res.get("probability_of_default",0):.1%} / {res.get("loss_given_default",0):.1%}</b>
                            </div>
                            <div>
                                <div style='font-size:0.72rem; color:#94a3b8'>EAD</div>
                                <b style='color:#f1f5f9'>{res.get("exposure_at_default",0):,.0f} TND</b>
                            </div>
                        </div>
                    </div>
                    """, unsafe_allow_html=True)
                    st.session_state.pop("preview", None)
                    refresh()
                    if res.get("status") == "Approved":
                        st.balloons()
                else:
                    st.error(f"❌ {api_error(r)}")
            except Exception as e:
                st.error(f"❌ {e}")
    with col3:
        if st.button("❌ Annuler", use_container_width=True, key="credit_cancel"):
            st.session_state.pop("preview", None)
            st.rerun()
