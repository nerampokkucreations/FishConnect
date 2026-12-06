"""Daily prices, price history, publishing, cleaning options and estimates through the API
(SRS M09, M10). Preparation styles are test data entered by the super admin."""

from decimal import Decimal

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.modules.pricing import prices as price_service
from app.modules.pricing.models import ProductPrice
from app.modules.stalls.models import Stall
from app.modules.tenancy.models import Tenant
from tests.catalog_helpers import create_product
from tests.helpers import code, employee_session
from tests.purchase_helpers import count, stall_with_products
from tests.stall_helpers import admin_client

pytestmark = pytest.mark.db

STYLES_ADMIN = "/api/v1/admin/catalog/preparation-styles"
STYLES_PUBLIC = "/api/v1/catalog/preparation-styles"
PRODUCTS = "/api/v1/stall/products"
PRICES = "/api/v1/stall/prices"

# code: (English, Malayalam, default yield or None for whole fish, sort order)
STYLES = {
    "WHOLE": ("Whole fish", "മുഴുവൻ", None, 1),
    "CLEANED": ("Cleaned", "വൃത്തിയാക്കിയത്", "70", 2),
    "DESCALED": ("Descaled", "ചെതുമ്പൽ കളഞ്ഞത്", "92", 3),
    "HEAD_REMOVED": ("Head removed", "തല കളഞ്ഞത്", "80", 4),
    "CURRY_CUT": ("Curry cut", "കറി കട്ട്", "65", 5),
    "FRY_CUT": ("Fry cut", "ഫ്രൈ കട്ട്", "68", 6),
}


def create_style(admin, style_code, **extra):
    en, ml, yield_pct, order = STYLES[style_code]
    body = {"code": style_code, "name_en": en, "name_ml": ml, "sort_order": order}
    if yield_pct is None:
        body["is_whole"] = True
    else:
        body["default_yield_pct"] = yield_pct
    response = admin.post(STYLES_ADMIN, {**body, **extra})
    assert response.status_code == 201, response.get_json()
    return response.get_json()["style"]


def option(style, default=False, charge_type="NONE", amount="0", **extra):
    return {
        "style": style,
        "charge_type": charge_type,
        "charge_amount": amount,
        "is_default": default,
        **extra,
    }


def put_options(api, product, options):
    return api.put(f"{PRODUCTS}/{product}/preparations", {"options": options})


def set_prices(api, items, **extra):
    body = {
        "items": [
            {"product": p, "unit_price": price, **(more[0] if more else {})}
            for p, price, *more in items
        ],
        **extra,
    }
    return api.post(PRICES, body)


def board_row(api, product):
    rows = api.get(PRICES).get_json()["products"]
    return next(r for r in rows if r["product"]["id"] == product)


def make_visible(app, api):
    """Approval itself is tested elsewhere: here the stall is simply made public."""
    with app.app_context():
        tenant = db.session.execute(
            sa.select(Tenant).where(Tenant.public_id == api.tenant_id)
        ).scalar_one()
        tenant.status = "ACTIVE"
        db.session.execute(
            sa.update(Stall).where(Stall.tenant_id == tenant.id).values(status="ACTIVE")
        )
        db.session.commit()
    return api.get("/api/v1/stall/profile").get_json()["stall"]["slug"]


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def styles(admin):
    return {key: create_style(admin, key) for key in STYLES}


@pytest.fixture
def products(api, db_app, admin, styles):
    return stall_with_products(api, db_app, admin)


@pytest.fixture
def owner(api, products):
    return api


@pytest.fixture
def curry_cut_mathi(owner, products):
    """Mathi: whole (default, free), curry cut Rs 30/kg on gross at 65%, cleaned Rs 20 per
    line at the counter only. Rs 240/kg, published today."""
    response = put_options(
        owner,
        products["mathi"],
        [
            option("WHOLE", True),
            option("CURRY_CUT", charge_type="PER_KG_GROSS", amount="30.00"),
            option("CLEANED", charge_type="FLAT_PER_LINE", amount="20", available_online=False),
        ],
    )
    assert response.status_code == 200, response.get_json()
    assert set_prices(owner, [(products["mathi"], "240.00")]).status_code == 200
    return products["mathi"]


