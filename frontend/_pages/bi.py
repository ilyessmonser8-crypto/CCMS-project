import streamlit as st
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from helpers import api_get, api_error


def render(clients):
    st.markdown("<div class='section-title'>📊 BI Dashboard — Analyse de masse du crédit</div>", unsafe_allow_html=True)
    st.markdown("<div class='section-sub'>Simulez un montant de prêt pour tous les clients et explorez la distribution du risque en temps réel.</div>", unsafe_allow_html=True)

    with st.container():
        c1, c2, c3 = st.columns([2, 1, 1])
        with c1:
            bi_amount = st.number_input(
                "Montant simulé (TND)",
                min_value=1000.0, step=5000.0,
                value=st.session_state.bi_amount,
                key="bi_amount_input",
                label_visibility="collapsed",
            )
        with c2:
            run_bi = st.button("🚀 Lancer l'analyse", type="primary", use_container_width=True)
        with c3:
            if st.session_state.bi_data:
                df_dl = pd.DataFrame(st.session_state.bi_data.get("results", []))
                st.download_button(
                    "⬇️ Exporter CSV",
                    data=df_dl.to_csv(index=False).encode("utf-8"),
                    file_name="bi_mass_analysis.csv",
                    mime="text/csv",
                    use_container_width=True,
                )

    if run_bi:
        with st.spinner("Analyse en cours..."):
            try:
                r = api_get("/clients/mass_analysis/", params={"amount": bi_amount})
                if r.status_code == 200:
                    st.session_state.bi_data = r.json()
                    st.session_state.bi_amount = bi_amount
                else:
                    st.error(api_error(r))
            except Exception as ex:
                st.error(f"❌ {ex}")

    data = st.session_state.bi_data
    if not data:
        st.info("👆 Entrez un montant et cliquez sur **Lancer l'analyse** pour générer le tableau de bord.")
        st.stop()

    df = pd.DataFrame(data.get("results", []))
    if df.empty:
        st.warning("Aucun client à analyser.")
        st.stop()

    if "risk_band" not in df.columns:
        def infer_risk_band(pd_value):
            pd_value = pd_value or 0
            if pd_value < 0.10: return "Low"
            if pd_value < 0.25: return "Medium"
            if pd_value < 0.50: return "High"
            return "Very High"
        df["risk_band"] = df.get("probability_of_default", pd.Series([0] * len(df))).apply(infer_risk_band)

    if "recommendation" not in df.columns:
        df["recommendation"] = "Pending"
    for col, default in {
        "loss_given_default": 0,
        "expected_loss": 0,
        "debt_ratio": 0,
        "exposure_at_default": 0,
    }.items():
        if col not in df.columns:
            df[col] = default

    summary = data.get("summary", {})
    total = data.get("total_clients", len(df))
    approved_n = summary.get("Approved", 0)
    pending_n  = summary.get("Pending",  0)
    rejected_n = summary.get("Rejected", 0)
    approval_rate = approved_n / total * 100 if total else 0
    avg_pd   = df["probability_of_default"].mean()
    total_el = df["expected_loss"].sum()
    avg_score = df["credit_score"].mean()

    st.markdown("---")
    k1, k2, k3, k4, k5, k6 = st.columns(6)
    k1.metric("👥 Clients",      total)
    k2.metric("✅ Approuvés",    approved_n)
    k3.metric("⏳ En attente",   pending_n)
    k4.metric("❌ Refusés",      rejected_n)
    k5.metric("📈 Taux approbation", f"{approval_rate:.1f}%")
    k6.metric("⚠️ Perte attendue tot.", f"{total_el:,.0f} TND")

    st.markdown("---")

    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs([
        "📊 Résumé du portefeuille",
        "⚠️ Analyse du risque",
        "💳 Distribution du crédit",
        "💰 Perte attendue",
        "📋 Données complètes",
        "🔗 Power BI"
    ])

    with tab1:
        st.markdown("### 📊 Vue d'ensemble du portefeuille")
        r1c1, r1c2 = st.columns(2)

        with r1c1:
            fig_donut = go.Figure(go.Pie(
                labels=["Approuvés", "En attente", "Refusés"],
                values=[approved_n, pending_n, rejected_n],
                marker_colors=["#22c55e", "#f59e0b", "#ef4444"],
                hole=0.55,
                textinfo="percent+label",
                hovertemplate="%{label}: %{value} clients (%{percent})<extra></extra>",
            ))
            fig_donut.add_annotation(
                text=f"<b>{approval_rate:.0f}%</b><br>approuvé",
                x=0.5, y=0.5, font_size=16, showarrow=False, font_color="#0f172a"
            )
            fig_donut.update_layout(
                title="Répartition des décisions", showlegend=True,
                legend=dict(orientation="h", yanchor="bottom", y=-0.15),
                margin=dict(t=50, b=30, l=10, r=10), height=320,
            )
            st.plotly_chart(fig_donut, use_container_width=True)

        with r1c2:
            fig_pd_hist = px.histogram(
                df, x="probability_of_default", nbins=30,
                color_discrete_sequence=["#3b82f6"],
                labels={"probability_of_default": "Probabilité de défaut (PD)"},
                title="Distribution des PD",
            )
            fig_pd_hist.add_vline(x=0.30, line_dash="dash", line_color="#22c55e",
                                  annotation_text="Seuil approbation", annotation_position="top right")
            fig_pd_hist.add_vline(x=0.60, line_dash="dash", line_color="#ef4444",
                                  annotation_text="Seuil refus", annotation_position="top right")
            fig_pd_hist.update_layout(
                margin=dict(t=50, b=30, l=10, r=10), height=320,
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                xaxis=dict(tickformat=".0%"),
            )
            st.plotly_chart(fig_pd_hist, use_container_width=True)

    with tab2:
        st.markdown("### ⚠️ Analyse détaillée du risque")
        r2c1, r2c2 = st.columns(2)

        with r2c1:
            def score_band(s):
                if s >= 750: return "Excellent (750+)"
                if s >= 700: return "Bon (700-749)"
                if s >= 600: return "Correct (600-699)"
                if s >= 500: return "Faible (500-599)"
                return "Très faible (<500)"

            df["score_band"] = df["credit_score"].apply(score_band)
            band_order = ["Excellent (750+)", "Bon (700-749)", "Correct (600-699)", "Faible (500-599)", "Très faible (<500)"]
            band_colors = {"Excellent (750+)": "#15803d", "Bon (700-749)": "#22c55e",
                           "Correct (600-699)": "#f59e0b", "Faible (500-599)": "#ef4444",
                           "Très faible (<500)": "#991b1b"}
            band_counts = df["score_band"].value_counts().reindex(band_order).fillna(0).reset_index()
            band_counts.columns = ["Segment", "Clients"]
            fig_score = px.bar(
                band_counts, x="Segment", y="Clients",
                color="Segment", color_discrete_map=band_colors,
                title="Répartition par score crédit",
            )
            fig_score.update_layout(
                showlegend=False, margin=dict(t=50, b=60, l=10, r=10), height=320,
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                xaxis_tickangle=-20,
            )
            st.plotly_chart(fig_score, use_container_width=True)

        with r2c2:
            emp_dec = df.groupby(["employment_status", "recommendation"]).size().reset_index(name="count")
            fig_emp = px.bar(
                emp_dec, x="employment_status", y="count",
                color="recommendation",
                color_discrete_map={"Approved": "#22c55e", "Pending": "#f59e0b", "Rejected": "#ef4444"},
                barmode="stack",
                title="Décisions par statut d'emploi",
                labels={"employment_status": "Statut", "count": "Clients", "recommendation": "Décision"},
            )
            fig_emp.update_layout(
                margin=dict(t=50, b=40, l=10, r=10), height=320,
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                legend=dict(orientation="h", yanchor="bottom", y=-0.25),
            )
            st.plotly_chart(fig_emp, use_container_width=True)

    with tab3:
        st.markdown("### 💳 Distribution du portefeuille de crédit")
        r3c1, r3c2 = st.columns(2)

        with r3c1:
            fig_scatter = px.scatter(
                df, x="income", y="probability_of_default",
                color="recommendation",
                color_discrete_map={"Approved": "#22c55e", "Pending": "#f59e0b", "Rejected": "#ef4444"},
                hover_data=["full_name", "credit_score", "debt_ratio"],
                labels={"income": "Revenu (TND)", "probability_of_default": "PD", "recommendation": "Décision"},
                title="PD vs Revenu",
                opacity=0.75,
            )
            fig_scatter.update_traces(marker=dict(size=7))
            fig_scatter.update_layout(
                margin=dict(t=50, b=30, l=10, r=10), height=320,
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                yaxis=dict(tickformat=".0%"),
                legend=dict(orientation="h", yanchor="bottom", y=-0.25),
            )
            st.plotly_chart(fig_scatter, use_container_width=True)

        with r3c2:
            el_by_status = df.groupby("recommendation")["expected_loss"].sum().reset_index()
            el_by_status.columns = ["Décision", "Perte attendue"]
            fig_el = px.bar(
                el_by_status, x="Décision", y="Perte attendue",
                color="Décision",
                color_discrete_map={"Approved": "#22c55e", "Pending": "#f59e0b", "Rejected": "#ef4444"},
                title="Perte attendue totale par décision (TND)",
                text_auto=".3s",
            )
            fig_el.update_layout(
                showlegend=False, margin=dict(t=50, b=30, l=10, r=10), height=320,
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
            )
            st.plotly_chart(fig_el, use_container_width=True)

    with tab4:
        st.markdown("### 💰 Analyse de la perte attendue")
        r4c1, r4c2 = st.columns(2)

        with r4c1:
            fig_box = px.box(
                df, x="recommendation", y="debt_ratio",
                color="recommendation",
                color_discrete_map={"Approved": "#22c55e", "Pending": "#f59e0b", "Rejected": "#ef4444"},
                labels={"recommendation": "Décision", "debt_ratio": "Taux d'endettement"},
                title="Distribution du taux d'endettement par décision",
                points="outliers",
            )
            fig_box.update_layout(
                showlegend=False, margin=dict(t=50, b=30, l=10, r=10), height=320,
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                yaxis=dict(tickformat=".0%"),
            )
            st.plotly_chart(fig_box, use_container_width=True)

        with r4c2:
            fig_bubble = px.scatter(
                df, x="probability_of_default", y="loss_given_default",
                size="expected_loss", color="recommendation",
                color_discrete_map={"Approved": "#22c55e", "Pending": "#f59e0b", "Rejected": "#ef4444"},
                hover_data=["full_name", "expected_loss"],
                labels={"probability_of_default": "PD", "loss_given_default": "LGD", "recommendation": "Décision"},
                title="PD × LGD (taille = Perte attendue)",
                opacity=0.7,
            )
            fig_bubble.update_layout(
                margin=dict(t=50, b=30, l=10, r=10), height=320,
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                xaxis=dict(tickformat=".0%"),
                yaxis=dict(tickformat=".0%"),
                legend=dict(orientation="h", yanchor="bottom", y=-0.25),
            )
            st.plotly_chart(fig_bubble, use_container_width=True)

    with tab5:
        st.markdown("### 📋 Données complètes du portefeuille")
        st.markdown("#### ⚠️ Top 10 clients à plus haut risque")
        top10 = df.nlargest(10, "probability_of_default")[[
            "full_name", "credit_score", "income", "employment_status",
            "probability_of_default", "loss_given_default", "expected_loss", "recommendation"
        ]].copy()
        top10.columns = ["Nom", "Score crédit", "Revenu", "Emploi", "PD", "LGD", "Perte attendue", "Décision"]
        top10["PD"]  = top10["PD"].map("{:.1%}".format)
        top10["LGD"] = top10["LGD"].map("{:.1%}".format)
        top10["Perte attendue"] = top10["Perte attendue"].map("{:,.0f} TND".format)
        top10["Revenu"] = top10["Revenu"].map("{:,.0f} TND".format)

        def style_decision(val):
            if val == "Approved": return "background-color:#dcfce7; color:#15803d; font-weight:600"
            if val == "Rejected": return "background-color:#fee2e2; color:#b91c1c; font-weight:600"
            return "background-color:#fef3c7; color:#b45309; font-weight:600"

        styled = top10.style.applymap(style_decision, subset=["Décision"])
        st.dataframe(styled, use_container_width=True, hide_index=True)

        st.markdown("#### 📐 Statistiques du portefeuille simulé")
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("PD moyenne",        f"{avg_pd:.2%}")
        s2.metric("LGD moyenne",       f"{df['loss_given_default'].mean():.2%}")
        s3.metric("Score crédit moyen", f"{avg_score:.0f}")
        s4.metric("Dette/revenu moyen", f"{df['debt_ratio'].mean():.2%}")

    with tab6:
        st.markdown("### 🔗 Power BI Dashboard")
        st.markdown(
            "Embed your published Power BI report here. "
            "Once you publish to **powerbi.com**, paste the embed URL below."
        )
        pbi_url = st.text_input(
            "Power BI embed URL",
            placeholder="https://app.powerbi.com/reportEmbed?reportId=...",
            help="In Power BI: File → Publish to web → copy the embed URL",
        )
        if pbi_url and pbi_url.startswith("https://"):
            st.components.v1.iframe(pbi_url, height=600, scrolling=True)
        else:
            st.info("📌 No embed URL configured yet — showing dashboard mockup.")
            st.markdown("---")

            col_a, col_b, col_c, col_d, col_e = st.columns(5)
            col_a.metric("Total clients",     f"{total:,}")
            col_b.metric("Loan volume (TND)", f"{df['exposure_at_default'].sum():,.0f}")
            col_c.metric("Approval rate",     f"{approval_rate:.1f}%")
            col_d.metric("Avg portfolio PD",  f"{avg_pd:.2%}")
            col_e.metric("Total EL (TND)",    f"{total_el:,.0f}")
            st.markdown("---")

            pc1, pc2 = st.columns(2)
            with pc1:
                risk_dist = df["risk_band"].value_counts().reset_index()
                risk_dist.columns = ["Bande de risque", "Clients"]
                order = ["Low", "Medium", "High", "Very High"]
                risk_dist["Bande de risque"] = pd.Categorical(
                    risk_dist["Bande de risque"], categories=order, ordered=True
                )
                risk_dist = risk_dist.sort_values("Bande de risque")
                fig_r = px.bar(
                    risk_dist, x="Bande de risque", y="Clients",
                    color="Bande de risque",
                    color_discrete_map={"Low": "#1D9E75", "Medium": "#EF9F27",
                                        "High": "#E24B4A", "Very High": "#A32D2D"},
                    title="Distribution des bandes de risque",
                )
                fig_r.update_layout(showlegend=False, height=300, margin=dict(t=40, b=10, l=10, r=10))
                st.plotly_chart(fig_r, use_container_width=True)

            with pc2:
                dec_dist = df["recommendation"].value_counts().reset_index()
                dec_dist.columns = ["Décision", "Clients"]
                fig_d = px.pie(
                    dec_dist, names="Décision", values="Clients",
                    color="Décision",
                    color_discrete_map={"Approved": "#22c55e", "Pending": "#f59e0b", "Rejected": "#ef4444"},
                    title="Répartition des décisions",
                    hole=0.5,
                )
                fig_d.update_layout(height=300, margin=dict(t=40, b=10, l=10, r=10))
                st.plotly_chart(fig_d, use_container_width=True)

            el_by_band = df.groupby("risk_band")["expected_loss"].sum().reset_index()
            el_by_band.columns = ["Bande", "Perte attendue (TND)"]
            fig_el_b = px.bar(
                el_by_band, x="Bande", y="Perte attendue (TND)",
                color="Bande",
                color_discrete_map={"Low": "#1D9E75", "Medium": "#EF9F27",
                                    "High": "#E24B4A", "Very High": "#A32D2D"},
                title="Perte attendue totale par bande de risque",
            )
            fig_el_b.update_layout(showlegend=False, height=280, margin=dict(t=40, b=10, l=10, r=10))
            st.plotly_chart(fig_el_b, use_container_width=True)

            st.markdown("---")
            st.markdown(
                "**How to publish to Power BI:**\n"
                "1. Run `etl_pipeline.py` → generates `warehouse.db`\n"
                "2. Open Power BI Desktop → Get Data → SQL Server (or SQLite ODBC for dev)\n"
                "3. Connect to `warehouse.db`, import `fact_credit_decisions`, `dim_client`, `dim_date`, `dim_risk_band`\n"
                "4. Build visuals → File → Publish to web → copy embed URL → paste above"
            )
