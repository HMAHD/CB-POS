ADMIN_ROLE_NAME = "Admin"


class Permissions:
    """Permission code constants, checked via `check_permission_with_override()`.

    Each value is a `"group.action"` string stored on `Role`/`User` permission
    grants. Grouped below by feature area; `get_groups()` mirrors this grouping
    for UI display (e.g. the Role Manager dialog's permission checklist).
    """

    # Sales Group
    SALES_VIEW = "sales.view"
    SALES_ADD_ITEM = "sales.add_item"
    SALES_VOID = "sales.void_item"
    SALES_DISCOUNT = "sales.discount"
    SALES_CHANGE_PRICE = "sales.change_price"
    SALES_REFUND = "sales.refund"
    SALES_REFUND_OVERRIDE_TENDER = "sales.refund_override_tender"
    SALES_REPRINT = "sales.reprint"
    SALES_TAX_INVOICE = "sales.tax_invoice"
    SALES_OVERRIDE_EXPIRED_BATCH = "sales.override_expired_batch"

    # Inventory Group
    INVENTORY_VIEW = "inventory.view"
    INVENTORY_EDIT = "inventory.edit"
    INVENTORY_STOCK_ADJUST = "inventory.stock_adjust"
    INVENTORY_SET_COST = "inventory.set_cost"
    PRICING_MANAGE = "pricing.manage"
    PROMOTIONS_MANAGE = "promotions.manage"

    # Reports
    REPORTS_VIEW_SALES = "reports.view_sales"
    REPORTS_VIEW_PROFIT = "reports.view_profit"
    REPORTS_EXPORT = "reports.export"

    # Documents
    DOCUMENTS_VIEW = "documents.view"
    DOCUMENTS_CREATE_PROFORMA = "documents.create_proforma"
    DOCUMENTS_CONVERT_PROFORMA = "documents.convert_proforma"
    DOCUMENTS_VOID = "documents.void"
    DOCUMENTS_TRANSFER = "documents.transfer"

    # Credit
    CREDIT_RECEIVE_PAYMENT = "credit.receive_payment"
    CREDIT_ADJUST_BALANCE = "credit.adjust_balance"

    # Data Safety
    DATA_SAFETY_BACKUP = "data_safety.backup"
    DATA_SAFETY_RESTORE = "data_safety.restore"
    DATA_SAFETY_MAINTENANCE = "data_safety.maintenance"

    # Purchase
    PURCHASE_VIEW = "purchase.view"
    PURCHASE_CREATE_PO = "purchase.create_po"
    PURCHASE_CREATE_GRN = "purchase.create_grn"
    PURCHASE_MAKE_PAYMENT = "purchase.make_payment"
    PURCHASE_ADJUST_PAYABLE = "purchase.adjust_payable"
    SUPPLIERS_MANAGE = "suppliers.manage"

    # Stock Take
    STOCK_TAKE_VIEW = "stock_take.view"
    STOCK_TAKE_CREATE = "stock_take.create"
    STOCK_TAKE_APPROVE = "stock_take.approve"

    # Cash
    CASH_OPEN_DRAWER = "cash.open_drawer"

    # Shift
    SHIFT_FORCE_CLOSE = "shift.force_close"

    # Loyalty
    LOYALTY_ADJUST_POINTS = "loyalty.adjust_points"

    # Screens: who sees Management / Settings in the side menu (#549)
    MANAGEMENT_VIEW = "management.view"
    SETTINGS_VIEW = "settings.view"

    # Warranty Group (#821, #820, #826)
    WARRANTY_VIEW = "warranty.view"
    WARRANTY_EDIT = "warranty.edit"
    WARRANTY_MANAGE_POLICIES = "warranty.manage_policies"
    WARRANTY_CLAIM_CREATE = "warranty.claim_create"
    WARRANTY_CLAIM_RESOLVE = "warranty.claim_resolve"

    # Admin
    ADMIN_MANAGE_USERS = "admin.manage_users"
    ADMIN_MANAGE_ROLES = "admin.manage_roles"
    ADMIN_SETTINGS = "admin.settings"
    ADMIN_TOOLS = "admin.tools"
    SETTINGS_FEATURES = "settings.features"

    @classmethod
    def get_all(cls):
        """Return every permission code as a flat list (for "grant all" / validation)."""
        return [value for name, value in vars(cls).items() if name.isupper()]

    @classmethod
    def get_groups(cls):
        """Return permission codes grouped by feature area, keyed by display label."""
        return {
            "Sales": [
                cls.SALES_VIEW,
                cls.SALES_ADD_ITEM,
                cls.SALES_VOID,
                cls.SALES_DISCOUNT,
                cls.SALES_CHANGE_PRICE,
                cls.SALES_REFUND,
                cls.SALES_REFUND_OVERRIDE_TENDER,
                cls.SALES_REPRINT,
                cls.SALES_TAX_INVOICE,
                cls.SALES_OVERRIDE_EXPIRED_BATCH,
            ],
            "Inventory": [
                cls.INVENTORY_VIEW,
                cls.INVENTORY_EDIT,
                cls.INVENTORY_STOCK_ADJUST,
                cls.INVENTORY_SET_COST,
                cls.PRICING_MANAGE,
                cls.PROMOTIONS_MANAGE,
            ],
            "Reports": [cls.REPORTS_VIEW_SALES, cls.REPORTS_VIEW_PROFIT, cls.REPORTS_EXPORT],
            "Documents": [
                cls.DOCUMENTS_VIEW,
                cls.DOCUMENTS_CREATE_PROFORMA,
                cls.DOCUMENTS_CONVERT_PROFORMA,
                cls.DOCUMENTS_VOID,
                cls.DOCUMENTS_TRANSFER,
            ],
            "Credit": [
                cls.CREDIT_RECEIVE_PAYMENT,
                cls.CREDIT_ADJUST_BALANCE,
            ],
            "Data Safety": [
                cls.DATA_SAFETY_BACKUP,
                cls.DATA_SAFETY_RESTORE,
                cls.DATA_SAFETY_MAINTENANCE,
            ],
            "Purchase": [
                cls.PURCHASE_VIEW,
                cls.PURCHASE_CREATE_PO,
                cls.PURCHASE_CREATE_GRN,
                cls.PURCHASE_MAKE_PAYMENT,
                cls.PURCHASE_ADJUST_PAYABLE,
                cls.SUPPLIERS_MANAGE,
            ],
            "Stock Take": [
                cls.STOCK_TAKE_VIEW,
                cls.STOCK_TAKE_CREATE,
                cls.STOCK_TAKE_APPROVE,
            ],
            "Cash": [
                cls.CASH_OPEN_DRAWER,
                cls.SHIFT_FORCE_CLOSE,
            ],
            "Loyalty": [
                cls.LOYALTY_ADJUST_POINTS,
            ],
            "Screens": [
                cls.MANAGEMENT_VIEW,
                cls.SETTINGS_VIEW,
            ],
            "Warranty": [
                cls.WARRANTY_VIEW,
                cls.WARRANTY_EDIT,
                cls.WARRANTY_MANAGE_POLICIES,
                cls.WARRANTY_CLAIM_CREATE,
                cls.WARRANTY_CLAIM_RESOLVE,
            ],
            "Admin": [
                cls.ADMIN_MANAGE_USERS,
                cls.ADMIN_MANAGE_ROLES,
                cls.ADMIN_SETTINGS,
                cls.ADMIN_TOOLS,
                cls.SETTINGS_FEATURES,
            ],
        }