@pytest.fixture
def public(db_app, owner, curry_cut_mathi, make_api):
    slug = make_visible(db_app, owner)
    return make_api(), f"/api/v1/stalls/{slug}"


# ---------------------------------------------------------------- preparation styles


def test_style_master_is_super_admin_data(admin, api, db_app, styles, make_api):
    anon = make_api()
    listed = anon.get(STYLES_PUBLIC).get_json()["styles"]
    assert [s["code"] for s in listed] == list(STYLES)
    whole = listed[0]
    assert whole["is_whole"] and whole["default_yield_pct"] == "100.00"
    assert whole["name"] == {"en": "Whole fish", "ml": "മുഴുവൻ"}
    assert listed[4]["default_yield_pct"] == "65.00"

    dup = admin.post(STYLES_ADMIN, {"code": "WHOLE", "name_en": "Whole", "name_ml": "മുഴുവൻ"})
    assert code(dup) in ("PREPARATION_STYLE_EXISTS", "VALIDATION_FAILED")
    bad = admin.post(
        STYLES_ADMIN,
        {
            "code": "BUTTERFLY",
            "name_en": "Butterfly",
            "name_ml": "ബട്ടർഫ്ലൈ",
            "default_yield_pct": 10,
        },
    )
    assert code(bad) == "VALIDATION_FAILED"

    response = admin.request(
        "PATCH", f"{STYLES_ADMIN}/FRY_CUT", json={"default_yield_pct": "70.50"}
    )
    assert response.get_json()["style"]["default_yield_pct"] == "70.50"
    assert admin.post(f"{STYLES_ADMIN}/DESCALED/deactivate").status_code == 200
    assert "DESCALED" not in [s["code"] for s in anon.get(STYLES_PUBLIC).get_json()["styles"]]
    every = admin.get(f"{STYLES_ADMIN}?include_inactive=true").get_json()["styles"]
    assert "DESCALED" in [s["code"] for s in every]
    assert count(db_app, "audit_logs", "action LIKE 'catalog.preparation_style%'") >= 8

    # Stall owners can't change the master list.
    stall_with_products(api, db_app, admin)
    assert api.post(STYLES_ADMIN, {"code": "X1", "name_en": "Xx", "name_ml": "x"}).status_code in (
        401,
        403,
    )


# ---------------------------------------------------------------- cleaning options


def test_owner_configures_cleaning_options_and_charges(owner, products, db_app):
    mathi = products["mathi"]
    response = put_options(
        owner,
        mathi,
        [
            option("WHOLE", True),
            option("CURRY_CUT", charge_type="PER_KG_GROSS", amount="30.00"),
            option("FRY_CUT", charge_type="PER_KG_GROSS", amount="35", expected_yield_pct="60"),
            option("CLEANED", charge_type="FLAT_PER_LINE", amount="20", available_online=False),
            option("HEAD_REMOVED"),
            option("DESCALED", charge_type="FLAT_PER_LINE", amount="10"),
        ],
    )
    assert response.status_code == 200, response.get_json()
    opts = {o["style"]["code"]: o for o in response.get_json()["options"]}
    assert response.get_json()["options"][0]["style"]["code"] == "WHOLE"  # default first
    assert opts["WHOLE"]["expected_yield_pct"] == "100.00"
    assert opts["CURRY_CUT"]["expected_yield_pct"] == "65.00"  # the style's default
    assert opts["FRY_CUT"]["expected_yield_pct"] == "60.00"  # the stall's own figure
    assert opts["CLEANED"]["available_online"] is False

    # Change the default and drop two options: they are switched off, never deleted.
    response = put_options(
        owner,
        mathi,
        [
            option("WHOLE"),
            option("CURRY_CUT", True, charge_type="PER_KG_GROSS", amount="32.00"),
            option("FRY_CUT", charge_type="PER_KG_GROSS", amount="35"),
            option("CLEANED", charge_type="FLAT_PER_LINE", amount="20"),
        ],
    )
    assert response.status_code == 200, response.get_json()
    listed = owner.get(f"{PRODUCTS}/{mathi}/preparations").get_json()["options"]
    assert listed[0]["style"]["code"] == "CURRY_CUT"
    assert len(listed) == 4
    assert count(db_app, "product_preparations") == 6
    assert count(db_app, "product_preparations", "is_active = 0") == 2
    assert count(db_app, "product_preparations", "default_key IS NOT NULL") == 1
    assert count(db_app, "audit_logs", "action = 'product.preparations_updated'") == 2

    # Charge-only edit.
    response = owner.request(
        "PATCH",
        f"{PRODUCTS}/{mathi}/preparations/CURRY_CUT",
        json={"charge_type": "PER_KG_GROSS", "charge_amount": "28.50"},
    )
    assert response.get_json()["option"]["charge_amount"] == "28.50"
    assert count(db_app, "audit_logs", "action = 'product.preparation_charge_changed'") == 1


