# backend/schema.py

import strawberry

from authentication.schema import AuthQuery, AuthMutation
from employees.schema      import EmployeeQuery, EmployeeMutation
from expenses.schema       import ExpenseQuery, ExpenseMutation
from expenses.dataloaders  import create_expenses_dataloaders
from inventory.schema      import InventoryQuery, InventoryMutation
from inventory.dataloaders import create_inventory_dataloaders
from POS.schema            import POSQuery, POSMutation
from POS.dataloaders       import create_pos_dataloaders
from hr.schema             import HRQuery, HRMutation
from hr.dataloaders        import create_hr_dataloaders
from reports.schema        import ReportQuery
from sync.mutations        import SyncMutation
from sync.queries          import SyncQuery

from tenants.schema     import TenantQuery, TenantMutation
from .middleware import JWTMiddleware
from .extensions import DepthLimitExtension, GraphQLLoggingExtension


@strawberry.type
class Query(
    AuthQuery,
    EmployeeQuery,
    ExpenseQuery,
    InventoryQuery,
    POSQuery,
    HRQuery,
    ReportQuery,
    SyncQuery,
    TenantQuery,
):
    """Root GraphQL Query — composed from app-level mixins."""
    pass


@strawberry.type
class Mutation(
    AuthMutation,
    EmployeeMutation,
    ExpenseMutation,
    InventoryMutation,
    POSMutation,
    HRMutation,
    SyncMutation,
    TenantMutation,
):
    """Root GraphQL Mutation — composed from app-level mixins."""
    pass


schema = strawberry.Schema(
    query=Query,
    mutation=Mutation,
    extensions=[DepthLimitExtension, JWTMiddleware, GraphQLLoggingExtension],
)