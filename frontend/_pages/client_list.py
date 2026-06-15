import streamlit as st

from helpers import api_put, api_delete, api_error, navigate, refresh, status_badge, score_info


def render(clients, loans_by_client, role):
    st.markdown("<div class='section-title'>📋 Liste des clients</div>", unsafe_allow_html=True)
    st.markdown("<div class='section-sub'>Consultez, modifiez ou supprimez les clients enregistrés</div>", unsafe_allow_html=True)

    if not clients:
        st.info("Aucun client enregistré.")
        if st.button("➕ Ajouter le premier client", type="primary"):
            navigate("add")
            st.rerun()
        st.stop()

    col1, col2, col3 = st.columns([3, 1, 1])
    with col1:
        search = st.text_input("🔍 Rechercher", placeholder="Nom, CIN, ville, email...",
                               label_visibility="collapsed", key="l_search")
    with col2:
        f_dec  = st.selectbox("Décision", ["Tous", "Approuvé", "Refusé", "En attente", "Aucun"],
                              label_visibility="collapsed", key="l_dec")
    with col3:
        f_type = st.selectbox("Type", ["Tous", "Individual", "Corporate"],
                              label_visibility="collapsed", key="l_type")

    DM = {"Approuvé": "Approved", "Refusé": "Rejected", "En attente": "Pending"}

    def latest_loan(cid):
        ls = loans_by_client.get(cid, [])
        return ls[-1] if ls else None

    filtered = list(clients)
    if search:
        q = search.lower()
        filtered = [c for c in filtered if any(
            q in str(c.get(f, "") or "").lower()
            for f in ["full_name", "national_id", "city", "account_number", "email", "phone_number"]
        )]
    if f_type != "Tous":
        filtered = [c for c in filtered if c.get("client_type") == f_type]
    if f_dec != "Tous":
        want = DM.get(f_dec)
        if f_dec == "Aucun":
            filtered = [c for c in filtered if not latest_loan(c["id"])]
        else:
            filtered = [c for c in filtered
                        if latest_loan(c["id"]) and latest_loan(c["id"]).get("status") == want]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Affichés", len(filtered))
    m2.metric("✅ Approuvés",   sum(1 for c in filtered if latest_loan(c["id"]) and latest_loan(c["id"]).get("status") == "Approved"))
    m3.metric("❌ Refusés",     sum(1 for c in filtered if latest_loan(c["id"]) and latest_loan(c["id"]).get("status") == "Rejected"))
    m4.metric("🔘 Sans crédit", sum(1 for c in filtered if not latest_loan(c["id"])))

    st.markdown("---")

    btn_col1, _ = st.columns([1, 4])
    with btn_col1:
        if st.button("➕ Ajouter un client", type="primary", use_container_width=True, key="l_add_btn"):
            navigate("add")
            st.rerun()

    st.markdown("")

    if not filtered:
        st.warning("Aucun client ne correspond aux filtres.")
        return

    for c in filtered:
        ll   = latest_loan(c["id"])
        lbl, lc, lbg = status_badge(ll["status"] if ll else None)
        cr   = c.get("credit_score") or 0
        cr_label, cr_color = score_info(cr)
        loans_count = len(loans_by_client.get(c["id"], []))

        with st.expander(
            f"**{c.get('full_name','—')}**  ·  {c.get('client_type','—')}  "
            f"·  Score: {cr}  ·  {loans_count} crédit(s)  ·  {lbl}"
        ):
            st.markdown(f"""
            <div style='background:linear-gradient(135deg,#003d99,#0055cc);
                        border-radius:12px; padding:16px 20px; color:white; margin-bottom:16px'>
                <div style='display:flex; justify-content:space-between;
                            align-items:center; flex-wrap:wrap; gap:10px'>
                    <div>
                        <div style='font-size:1.1rem; font-weight:700'>{c.get("full_name","—")}</div>
                        <div style='opacity:0.75; font-size:0.82rem; margin-top:4px'>
                            CIN: {c.get("national_id","—")} · Compte: {c.get("account_number","—")} · {c.get("city","—")}
                        </div>
                    </div>
                    <div style='display:flex; gap:8px; flex-wrap:wrap; align-items:center'>
                        <span style='background:{lbg}; color:{lc}; border-radius:20px;
                                     padding:4px 12px; font-weight:600; font-size:0.82rem'>{lbl}</span>
                        <span style='background:rgba(255,255,255,0.15); border-radius:16px;
                                     padding:4px 12px; font-size:0.8rem'>
                            Score: <b style='color:{"#86efac" if cr>=700 else "#fcd34d"}'>{cr} ({cr_label})</b>
                        </span>
                    </div>
                </div>
            </div>
            """, unsafe_allow_html=True)

            q1, q2, q3, q4 = st.columns(4)
            q1.metric("Revenu",  f"{c.get('income',0) or 0:,.0f} TND")
            q2.metric("Solde",   f"{c.get('account_balance',0) or 0:,.0f} TND")
            q3.metric("Emploi",  c.get("employment_status", "—"))
            q4.metric("Statut",  c.get("status", "—"))

            t_view, t_edit, t_loans = st.tabs(["👁️ Fiche", "✏️ Modifier", "💳 Crédits"])

            with t_view:
                a, b = st.columns(2)
                with a:
                    st.markdown(f"**Naissance :** {c.get('date_of_birth','—')}")
                    st.markdown(f"**Téléphone :** {c.get('phone_number','—')}")
                    st.markdown(f"**Email :** {c.get('email','—')}")
                    st.markdown(f"**Adresse :** {c.get('address','—')}, {c.get('city','—')}")
                with b:
                    st.markdown(f"**Employeur :** {c.get('employer_name','—')}")
                    st.markdown(f"**Profession :** {c.get('occupation','—')}")
                    st.markdown(f"**Région :** {c.get('region','—')}")
                    st.markdown(f"**Pays :** {c.get('country','—')}")
                if c.get("notes"):
                    st.info(f"📝 {c['notes']}")

                if st.button(f"💳 Analyser un crédit pour ce client",
                             key=f"goto_credit_{c['id']}", type="primary", use_container_width=True):
                    navigate("credit", c["id"])
                    st.rerun()

            with t_edit:
                with st.form(f"edit_form_{c['id']}"):
                    e1, e2 = st.columns(2)
                    with e1:
                        ep  = st.text_input("Téléphone",  value=c.get("phone_number","") or "", key=f"ep_{c['id']}")
                        em  = st.text_input("Email",       value=c.get("email","") or "",        key=f"em_{c['id']}")
                        ea  = st.text_input("Adresse",     value=c.get("address","") or "",      key=f"ea_{c['id']}")
                        eci = st.text_input("Ville",       value=c.get("city","") or "",         key=f"eci_{c['id']}")
                    with e2:
                        er  = st.text_input("Région",      value=c.get("region","") or "",       key=f"er_{c['id']}")
                        ez  = st.text_input("Code postal", value=c.get("postal_code","") or "",  key=f"ez_{c['id']}")
                        ecy = st.text_input("Pays",        value=c.get("country","Tunisia") or "Tunisia", key=f"ecy_{c['id']}")

                    e1, e2, e3 = st.columns(3)
                    with e1:
                        ei = st.number_input("Revenu (TND)", min_value=0.0,
                                             value=float(c.get("income") or 0), step=500.0, key=f"ei_{c['id']}")
                        eb = st.number_input("Solde (TND)", min_value=0.0,
                                             value=float(c.get("account_balance") or 0), step=1000.0, key=f"eb_{c['id']}")
                    with e2:
                        ecs = st.number_input("Score crédit", min_value=0, max_value=850,
                                              value=int(c.get("credit_score") or 0), key=f"ecs_{c['id']}")
                        emp_list = ["Employed", "Self-Employed", "Unemployed", "Retired", "Student"]
                        cur_emp  = c.get("employment_status", "Employed") or "Employed"
                        ee = st.selectbox("Statut emploi", emp_list,
                                          index=emp_list.index(cur_emp) if cur_emp in emp_list else 0,
                                          key=f"ee_{c['id']}")
                    with e3:
                        eel = st.text_input("Employeur",  value=c.get("employer_name","") or "", key=f"eel_{c['id']}")
                        eoc = st.text_input("Profession", value=c.get("occupation","") or "",    key=f"eoc_{c['id']}")

                    e1, e2 = st.columns(2)
                    with e1:
                        stat_list = ["Active", "Inactive", "Suspended"]
                        cur_stat  = c.get("status", "Active") or "Active"
                        es = st.selectbox("Statut", stat_list,
                                          index=stat_list.index(cur_stat) if cur_stat in stat_list else 0,
                                          key=f"es_{c['id']}")
                    with e2:
                        en = st.text_area("Notes", value=c.get("notes","") or "", height=68, key=f"en_{c['id']}")

                    save_edit = st.form_submit_button("💾 Enregistrer les modifications",
                                                      type="primary", use_container_width=True)

                if save_edit:
                    payload = {
                        "phone_number":      ep or None,
                        "email":             em or None,
                        "address":           ea or None,
                        "city":              eci or None,
                        "region":            er or None,
                        "postal_code":       ez or None,
                        "country":           ecy or None,
                        "income":            ei if ei > 0 else None,
                        "account_balance":   eb,
                        "credit_score":      ecs if ecs > 0 else None,
                        "employment_status": ee,
                        "employer_name":     eel or None,
                        "occupation":        eoc or None,
                        "status":            es,
                        "notes":             en or None,
                    }
                    payload = {k: v for k, v in payload.items()
                               if v is not None or k == "account_balance"}
                    try:
                        r = api_put(f"/clients/{c['id']}", payload)
                        if r.status_code == 200:
                            st.success("✅ Client mis à jour !")
                            refresh()
                            st.rerun()
                        else:
                            st.error(f"❌ {api_error(r)}")
                    except Exception as ex:
                        st.error(f"❌ {ex}")

                if role == "admin":
                    with st.expander("🗑️ Supprimer ce client (admin uniquement)"):
                        st.warning("⚠️ Cette action est irréversible et supprime aussi tous ses crédits.")
                        conf = st.text_input("Tapez SUPPRIMER pour confirmer", key=f"conf_{c['id']}")
                        if st.button("Confirmer la suppression", key=f"delbtn_{c['id']}", type="secondary"):
                            if conf.strip().upper() == "SUPPRIMER":
                                try:
                                    r = api_delete(f"/clients/{c['id']}")
                                    if r.status_code == 200:
                                        st.success("✅ Client supprimé.")
                                        refresh()
                                        st.rerun()
                                    else:
                                        st.error(f"❌ {api_error(r)}")
                                except Exception as ex:
                                    st.error(f"❌ {ex}")
                            else:
                                st.error("Tapez exactement SUPPRIMER.")

            with t_loans:
                client_loans = loans_by_client.get(c["id"], [])
                if client_loans:
                    for ln in client_loans:
                        l_lbl, l_color, l_bg = status_badge(ln.get("status"))
                        amt   = ln.get("amount", 0) or 0
                        el    = ln.get("expected_loss", 0) or 0
                        pd_e  = ln.get("probability_of_default") or 0
                        lgd_e = ln.get("loss_given_default") or 0
                        ead_e = ln.get("exposure_at_default") or amt
                        st.markdown(f"""
                        <div style='border-left:5px solid {l_color}; background:{l_bg};
                                    border-radius:9px; padding:12px 16px; margin-bottom:10px'>
                            <div style='display:flex; justify-content:space-between; align-items:center'>
                                <b>Crédit #{ln.get("id")}</b>
                                <span style='color:{l_color}; font-weight:600'>{l_lbl}</span>
                            </div>
                            <div style='display:flex; gap:24px; margin-top:8px;
                                        font-size:0.88rem; color:#374151; flex-wrap:wrap'>
                                <span>💵 <b>{amt:,.0f} TND</b></span>
                                <span>⚠️ Perte attendue: <b>{el:,.0f} TND</b></span>
                                <span>📉 PD: <b>{pd_e:.1%}</b></span>
                                <span>LGD: <b>{lgd_e:.1%}</b></span>
                                <span>EAD: <b>{ead_e:,.0f} TND</b></span>
                                <span>IFRS 9: <b>{"Stage 1" if pd_e < 0.05 else "Stage 2" if pd_e < 0.30 else "Stage 3"}</b></span>
                            </div>
                        </div>
                        """, unsafe_allow_html=True)

                    if role == "admin":
                        del_id = st.selectbox(
                            "Supprimer un crédit",
                            [ln["id"] for ln in client_loans],
                            format_func=lambda x: f"Crédit #{x}",
                            key=f"del_loan_sel_{c['id']}"
                        )
                        if st.button("🗑️ Supprimer", key=f"del_loan_btn_{c['id']}", type="secondary"):
                            try:
                                r = api_delete(f"/loans/{del_id}")
                                if r.status_code == 200:
                                    st.success("✅ Crédit supprimé.")
                                    refresh()
                                    st.rerun()
                                else:
                                    st.error(f"❌ {api_error(r)}")
                            except Exception as ex:
                                st.error(f"❌ {ex}")
                else:
                    st.info("Aucun crédit pour ce client.")
                    if st.button("💳 Soumettre une demande de crédit",
                                 key=f"loan_btn_{c['id']}", type="primary", use_container_width=True):
                        navigate("credit", c["id"])
                        st.rerun()