# Which permissions show each sidebar tab of Management and Settings -- the one definition of
# screen access (#728). A user sees a tab if they hold any of its permissions, and the side menu
# offers a screen exactly when the user would see at least one of its tabs, so the menu can never
# open a screen with nothing usable inside (#549 opened Management for admin.manage_roles while
# Users was gated on admin.manage_users only).
#
# General tabs are open to everyone the screen lets in: its own "open" permission, or an admin
# permission that is used inside it.
_EVERYONE_IN_MANAGEMENT = (
    Permissions.MANAGEMENT_VIEW,
    Permissions.ADMIN_MANAGE_USERS,
    Permissions.ADMIN_MANAGE_ROLES,
)
STOCK_CONTROL_TAB_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "reorder": _EVERYONE_IN_MANAGEMENT,
    "stock_count": (Permissions.STOCK_TAKE_VIEW,),
    "adjustments": (
        Permissions.INVENTORY_STOCK_ADJUST,
        Permissions.INVENTORY_VIEW,
        Permissions.INVENTORY_EDIT,
    ),
}
MANAGEMENT_TAB_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "dashboard": _EVERYONE_IN_MANAGEMENT,
    "inventory": (Permissions.INVENTORY_VIEW, Permissions.INVENTORY_EDIT),
    "purchasing": (
        Permissions.PURCHASE_VIEW,
        Permissions.PURCHASE_CREATE_PO,
        Permissions.PURCHASE_CREATE_GRN,
        Permissions.SUPPLIERS_MANAGE,
    ),
    "credit_book": _EVERYONE_IN_MANAGEMENT,
    "reports": _EVERYONE_IN_MANAGEMENT,
    "documents": _EVERYONE_IN_MANAGEMENT,
    "users": (Permissions.ADMIN_MANAGE_USERS, Permissions.ADMIN_MANAGE_ROLES),
    "pricelists": (Permissions.PRICING_MANAGE,),
    "promotions": (Permissions.PROMOTIONS_MANAGE,),
    "stock_control": (
        *_EVERYONE_IN_MANAGEMENT,
        Permissions.STOCK_TAKE_VIEW,
        Permissions.INVENTORY_STOCK_ADJUST,
    ),
    "warranty": (
        Permissions.WARRANTY_VIEW,
        Permissions.WARRANTY_EDIT,
        Permissions.WARRANTY_MANAGE_POLICIES,
    ),
}

_EVERYONE_IN_SETTINGS = (Permissions.SETTINGS_VIEW, Permissions.ADMIN_SETTINGS)
SETTINGS_PAGE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "shop_info": _EVERYONE_IN_SETTINGS,
    "sales_tax": _EVERYONE_IN_SETTINGS,
    "documents": _EVERYONE_IN_SETTINGS,
    "hardware": _EVERYONE_IN_SETTINGS,
    "receipt": _EVERYONE_IN_SETTINGS,
    "system": _EVERYONE_IN_SETTINGS,
    "network": _EVERYONE_IN_SETTINGS,
    "payment_methods": _EVERYONE_IN_SETTINGS,
    "features": (Permissions.SETTINGS_FEATURES, Permissions.ADMIN_SETTINGS),
    "data_safety": (Permissions.ADMIN_SETTINGS,),
    "admin_tools": (Permissions.ADMIN_SETTINGS, Permissions.ADMIN_TOOLS),
}

# Never revocable from the Admin role -- PermissionService re-adds them on save (lockout guard).
CRITICAL_ADMIN_PERMISSIONS = [Permissions.ADMIN_MANAGE_USERS, Permissions.ADMIN_MANAGE_ROLES]