@pytest.mark.parametrize(
    ("key", "options"),
    [
        ("njandu", [option("WHOLE", True, charge_type="PER_KG_GROSS", amount="10")]),
        ("mathi", [option("CLEANED", True, charge_type="PER_PIECE", amount="5")]),
        ("mathi", [option("WHOLE", True, expected_yield_pct="90")]),
        ("mathi", [option("BUTTERFLY", True)]),
    ],
)
def test_option_rules(owner, products, db_app, key, options):
    response = put_options(owner, products[key], options)
    assert code(response) == "PREPARATION_INVALID", response.get_json()
    assert count(db_app, "product_preparations") == 0


def test_options_validation_and_inactive_styles(owner, products, admin, db_app):
    mathi = products["mathi"]
    two_defaults = put_options(owner, mathi, [option("WHOLE", True), option("CLEANED", True)])
    assert code(two_defaults) == "VALIDATION_FAILED"
    assert put_options(owner, mathi, [option("WHOLE", True), option("CLEANED")]).status_code == 200
    admin.post(f"{STYLES_ADMIN}/CLEANED/deactivate")
    admin.post(f"{STYLES_ADMIN}/FRY_CUT/deactivate")
    # An option already in use survives its style being retired; a new one can't use it.
    assert put_options(owner, mathi, [option("WHOLE", True), option("CLEANED")]).status_code == 200
    retired = put_options(owner, mathi, [option("WHOLE", True), option("FRY_CUT")])
    assert code(retired) == "PREPARATION_INVALID"
    # The stall's per-piece crab: per piece and per line charges fit.
    response = put_options(
        owner,
        products["njandu"],
        [option("WHOLE", True), option("HEAD_REMOVED", charge_type="PER_PIECE", amount="15")],
    )
    assert response.status_code == 200, response.get_json()


def test_net_billing_needs_an_option_that_removes_weight(owner, products):
    mathi = products["mathi"]
    patch = owner.request("PATCH", f"{PRODUCTS}/{mathi}", json={"billing_basis": "NET"})
    assert code(patch) == "NET_REQUIRES_PREPARATION"
    assert put_options(owner, mathi, [option("WHOLE", True)]).status_code == 200
    patch = owner.request("PATCH", f"{PRODUCTS}/{mathi}", json={"billing_basis": "NET"})
    assert code(patch) == "NET_REQUIRES_PREPARATION"  # whole fish removes nothing
    assert put_options(owner, mathi, [option("CLEANED", True)]).status_code == 200
    patch = owner.request("PATCH", f"{PRODUCTS}/{mathi}", json={"billing_basis": "NET"})
    assert patch.status_code == 200, patch.get_json()
    assert patch.get_json()["product"]["billing_basis"] == "NET"
    # ...and the last such option can't be taken away while the product is NET.
    assert code(put_options(owner, mathi, [option("WHOLE", True)])) == "PREPARATION_INVALID"
    assert code(put_options(owner, mathi, [])) == "PREPARATION_INVALID"


def test_permissions_for_options(owner, products, make_api):
    pricer, _ = employee_session(make_api, owner, ["prices.update"])
    mathi = products["mathi"]
    assert put_options(owner, mathi, [option("WHOLE", True), option("CLEANED")]).status_code == 200
    assert pricer.get(f"{PRODUCTS}/{mathi}/preparations").status_code == 200
    # The charge alone is a pricing matter (SRS M10); the option list is catalogue work.
    charge = pricer.request(
        "PATCH",
        f"{PRODUCTS}/{mathi}/preparations/CLEANED",
        json={"charge_type": "FLAT_PER_LINE", "charge_amount": "15"},
    )
    assert charge.status_code == 200, charge.get_json()
    denied = put_options(pricer, mathi, [option("WHOLE", True)])
    assert denied.status_code == 403
    assert denied.get_json()["error"]["details"]["required_permissions"] == ["catalog.manage"]
    missing = pricer.request(
        "PATCH",
        f"{PRODUCTS}/{mathi}/preparations/CURRY_CUT",
        json={"charge_type": "NONE", "charge_amount": "0"},
    )
    assert code(missing) == "PREPARATION_UNAVAILABLE"


