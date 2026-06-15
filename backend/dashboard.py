# backend/dashboard.py
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import text
from database import get_db
from auth import get_current_user

router = APIRouter(prefix="/api/reports", tags=["Business Intelligence"])


@router.get("/portfolio-summary")
def get_portfolio_summary(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Portfolio-level risk summary grouped by IFRS 9 stage.

    Fixes applied vs original:
    - Queries the actual `loans` table, not the non-existent `ml_risk_logs`.
    - IFRS 9 thresholds corrected to match scoring.py: 0.05 / 0.30 (not 0.03 / 0.15).
    - Role check corrected: app only has "agent" and "admin" (not "Manager"/"Analyst").
    """
    if current_user.get("role") not in ["agent", "admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied.",
        )

    query = text("""
        WITH staged AS (
            SELECT
                id                          AS loan_id,
                exposure_at_default         AS ead,
                probability_of_default      AS pd,
                loss_given_default          AS lgd,
                expected_loss,
                CASE
                    WHEN probability_of_default < 0.05 THEN 'Stage 1'
                    WHEN probability_of_default < 0.30 THEN 'Stage 2'
                    ELSE                                    'Stage 3'
                END AS ifrs9_stage
            FROM loans
            WHERE probability_of_default IS NOT NULL
        )
        SELECT
            ifrs9_stage                     AS stage,
            COUNT(loan_id)                  AS total_accounts,
            ROUND(SUM(ead), 2)              AS total_ead,
            ROUND(SUM(expected_loss), 2)    AS total_expected_loss,
            ROUND(AVG(pd) * 100, 2)         AS avg_pd_pct
        FROM staged
        GROUP BY ifrs9_stage
        ORDER BY ifrs9_stage
    """)

    try:
        result = db.execute(query).mappings().all()
        return [dict(row) for row in result]
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Portfolio summary query failed: {str(e)}",
        )
