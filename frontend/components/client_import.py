"""Shared CSV/XLSX client import UI — posts to /admin/etl/import-clients."""
import re

import pandas as pd
import requests
import streamlit as st

CLIENT_IMPORT_COLUMNS = [
    "full_name", "date_of_birth", "national_id", "phone_number", "email",
    "address", "city", "region", "postal_code", "country", "client_type",
    "account_number", "account_balance", "credit_score", "income",
    "employment_status", "employer_name", "occupation", "status", "notes",
]
CLIENT_REQUIRED_COLUMNS = [
    "full_name", "date_of_birth", "national_id", "client_type",
    "credit_score", "income", "employment_status",
]
CLIENT_TEMPLATE_ROWS = [
    {
        "full_name": "Ahmed Ben Ali",
        "date_of_birth": "1990-01-15",
        "national_id": "12345678",
        "phone_number": "+21620000000",
        "email": "ahmed.benali@example.com",
        "address": "15 Avenue Habib Bourguiba",
        "city": "Tunis",
        "region": "Grand Tunis",
        "postal_code": "1000",
        "country": "Tunisia",
        "client_type": "Individual",
        "account_number": "",
        "account_balance": 10000,
        "credit_score": 650,
        "income": 7000,
        "employment_status": "Employed",
        "employer_name": "Atelier Atlas",
        "occupation": "Comptable",
        "status": "Active",
        "notes": "",
    }
]

_COLUMN_ALIASES = {
    "full_name": "full_name",
    "date_of_birth": "date_of_birth",
    "national_id": "national_id",
    "cin": "national_id",
    "phone": "phone_number",
    "phone_number": "phone_number",
    "email": "email",
    "client_type": "client_type",
    "street_address": "address",
    "address": "address",
    "city": "city",
    "region": "region",
    "postal_code": "postal_code",
    "country": "country",
    "income": "income",
    "monthly_income": "income",
    "account_balance_tnd": "account_balance",
    "account_balance_mad": "account_balance",
    "account_balance": "account_balance",
    "credit_score": "credit_score",
    "account_number": "account_number",
    "employment_status": "employment_status",
    "employer_name": "employer_name",
    "occupation": "occupation",
    "client_status": "status",
    "status": "status",
    "internal_notes": "notes",
    "notes": "notes",
}


def normalize_import_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    normalized_columns = []
    for col in df.columns:
        normalized = str(col).strip().lower()
        normalized = re.sub(r"[^a-z0-9]+", "_", normalized).strip("_")
        normalized_columns.append(_COLUMN_ALIASES.get(normalized, normalized))
    df.columns = normalized_columns
    return df


def _default_api_error(response, default="Erreur") -> str:
    if response.status_code == 401:
        try:
            detail = response.json().get("detail", "")
            if detail == "Incorrect username or password":
                return "Identifiants incorrects"
        except Exception:
            pass
        return "Session expirée."
    try:
        detail = response.json().get("detail", default)
        if isinstance(detail, list):
            detail = detail[0]
        if isinstance(detail, dict):
            detail = detail.get("msg", str(detail))
        return str(detail)
    except Exception:
        return f"{default} (HTTP {response.status_code})"