# ---------------------------------------------------------------- prices


def test_set_publish_and_history(owner, products, db_app):
    mathi, ayala = products["mathi"], products["ayala"]
    response = set_prices(owner, [(mathi, "240.00"), (ayala, 300)])
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["changed"] == 2
    row = board_row(owner, mathi)
    assert row["current_price"] == "240.00" and row["status"] == "PUBLISHED"
    assert row["price_unit"] == "PER_KG" and row["price_set_by"]["name"]

    response = set_prices(owner, [(mathi, "250.00", {"reason": "Low catch at the harbour"})])
    assert response.get_json()["changed"] == 1
    # The same price again adds no history.
    assert set_prices(owner, [(mathi, "250")]).get_json()["changed"] == 0
    history = owner.get(f"{PRICES}/history?product={mathi}").get_json()["history"]
    assert [(h["unit_price"], h["previous_price"], h["is_current"]) for h in history] == [
        ("250.00", "240.00", True),
        ("240.00", None, False),
    ]
    assert history[0]["change_pct"] == "4.17"
    assert history[0]["reason"] == "Low catch at the harbour"
    assert count(db_app, "product_prices") == 3
    assert count(db_app, "audit_logs", "action = 'price.changed'") == 3
    board = owner.get(PRICES).get_json()
    assert board["counts"]["PUBLISHED"] == 2 and board["counts"]["NO_PRICE"] == 1


def test_unpublish_and_publish(owner, products, db_app):
    mathi, ayala, njandu = products["mathi"], products["ayala"], products["njandu"]
    assert set_prices(owner, [(mathi, "240"), (ayala, "300")], publish=False).status_code == 200
    assert board_row(owner, mathi)["status"] == "UNPUBLISHED"

    response = owner.post(f"{PRICES}/publish", {"products": [mathi]})
    assert response.get_json()["published"] == [mathi]
    assert board_row(owner, mathi)["status"] == "PUBLISHED"

    response = owner.post(f"{PRICES}/unpublish", {"products": [mathi]})
    assert response.get_json()["unpublished"] == [mathi]
    assert board_row(owner, mathi)["status"] == "UNPUBLISHED"
    assert count(db_app, "daily_price_confirmations", "withdrawn_at IS NOT NULL") == 1

    # "Confirm all unchanged": everything priced and not yet published.
    response = owner.post(f"{PRICES}/publish", {"all_unchanged": True}).get_json()
    assert sorted(response["published"]) == sorted([mathi, ayala])
    assert {"product": njandu, "reason": "NO_PRICE"} in response["skipped"]
    again = owner.post(f"{PRICES}/publish", {"products": [mathi]}).get_json()
    assert again["skipped"] == [{"product": mathi, "reason": "ALREADY_PUBLISHED"}]

    # Changing a price without publishing takes the product off line until confirmed.
    assert set_prices(owner, [(mathi, "260")], publish=False).status_code == 200
    assert board_row(owner, mathi)["status"] == "UNPUBLISHED"
    assert count(db_app, "audit_logs", "action = 'price.unpublished'") == 1


@pytest.mark.parametrize(
    ("price", "error"),
    [
        ("0", "PRICE_INVALID"),
        ("0.00", "PRICE_INVALID"),
        ("10000.01", "PRICE_INVALID"),
        ("-1", "VALIDATION_FAILED"),
        ("240.005", "VALIDATION_FAILED"),
        ("abc", "VALIDATION_FAILED"),
    ],
)
def test_invalid_prices_are_refused_and_nothing_is_saved(owner, products, db_app, price, error):
    response = set_prices(owner, [(products["mathi"], "240"), (products["ayala"], price)])
    assert code(response) == error, response.get_json()
    assert count(db_app, "product_prices") == 0
    assert board_row(owner, products["mathi"])["status"] == "NO_PRICE"


