from app.models import RefundQuote, RefundQuoteRequest


def quote_refund(request: RefundQuoteRequest) -> RefundQuote:
    per_installment = request.amount_cents // request.installments
    return RefundQuote(
        order_id=request.order_id,
        amount_cents=request.amount_cents,
        installments=request.installments,
        per_installment_cents=per_installment,
    )
