# employees/types.py

import typing
import strawberry
from strawberry.types import Info


@strawberry.type
class PermissionType:
    id:          strawberry.ID
    code:        str
    name:        str
    description: typing.Optional[str]


@strawberry.type
class RoleType:
    id:          strawberry.ID
    name:        str
    description: typing.Optional[str]

    @strawberry.field
    async def permissions(self, info: Info) -> typing.List[PermissionType]:
        perms = await info.context.permissions_by_role_loader.load(
            int(self.id)
        )
        return [
            PermissionType(id=p.id, code=p.code, name=p.name, description=p.description)
            for p in perms
        ]


@strawberry.type
class EmployeeType:
    id:                strawberry.ID
    name:              str
    email:             str
    phone:             typing.Optional[str]
    is_active:         bool
    is_email_verified: bool
    created_at:        typing.Optional[str] = None

    @strawberry.field(name="roles")
    async def resolve_roles(self, info: Info) -> typing.List[RoleType]:
        roles = await info.context.roles_by_employee_loader.load(
            int(self.id)
        )
        return [
            RoleType(id=r.id, name=r.name, description=r.description)
            for r in roles
        ]


@strawberry.type
class RolePermissionType:
    id:         strawberry.ID
    role:       RoleType
    permission: PermissionType


# ======================================================
# INPUT TYPES
# ======================================================

@strawberry.input
class EmployeeInput:
    name:       str
    email:      str
    phone:      typing.Optional[str] = None
    password:   str
    role_names: typing.List[str]
    client_id:  typing.Optional[str] = None