def test_price_cap_comes_from_configuration(owner, products, db_app):
    db_app.config["PRICE_MAX"] = 500
    response = set_prices(owner, [(products["mathi"], "500.01")])
    assert code(response) == "PRICE_INVALID"
    assert response.get_json()["error"]["details"]["maximum"] == "500.00"
    assert set_prices(owner, [(products["mathi"], "500")]).status_code == 200


def test_large_change_needs_confirmation_and_reason(owner, products, db_app):
    mathi = products["mathi"]
    assert set_prices(owner, [(mathi, "240")]).status_code == 200
    response = set_prices(owner, [(mathi, "400")])  # +66.67%
    assert response.status_code == 409 and code(response) == "PRICE_CHANGE_CONFIRM_REQUIRED"
    change = response.get_json()["error"]["details"]["changes"][0]
    assert change == {
        "product": mathi,
        "previous_price": "240.00",
        "new_price": "400.00",
        "change_pct": "66.67",
    }
    no_reason = set_prices(owner, [(mathi, "400", {"confirm_large_change": True})])
    assert code(no_reason) == "VALIDATION_FAILED"
    ok = set_prices(
        owner, [(mathi, "400", {"confirm_large_change": True, "reason": "Festival demand"})]
    )
    assert ok.status_code == 200
    # Falls count too; 50% exactly does not need confirmation.
    assert code(set_prices(owner, [(mathi, "100")])) == "PRICE_CHANGE_CONFIRM_REQUIRED"
    assert set_prices(owner, [(mathi, "200")]).status_code == 200
    assert count(db_app, "product_prices") == 3


def test_each_grade_has_its_own_price(owner, products):
    catalog = products["_catalog"]
    large = create_product(owner, catalog["ayala"], size_grade="LARGE")["id"]
    medium = products["ayala"]
    assert set_prices(owner, [(medium, "280"), (large, "360")]).status_code == 200
    rows = {r["product"]["id"]: r for r in owner.get(PRICES).get_json()["products"]}
    assert rows[medium]["current_price"] == "280.00"
    assert rows[large]["current_price"] == "360.00"
    assert rows[medium]["product"]["grade_label"] != rows[large]["product"]["grade_label"]


def test_price_history_rows_cannot_be_changed(owner, products, db_app):
    assert set_prices(owner, [(products["mathi"], "240")]).status_code == 200
    with db_app.app_context():
        for statement in (
            "UPDATE product_prices SET unit_price = 1",
            "DELETE FROM product_prices",
        ):
            with pytest.raises(sa.exc.DBAPIError) as info:
                db.session.execute(sa.text(statement))
            assert "immutable" in str(info.value)
            db.session.rollback()
    assert count(db_app, "product_prices", "unit_price = 240") == 1


def test_price_permissions(owner, products, make_api):
    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    denied = set_prices(seller, [(products["mathi"], "240")])
    assert denied.status_code == 403
    assert denied.get_json()["error"]["details"]["required_permissions"] == ["prices.update"]
    assert seller.post(f"{PRICES}/publish", {"all_unchanged": True}).status_code == 403
    assert seller.get(PRICES).status_code == 403


def test_tenant_isolation(api, owner, products, db_app, admin, make_api):
    assert set_prices(owner, [(products["mathi"], "240")]).status_code == 200
    other = make_api()
    theirs = stall_with_products(other, db_app, admin, n=2, catalog=products["_catalog"])
    response = set_prices(other, [(products["mathi"], "1")])
    assert code(response) == "PRODUCT_NOT_FOUND"
    assert code(other.post(f"{PRICES}/unpublish", {"products": [products["mathi"]]})) == (
        "PRODUCT_NOT_FOUND"
    )
    assert other.get(f"{PRODUCTS}/{products['mathi']}/preparations").status_code == 404
    assert code(put_options(other, products["mathi"], [option("WHOLE", True)])) == (
        "PRODUCT_NOT_FOUND"
    )
    assert other.get(f"{PRICES}/history?product={products['mathi']}").status_code == 404
    assert other.get(f"{PRICES}/history").get_json()["history"] == []
    assert {r["product"]["id"] for r in other.get(PRICES).get_json()["products"]} == {
        theirs["mathi"],
        theirs["ayala"],
        theirs["njandu"],
    }
    assert board_row(owner, products["mathi"])["current_price"] == "240.00"


