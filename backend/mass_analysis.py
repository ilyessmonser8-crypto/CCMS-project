import argparse
import csv

from database import SessionLocal
from models import Client
from scoring import calculate_credit_risk


def run_bulk_analysis(amount, output_path=None):
    db = SessionLocal()
    try:
        clients = db.query(Client).order_by(Client.id).all()
        if not clients:
            print("No clients found in the database.")
            return 1

        rows = []
        summary = {"Approved": 0, "Pending": 0, "Rejected": 0}

        for client in clients:
            income = client.income or 0.0
            credit_score = client.credit_score or 500
            employment_status = client.employment_status or "Employed"
            account_balance = client.account_balance or 0.0

            risk = calculate_credit_risk(
                income=income,
                amount=amount,
                credit_score=credit_score,
                employment_status=employment_status,
                account_balance=account_balance,
            )

            recommendation = risk.get("recommendation", "Unknown")
            summary[recommendation] = summary.get(recommendation, 0) + 1

            rows.append({
                "client_id": client.id,
                "full_name": client.full_name,
                "credit_score": credit_score,
                "income": income,
                "account_balance": account_balance,
                "employment_status": employment_status,
                "requested_amount": amount,
                "recommendation": recommendation,
                "probability_of_default": risk.get("probability_of_default", 0),
                "loss_given_default": risk.get("loss_given_default", 0),
                "exposure_at_default": risk.get("exposure_at_default", 0),
                "expected_loss": risk.get("expected_loss", 0),
                "debt_ratio": risk.get("debt_ratio", 0),
                "loan_to_income": risk.get("loan_to_income", 0),
            })

        print(f"Analyzed {len(rows)} clients for loan amount {amount:.2f} TND.")
        print("Summary:")
        for key in ["Approved", "Pending", "Rejected"]:
            print(f"  {key}: {summary.get(key, 0)}")

        if output_path:
            fieldnames = [
                "client_id",
                "full_name",
                "credit_score",
                "income",
                "account_balance",
                "employment_status",
                "requested_amount",
                "recommendation",
                "probability_of_default",
                "loss_given_default",
                "exposure_at_default",
                "expected_loss",
                "debt_ratio",
                "loan_to_income",
            ]
            with open(output_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            print(f"Results written to {output_path}")

        return 0
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run bulk credit risk preview for all clients.")
    parser.add_argument("--amount", type=float, default=50000.0, help="Requested loan amount to analyze for each client.")
    parser.add_argument("--output", type=str, default="bulk_analysis.csv", help="Optional CSV output file path.")
    args = parser.parse_args()
    raise SystemExit(run_bulk_analysis(args.amount, args.output))
