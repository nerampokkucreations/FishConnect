"""Catalog error codes (SRS M04/M05 error scenarios)."""

from __future__ import annotations

from app.core.errors import APIError, BusinessRuleViolation, Conflict, NotFound


class CategoryNotFound(NotFound):
    code = "CATEGORY_NOT_FOUND"
    message = "Category not found."


class CategoryExists(Conflict):
    code = "CATEGORY_EXISTS"
    message = "A category with this code already exists."


class CategoryInactive(BusinessRuleViolation):
    code = "CATEGORY_INACTIVE"
    message = "This category is deactivated."


class SpeciesNotFound(NotFound):
    code = "SPECIES_NOT_FOUND"
    message = "Species not found. Ask FishConnect to add it."


class SpeciesExists(Conflict):
    code = "SPECIES_EXISTS"
    message = "A species with this English name already exists."


class SpeciesInactive(BusinessRuleViolation):
    code = "SPECIES_INACTIVE"
    message = "This species is not available for new products."


class ProductNotFound(NotFound):
    code = "PRODUCT_NOT_FOUND"
    message = "Product not found."


class ProductDuplicate(Conflict):
    code = "PRODUCT_DUPLICATE"
    message = "Your stall already has a product with this species, grade and form."


class ProductLockedField(BusinessRuleViolation):
    code = "PRODUCT_LOCKED_FIELD"
    message = (
        "Sale unit and billing basis can't change once the product has been sold. "
        "Create a new product and deactivate this one."
    )


class NetRequiresPreparation(BusinessRuleViolation):
    code = "NET_REQUIRES_PREPARATION"
    message = "NET billing needs a preparation option with a cleaning yield below 100%."


class StepMismatch(APIError):
    status_code = 400
    code = "STEP_MISMATCH"
    message = "The minimum quantity must be a multiple of the quantity step."


class ProductPhotoLimitReached(BusinessRuleViolation):
    code = "PHOTO_LIMIT_REACHED"
    message = "This product already has the maximum number of photos. Remove one first."