# ---------------------------------------------------------------- public prices and estimates


def test_customers_see_only_published_prices(public, owner, products, db_app, admin, make_api):
    anon, base = public
    assert set_prices(owner, [(products["ayala"], "300")], publish=False).status_code == 200
    listed = anon.get(f"{base}/prices").get_json()
    assert [p["id"] for p in listed["products"]] == [products["mathi"]]  # AC-M09-1
    mathi = listed["products"][0]
    assert mathi["unit_price"] == "240.00" and mathi["price_unit"] == "PER_KG"
    # Counter-only cleaning isn't offered online.
    assert [p["code"] for p in mathi["preparations"]] == ["WHOLE", "CURRY_CUT"]
    assert mathi["preparations"][1]["charge_amount"] == "30.00"
    owner.post(f"{PRICES}/unpublish", {"products": [products["mathi"]]})
    assert anon.get(f"{base}/prices").get_json()["products"] == []
    # Stalls that aren't live are not found.
    other = make_api()
    stall_with_products(other, db_app, admin, n=2, catalog=products["_catalog"])
    slug = other.get("/api/v1/stall/profile").get_json()["stall"]["slug"]
    assert anon.get(f"/api/v1/stalls/{slug}/prices").status_code == 404


def test_online_estimate_example1(public, products, db_app):
    """₹240/kg, curry cut ₹30/kg on gross, 65% yield, 1 kg."""
    anon, base = public
    body = {
        "lines": [
            {
                "product": products["mathi"],
                "quantity": 1000,
                "preparation": "CURRY_CUT",
                "note": "Medium pieces, keep the head",
            }
        ]
    }
    response = anon.post(f"{base}/estimate", body)
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    line = data["lines"][0]
    assert line["item_amount"] == "240.00" and line["preparation_amount"] == "30.00"
    assert line["line_amount"] == "270.00" and line["is_estimate"] is True
    assert line["estimated_gross_kg"] == "1.000" and line["you_receive_kg"] == "0.650"
    assert line["reserve_qty"] == 1000 and line["billed_qty"] == 1000
    assert line["note"] == "Medium pieces, keep the head"  # never changes the price
    assert line["snapshot"]["unit_price"] == "240.00"
    assert line["snapshot"]["charge_type"] == "PER_KG_GROSS"
    assert line["snapshot"]["expected_yield_pct"] == "65.00"
    assert data["total_estimate"] == "270" and data["approved_max"] == "297"
    assert data["tolerance_pct"] == "10" and data["delivery_fee"] is None
    assert line["enough_stock"] is False  # nothing received yet

    # Without a choice the default (whole fish, no charge) applies.
    plain = anon.post(
        f"{base}/estimate", {"lines": [{"product": products["mathi"], "quantity": 1000}]}
    ).get_json()
    assert plain["lines"][0]["preparation"]["code"] == "WHOLE"
    assert plain["lines"][0]["line_amount"] == "240.00"

    # The tolerance is capped at 15% whatever the configuration says.
    db_app.config["BILL_TOLERANCE_PCT"] = 20
    capped = anon.post(f"{base}/estimate", body).get_json()
    assert capped["tolerance_pct"] == "15" and capped["approved_max"] == "311"


def test_net_estimate_reserves_more_gross(owner, products, db_app, make_api):
    """AC-M10-2: 0.5 kg cleaned at 55% yield reserves 0.909 kg of whole fish."""
    mathi = products["mathi"]
    put_options(owner, mathi, [option("CLEANED", True, expected_yield_pct="55")])
    owner.request("PATCH", f"{PRODUCTS}/{mathi}", json={"billing_basis": "NET"})
    assert set_prices(owner, [(mathi, "620")]).status_code == 200
    slug = make_visible(db_app, owner)
    line = (
        make_api()
        .post(f"/api/v1/stalls/{slug}/estimate", {"lines": [{"product": mathi, "quantity": 500}]})
        .get_json()["lines"][0]
    )
    assert line["price_unit"] == "PER_KG_NET" and line["billing_basis"] == "NET"
    assert line["billed_qty"] == 500 and line["you_receive_kg"] == "0.500"
    assert line["reserve_qty"] == 909 and line["estimated_gross_kg"] == "0.909"
    assert line["line_amount"] == "310.00"


