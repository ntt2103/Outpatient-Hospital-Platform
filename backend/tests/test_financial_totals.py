import pytest

from app.billing import financial_totals


@pytest.mark.parametrize(
    ("base", "adjustments", "gross", "refunds", "corrections", "has_charges", "billed", "net", "state"),
    [
        (0, 0, 0, 0, 0, False, 0, 0, "NO_CHARGES"),
        (0, 0, 0, 0, 0, True, 0, 0, "NO_PAYMENT_REQUIRED"),
        (100, 0, 0, 0, 0, True, 100, 0, "UNPAID"),
        (300, 0, 100, 0, 0, True, 300, 100, "PARTIALLY_PAID"),
        (300, 0, 300, 0, 0, True, 300, 300, "PAID"),
        (300, -200, 300, 0, 0, True, 100, 300, "REFUND_DUE"),
        (300, -200, 300, 50, 0, True, 100, 250, "REFUND_DUE"),
        (300, -200, 300, 200, 0, True, 100, 100, "PAID"),
        (100, 0, 100, 0, -100, True, 100, 0, "UNPAID"),
        (100, 0, 100, 0, 0, True, 100, 100, "PAID"),
        (100, -100, 100, 100, 0, True, 0, 0, "NO_PAYMENT_REQUIRED"),
        (100, -100, 100, 100, 100, True, 0, 100, "REFUND_DUE"),
        (100, -100, 100, 200, 100, True, 0, 0, "NO_PAYMENT_REQUIRED"),
        (300, -200, 300, 200, 25, True, 100, 125, "REFUND_DUE"),
        (300, -200, 300, 225, 25, True, 100, 100, "PAID"),
        (100, 25, 100, 0, 0, True, 125, 100, "PARTIALLY_PAID"),
        (100, 25, 125, 0, 0, True, 125, 125, "PAID"),
        (100, 0, 100, 0, -1, True, 100, 99, "PARTIALLY_PAID"),
        (100, -25, 100, 10, -10, True, 75, 80, "REFUND_DUE"),
        (100, -99, 1, 0, 0, True, 1, 1, "PAID"),
        (10**12, 0, 10**12, 0, 0, True, 10**12, 10**12, "PAID"),
    ],
)
def test_financial_totals(base, adjustments, gross, refunds, corrections, has_charges, billed, net, state):
    result = financial_totals(base, adjustments, gross, refunds, corrections, has_charges, True, 123)
    assert result["billed_total"] == billed
    assert result["net_paid"] == net
    assert result["balance"] == billed - net
    assert result["amount_due"] == max(0, billed - net)
    assert result["refund_due"] == max(0, net - billed)
    assert result["financial_state"] == state
    assert result["has_open_reconciliation"] is True
    assert result["financial_version"] == 123
