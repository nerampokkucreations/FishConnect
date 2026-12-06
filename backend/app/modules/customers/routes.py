"""Stall customer and credit endpoints (SRS M13, M14).

* ``/stall/customers``                 list / add customers; profile, notes, status,
                                       purchase history
* ``/stall/customers/{id}/credit``     enable and change credit; ledger, statement,
                                       repayments, write-offs
* ``/stall/credit/accounts``           receivables with aging

The stall is always the server-resolved tenant's; another stall's customer is not found.
"""

from __future__ import annotations

from flask import Blueprint, jsonify

from app.core.validation import validate_json, validate_query
from app.modules.auth.access import current_user
from app.modules.customers import credit, services
from app.modules.customers.schemas import (
    BlockSchema,
    CreditSetupSchema,
    CreditUpdateSchema,
    CustomerCreateSchema,
    CustomerListSchema,
    CustomerUpdateSchema,
    HistorySchema,
    LedgerSchema,
    ReceivablesSchema,
    RepaymentSchema,
    StatementSchema,
    StatusReasonSchema,
    WriteOffSchema,
)
from app.modules.tenancy.access import (
    current_tenant,
    require_any_tenant_permission,
    require_tenant_permission,
)

customers_bp = Blueprint("stall_customers", __name__, url_prefix="/stall/customers")
credit_bp = Blueprint("stall_credit", __name__, url_prefix="/stall/credit")

VIEW, MANAGE, SELL = "customers.view", "customers.manage", "walkin.sell"
CREDIT_MANAGE, CREDIT_COLLECT, CREDIT_SELL = "credit.manage", "credit.collect", "credit.sell"


# ---------------------------------------------------------------- customers


@customers_bp.get("")
@require_any_tenant_permission(VIEW, MANAGE, SELL)  # counter staff pick a customer (M11-F4)
@validate_query(CustomerListSchema)
def list_customers(query):
    return jsonify(services.list_customers(current_tenant(), query))


@customers_bp.post("")
@require_any_tenant_permission(MANAGE, SELL)  # "add a stall customer" at the counter
@validate_json(CustomerCreateSchema)
def create_customer(body):
    customer = services.create_customer(current_tenant(), current_user(), body)
    return jsonify({"customer": customer}), 201


@customers_bp.get("/<customer_id>")
@require_any_tenant_permission(VIEW, MANAGE)
def get_customer(customer_id):
    return jsonify({"customer": services.get_customer_detail(current_tenant(), customer_id)})


@customers_bp.patch("/<customer_id>")
@require_tenant_permission(MANAGE)
@validate_json(CustomerUpdateSchema)
def update_customer(customer_id, body):
    customer = services.update_customer(current_tenant(), current_user(), customer_id, body)
    return jsonify({"customer": customer})


@customers_bp.post("/<customer_id>/block")
@require_tenant_permission(MANAGE)
@validate_json(BlockSchema)
def block(customer_id, body):
    customer = services.set_status(
        current_tenant(), current_user(), customer_id, "block", body["reason"]
    )
    return jsonify({"customer": customer})


def _status_route(action: str):
    @require_tenant_permission(MANAGE)
    @validate_json(StatusReasonSchema)  # {} or {"reason": ...}
    def view(customer_id, body):
        customer = services.set_status(
            current_tenant(), current_user(), customer_id, action, body.get("reason")
        )
        return jsonify({"customer": customer})

    return view


for _action in ("unblock", "deactivate", "activate"):
    customers_bp.add_url_rule(
        f"/<customer_id>/{_action}",
        endpoint=f"customer_{_action}",
        methods=["POST"],
        view_func=_status_route(_action),
    )


@customers_bp.get("/<customer_id>/history")
@require_any_tenant_permission(VIEW, MANAGE)
@validate_query(HistorySchema)
def history(customer_id, query):
    return jsonify(services.purchase_history(current_tenant(), customer_id, query))


# ---------------------------------------------------------------- credit


@customers_bp.post("/<customer_id>/credit")
@require_tenant_permission(CREDIT_MANAGE)
@validate_json(CreditSetupSchema)
def enable_credit(customer_id, body):
    return jsonify(credit.enable_credit(current_tenant(), current_user(), customer_id, body)), 201


@customers_bp.patch("/<customer_id>/credit")
@require_tenant_permission(CREDIT_MANAGE)
@validate_json(CreditUpdateSchema)
def update_credit(customer_id, body):
    return jsonify(credit.update_credit(current_tenant(), current_user(), customer_id, body))


@customers_bp.get("/<customer_id>/credit/transactions")
@require_any_tenant_permission(VIEW, CREDIT_MANAGE, CREDIT_COLLECT, CREDIT_SELL)
@validate_query(LedgerSchema)
def credit_ledger(customer_id, query):
    return jsonify(credit.ledger(current_tenant(), customer_id, query))


@customers_bp.get("/<customer_id>/credit/statement")
@require_any_tenant_permission(VIEW, CREDIT_MANAGE, CREDIT_COLLECT)
@validate_query(StatementSchema)
def credit_statement(customer_id, query):
    return jsonify(credit.statement(current_tenant(), customer_id, query))


@customers_bp.post("/<customer_id>/credit/repayments")
@require_tenant_permission(CREDIT_COLLECT)
@validate_json(RepaymentSchema)
def repayment(customer_id, body):
    result, created = credit.record_repayment(current_tenant(), current_user(), customer_id, body)
    return jsonify(result), 201 if created else 200


@customers_bp.post("/<customer_id>/credit/write-offs")
@require_tenant_permission(CREDIT_MANAGE)
@validate_json(WriteOffSchema)
def write_off(customer_id, body):
    result, created = credit.write_off(current_tenant(), current_user(), customer_id, body)
    return jsonify(result), 201 if created else 200


@credit_bp.get("/accounts")
@require_any_tenant_permission(CREDIT_MANAGE, CREDIT_COLLECT, VIEW)
@validate_query(ReceivablesSchema)
def receivables(query):
    return jsonify(credit.receivables(current_tenant(), query))
