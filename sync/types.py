# sync/types.py

import enum
from typing import Optional, List
import strawberry
from strawberry.scalars import JSON


@strawberry.enum
class SyncMutationTypeEnum(enum.Enum):
    CREATE_RECEIPT      = "CREATE_RECEIPT"
    CREATE_ORDER        = "CREATE_ORDER"
    ADD_ORDER_ITEM      = "ADD_ORDER_ITEM"
    ADD_MENU_ORDER_ITEM = "ADD_MENU_ORDER_ITEM"
    SUBMIT_ORDER        = "SUBMIT_ORDER"
    SUBMIT_POS_ORDER    = "SUBMIT_POS_ORDER"
    ACCEPT_PAYMENT      = "ACCEPT_PAYMENT"
    CREATE_EXPENSE      = "CREATE_EXPENSE"
    PAY_BALANCE         = "PAY_BALANCE"
    ADD_STOCK          = "ADD_STOCK"
    REMOVE_STOCK       = "REMOVE_STOCK"
    CREATE_CATEGORY    = "CREATE_CATEGORY"
    CREATE_PRODUCT     = "CREATE_PRODUCT"
    CREATE_PRODUCT_WITH_STOCK = "CREATE_PRODUCT_WITH_STOCK"
    UPDATE_PRODUCT_COST = "UPDATE_PRODUCT_COST"
    ADD_STOCK_FROM_EXPENSE = "ADD_STOCK_FROM_EXPENSE"
    CREATE_MENU_ITEM = "CREATE_MENU_ITEM"
    UPDATE_MENU_ITEM = "UPDATE_MENU_ITEM"
    DELETE_MENU_ITEM = "DELETE_MENU_ITEM"
    SET_MENU_ITEM_INGREDIENTS = "SET_MENU_ITEM_INGREDIENTS"
    REFUND_RECEIPT = "REFUND_RECEIPT"
    SELF_CHECK_IN = "SELF_CHECK_IN"
    SELF_CHECK_OUT = "SELF_CHECK_OUT"
    REQUEST_LEAVE = "REQUEST_LEAVE"
    OPEN_POS_SESSION = "OPEN_POS_SESSION"
    CLOSE_POS_SESSION = "CLOSE_POS_SESSION"
    CREATE_CREDIT = "CREATE_CREDIT"
    SETTLE_CREDIT = "SETTLE_CREDIT"
    RECALL_ORDER = "RECALL_ORDER"
    RECORD_CASH_MOVEMENT = "RECORD_CASH_MOVEMENT"
    RECORD_SALARY_PAYMENT = "RECORD_SALARY_PAYMENT"
    SUBMIT_STOCK_COUNT = "SUBMIT_STOCK_COUNT"


@strawberry.enum
class SyncStatusEnum(enum.Enum):
    SUCCESS           = "SUCCESS"
    DUPLICATE_IGNORED = "DUPLICATE_IGNORED"
    VALIDATION_ERROR  = "VALIDATION_ERROR"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    CONFLICT          = "CONFLICT"
    INTERNAL_ERROR    = "INTERNAL_ERROR"


@strawberry.input
class SyncMutationInput:
    client_id: str
    mutation_type: SyncMutationTypeEnum
    payload: JSON


@strawberry.type
class SyncItemResult:
    client_id: str
    mutation_type: SyncMutationTypeEnum
    status: SyncStatusEnum
    error: Optional[str] = None
    payload_response: Optional[JSON] = None


@strawberry.type
class PushSyncPayload:
    results: List[SyncItemResult]


@strawberry.type
class PullSyncResponse:
    changes: JSON
    timestamp: float