def test_price_change_during_checkout_must_be_acknowledged(public, owner, products):
    """AC-M09-4: no silent increase."""
    anon, base = public
    line = {
        "product": products["mathi"],
        "quantity": 1000,
        "preparation": "CURRY_CUT",
        "seen_unit_price": "240.00",
        "seen_charge_amount": "30.00",
    }
    assert anon.post(f"{base}/estimate", {"lines": [line]}).status_code == 200
    set_prices(owner, [(products["mathi"], "250")])
    owner.request(
        "PATCH",
        f"{PRODUCTS}/{products['mathi']}/preparations/CURRY_CUT",
        json={"charge_type": "PER_KG_GROSS", "charge_amount": "35"},
    )
    response = anon.post(f"{base}/estimate", {"lines": [line]})
    assert response.status_code == 409 and code(response) == "PRICE_CHANGED_DURING_CHECKOUT"
    changes = response.get_json()["error"]["details"]["changes"]
    assert [(c["field"], c["old"], c["new"]) for c in changes] == [
        ("unit_price", "240.00", "250.00"),
        ("charge_amount", "30.00", "35.00"),
    ]
    ok = anon.post(f"{base}/estimate", {"lines": [line], "acknowledge_price_change": True})
    assert ok.status_code == 200
    assert ok.get_json()["lines"][0]["line_amount"] == "285.00"
    assert len(ok.get_json()["price_changes"]) == 2


def test_snapshot_price_is_kept_after_a_change(public, owner, products, db_app):
    """AC-M09-2: the price row an order line refers to never changes."""
    anon, base = public
    body = {"lines": [{"product": products["mathi"], "quantity": 1000}]}
    first = anon.post(f"{base}/estimate", body).get_json()["lines"][0]["snapshot"]["price_id"]
    set_prices(owner, [(products["mathi"], "260")])
    second = anon.post(f"{base}/estimate", body).get_json()["lines"][0]["snapshot"]["price_id"]
    assert first != second
    with db_app.app_context():
        old = db.session.execute(
            sa.select(ProductPrice).where(ProductPrice.public_id == first)
        ).scalar_one()
        assert old.unit_price == Decimal("240.00")
        assert price_service.price_at(old.product_id, old.effective_from).public_id == first


def test_online_estimate_refusals(public, owner, products):
    anon, base = public
    mathi = products["mathi"]

    def post(**line):
        return anon.post(
            f"{base}/estimate", {"lines": [{"product": mathi, "quantity": 1000, **line}]}
        )

    assert code(post(preparation="CLEANED")) == "PREPARATION_UNAVAILABLE"  # counter only
    assert code(post(preparation="FRY_CUT")) == "PREPARATION_UNAVAILABLE"  # not offered
    assert code(post(quantity=1)) == "QUANTITY_INVALID"
    assert code(post(quantity=1001)) == "QUANTITY_INVALID"
    assert code(post(note="x" * 201)) == "VALIDATION_FAILED"
    assert code(post(product=products["ayala"])) == "PRODUCT_NOT_AVAILABLE"  # no price
    owner.post(f"{PRICES}/unpublish", {"products": [mathi]})
    assert code(post()) == "PRODUCT_NOT_AVAILABLE"


def test_counter_estimate_uses_unconfirmed_price_with_warning(owner, products, make_api):
    mathi = products["mathi"]
    put_options(
        owner,
        mathi,
        [
            option("WHOLE", True),
            option("CLEANED", charge_type="FLAT_PER_LINE", amount="20", available_online=False),
        ],
    )
    assert set_prices(owner, [(mathi, "240")], publish=False).status_code == 200
    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    response = seller.post(
        f"{PRICES}/estimate",
        {"lines": [{"product": mathi, "quantity": 1130, "preparation": "CLEANED"}]},
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert data["channel"] == "WALKIN"
    assert data["warnings"] == [{"line": 0, "code": "PRICE_NOT_CONFIRMED_TODAY"}]
    assert data["lines"][0]["line_amount"] == "291.20"  # 1.130 kg x 240 + 20
    assert (
        code(
            seller.post(
                f"{PRICES}/estimate", {"lines": [{"product": products["ayala"], "quantity": 1000}]}
            )
        )
        == "NO_PRICE"
    )
