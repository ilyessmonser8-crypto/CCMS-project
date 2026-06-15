"""
CCMS – Admin ETL page (Streamlit)
Unified import + warehouse pipeline controls.
"""
import streamlit as st
import requests
import pandas as pd

from components.client_import import render_client_import


def _api_error(response, default="Erreur"):
    try:
        detail = response.json().get("detail", default)
        return detail if isinstance(detail, str) else str(detail)
    except Exception:
        return f"{default} (HTTP {response.status_code})"


def render(api_base: str, token: str, on_import_success=None, on_navigate=None):
    headers = {"Authorization": f"Bearer {token}"}

    st.markdown("## ⚙️ ETL Pipeline — Data Warehouse")
    st.markdown(
        "Extract, transform, and load operational data into the analytics "
        "warehouse (`warehouse.db`). Builds the v2 star schema: **dim_client**, "
        "**fact_credit_decisions**, and **fact_credit_risk** for BI and ML scoring."
    )

    render_client_import(
        api_base,
        token,
        key_prefix="etl",
        on_import_success=on_import_success,
        show_navigate_button=on_navigate is not None,
        on_navigate=on_navigate,
    )

    st.divider()

    # ── Run ETL ───────────────────────────────────────────────────────────────
    st.markdown("### 🔄 Rafraîchir le warehouse")
    st.caption("Relance le pipeline sans nouveau fichier (après des changements manuels en base).")

    col_btn, col_info = st.columns([1, 3])
    with col_btn:
        run = st.button("▶ Run ETL Now", type="primary", use_container_width=True)

    if run:
        with st.spinner("Running ETL pipeline…"):
            try:
                r = requests.post(f"{api_base}/admin/etl/run", headers=headers, timeout=60)
                if r.status_code == 200:
                    result = r.json()
                    st.success(
                        f"✅ ETL completed in **{result.get('duration_ms', 0)} ms**  |  "
                        f"Clients: **{result.get('clients_loaded', 0)}**  |  "
                        f"Loans: **{result.get('loans_loaded', 0)}**  |  "
                        f"Risk rows: **{result.get('risk_rows', result.get('features_built', 0))}**"
                    )
                    st.json(result)
                elif r.status_code == 403:
                    st.error("❌ Access denied — admin role required.")
                else:
                    st.error(f"ETL failed ({r.status_code}): {r.json().get('detail', r.text)}")
            except requests.exceptions.ConnectionError:
                st.error("⚠️ Cannot reach the backend. Make sure FastAPI is running.")

    st.divider()

    # ── Warehouse summary ─────────────────────────────────────────────────────
    st.markdown("### 📦 Warehouse Summary")
    try:
        r = requests.get(f"{api_base}/admin/etl/warehouse-summary", headers=headers, timeout=10)
        if r.status_code == 200:
            s = r.json()
            if "error" in s:
                st.info(s["error"])
            else:
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Clients loaded",  s.get("dim_clients", 0))
                c2.metric("Decisions loaded", s.get("fact_loans", 0))
                c3.metric("Risk fact rows",  s.get("fact_credit_risk", 0))
                c4.metric("Avg credit score", f"{s.get('avg_credit_score', 0):.0f}")

                c5, c6 = st.columns(2)
                c5.metric("Avg portfolio PD",   f"{s.get('avg_portfolio_pd', 0):.2%}")
                c6.metric("Total expected loss", f"{s.get('total_expected_loss', 0):,.2f} TND")

                col_r, col_c = st.columns(2)
                with col_r:
                    rd = s.get("risk_band_distribution", {})
                    if rd:
                        df_r = pd.DataFrame(list(rd.items()), columns=["Risk Band", "Clients"])
                        st.markdown("**Risk band distribution**")
                        st.dataframe(df_r, hide_index=True, use_container_width=True)
                with col_c:
                    cd = s.get("churn_risk_distribution", {})
                    if cd:
                        df_c = pd.DataFrame(list(cd.items()), columns=["Churn Risk", "Clients"])
                        st.markdown("**Churn risk distribution**")
                        st.dataframe(df_c, hide_index=True, use_container_width=True)
        elif r.status_code == 403:
            st.warning("Admin access required to view warehouse summary.")
    except requests.exceptions.ConnectionError:
        st.warning("Backend unreachable — cannot fetch warehouse summary.")

    st.divider()

    # ── ETL history ───────────────────────────────────────────────────────────
    st.markdown("### 🕓 ETL Run History")
    try:
        r = requests.get(f"{api_base}/admin/etl/history", headers=headers, timeout=10)
        if r.status_code == 200:
            history = r.json()
            if not history:
                st.info("No ETL runs recorded yet. Click **Run ETL Now** to start.")
            else:
                df = pd.DataFrame(history)
                rename_map = {
                    "id": "Run #", "run_at": "Timestamp", "status": "Status",
                    "clients_loaded": "Clients", "loans_loaded": "Loans",
                    "duration_ms": "Duration (ms)", "error_message": "Error",
                }
                if "risk_rows" in df.columns:
                    rename_map["risk_rows"] = "Risk Rows"
                elif "features_built" in df.columns:
                    rename_map["features_built"] = "Risk Rows"
                df = df.rename(columns=rename_map)

                def _color(val):
                    if val == "success":
                        return "color: green; font-weight: bold"
                    if val == "failed":
                        return "color: red; font-weight: bold"
                    return ""

                st.dataframe(
                    df.style.applymap(_color, subset=["Status"]),
                    hide_index=True,
                    use_container_width=True,
                )
    except requests.exceptions.ConnectionError:
        st.warning("Backend unreachable — cannot fetch ETL history.")