def _upload_file(api_base: str, headers: dict, uploaded_file) -> requests.Response:
    files = {
        "file": (
            uploaded_file.name,
            uploaded_file.getvalue(),
            "text/csv" if uploaded_file.name.lower().endswith(".csv")
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }
    return requests.post(
        f"{api_base}/admin/etl/import-clients",
        headers=headers,
        files=files,
        timeout=60,
    )


def _show_import_result(result: dict, api_error_fn) -> None:
    st.success(
        f"{result.get('created', 0)} client(s) importé(s). "
        f"{result.get('skipped', 0)} ligne(s) ignorée(s)."
    )
    warehouse = result.get("warehouse_refresh", {})
    if warehouse.get("status") == "success":
        st.info(
            f"Warehouse rafraîchi: "
            f"{warehouse.get('clients_loaded', 0)} clients, "
            f"{warehouse.get('loans_loaded', 0)} crédits, "
            f"{warehouse.get('risk_rows', warehouse.get('features_built', 0))} lignes risque."
        )
    elif warehouse.get("status") == "failed":
        st.warning(
            f"Clients importés, mais refresh warehouse échoué: {warehouse.get('error')}"
        )

    errors = result.get("errors") or []
    if errors:
        st.warning(f"{len(errors)} ligne(s) non importée(s).")
        st.dataframe(pd.DataFrame(errors), use_container_width=True)
    else:
        st.balloons()


def render_client_import(
    api_base: str,
    token: str,
    *,
    key_prefix: str = "client_import",
    api_error_fn=None,
    on_import_success=None,
    show_navigate_button: bool = False,
    on_navigate=None,
) -> None:
    """Render unified client CSV/XLSX import (OLTP load + auto warehouse ETL)."""
    headers = {"Authorization": f"Bearer {token}"}
    parse_error = api_error_fn or _default_api_error

    st.markdown("### 📥 Import clients (CSV / Excel)")
    st.caption(
        "Validation, dédoublonnage, chargement en base opérationnelle, "
        "audit, puis rafraîchissement automatique du warehouse."
    )

    template_df = pd.DataFrame(CLIENT_TEMPLATE_ROWS, columns=CLIENT_IMPORT_COLUMNS)
    st.download_button(
        "⬇️ Télécharger le modèle CSV",
        data=template_df.to_csv(index=False).encode("utf-8"),
        file_name="modele_import_clients.csv",
        mime="text/csv",
        use_container_width=True,
        key=f"{key_prefix}_download_template",
    )

    st.markdown("#### Colonnes requises")
    st.code(", ".join(CLIENT_REQUIRED_COLUMNS), language="text")
    st.caption(
        "client_type: Individual ou Corporate. "
        "employment_status: Employed, Self-Employed, Unemployed, Retired ou Student."
    )

    uploaded = st.file_uploader(
        "Choisir un fichier clients",
        type=["csv", "xlsx", "xls"],
        accept_multiple_files=False,
        key=f"{key_prefix}_file",
    )

    if not uploaded:
        return

    try:
        name = uploaded.name.lower()
        raw_df = pd.read_csv(uploaded) if name.endswith(".csv") else pd.read_excel(uploaded)
        import_df = normalize_import_columns(raw_df)
        missing = [c for c in CLIENT_REQUIRED_COLUMNS if c not in import_df.columns]

        if missing:
            st.error("Colonnes manquantes: " + ", ".join(missing))
            st.dataframe(import_df.head(10), use_container_width=True)
            return

        extra_cols = [c for c in import_df.columns if c not in CLIENT_IMPORT_COLUMNS]
        if extra_cols:
            st.warning("Colonnes ignorées: " + ", ".join(extra_cols))

        import_df = (
            import_df[[c for c in CLIENT_IMPORT_COLUMNS if c in import_df.columns]]
            .copy()
            .reset_index(drop=True)
        )
        st.success(f"{len(import_df)} ligne(s) détectée(s).")
        st.dataframe(import_df.head(20), use_container_width=True)
        uploaded.seek(0)

        col_a, col_b = st.columns([1, 2])
        with col_a:
            do_import = st.button(
                "📥 Importer via ETL",
                type="primary",
                use_container_width=True,
                key=f"{key_prefix}_submit",
            )
        with col_b:
            st.caption(
                "Le fichier transite par le pipeline ETL puis met à jour le warehouse."
            )

        if not do_import:
            return

        with st.spinner("Import ETL en cours..."):
            response = _upload_file(api_base, headers, uploaded)

        if response.status_code == 200:
            result = response.json()
            if on_import_success:
                on_import_success()
            _show_import_result(result, parse_error)

            if show_navigate_button and on_navigate:
                if st.button(
                    "📋 Voir la liste des clients",
                    type="secondary",
                    use_container_width=True,
                    key=f"{key_prefix}_goto_list",
                ):
                    on_navigate()
        else:
            st.error(f"❌ {parse_error(response, 'Erreur import ETL')}")

    except ImportError:
        st.error(
            "Lecture Excel impossible: installez openpyxl "
            "(`pip install -r requirements.txt` dans le dossier frontend)."
        )
    except Exception as exc:
        st.error(f"Erreur de lecture du fichier: {exc}")
