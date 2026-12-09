# authentication/mutations.py

import strawberry
import typing

from graphql import GraphQLError
from asgiref.sync import sync_to_async
from strawberry.types import Info

from .services import (
    find_employee_by_email,
    find_all_employees_by_email,
    find_employee_by_email_in_schema,
    build_auth_payload,
    create_pending_registration,
    verify_pending_registration,
    complete_pending_registration,
    create_password_reset_request,
    complete_password_reset,
    rotate_refresh_token,
    revoke_refresh_token,
    revoke_all_refresh_tokens,
)

from .email_service import (
    send_registration_pin,
    send_password_reset_pin,
)

from backend.throttling import (
    rate_limit_ip,
    rate_limit_login,
    rate_limit_auth_flow,
    rate_limit_registration,
)


# ======================================================
# PAYLOAD TYPES
# ======================================================

@strawberry.type
class LoginPayload:
    token:             str
    refresh_token:     str
    user_id:           int
    name:              str
    email:             str
    roles:             list[str]
    permissions:       list[str]
    schema_name:       str
    is_email_verified: bool


@strawberry.type
class BusinessChoice:
    schema_name:   str
    business_name: str


@strawberry.type
class LoginChoicePayload:
    """
    Returned instead of LoginPayload when the email + password pair
    is valid in more than one business. The client must call
    loginWithBusiness with the chosen schemaName to complete login.
    """
    message: str
    choices: list[BusinessChoice]


# GraphQL union: login() can return either a completed session or a
# list of businesses to choose from.
LoginResult = strawberry.union("LoginResult", (LoginPayload, LoginChoicePayload))


@strawberry.type
class RequestRegistrationPayload:
    message: str
    email:   str


@strawberry.type
class VerifyRegistrationPayload:
    token:         str
    refresh_token: str
    user_id:       int
    name:          str
    email:         str
    roles:         list[str]
    permissions:   list[str]
    schema_name:   str
    is_new_user:   bool


@strawberry.type
class RequestPasswordResetPayload:
    message: str
    email:   str


@strawberry.type
class ResetPasswordPayload:
    token:         str
    refresh_token: str
    user_id:       int
    name:          str
    email:         str
    roles:         list[str]
    permissions:   list[str]
    schema_name:   str


@strawberry.type
class PasswordResetChoicePayload:
    """
    Returned instead of ResetPasswordPayload when the email exists in
    more than one business and no schemaName was supplied. The client
    must re-submit resetPassword with the chosen schemaName.
    """
    message: str
    choices: list[BusinessChoice]


ResetPasswordResult = strawberry.union(
    "ResetPasswordResult",
    (ResetPasswordPayload, PasswordResetChoicePayload),
)


@strawberry.type
class RefreshTokenPayload:
    token:         str
    refresh_token: str


@strawberry.type
class LogoutPayload:
    message: str


# ======================================================
# MUTATIONS
# ======================================================

@strawberry.type
class AuthMutation:

    @strawberry.mutation
    async def login(
        self,
        info: Info,
        email: str,
        password: str,
    ) -> LoginResult:
        """
        Checks the password-email pair against every business where
        this email exists. If it's valid in exactly one, logs in
        directly (unchanged behaviour for the common case). If it's
        valid in more than one, returns a LoginChoicePayload instead
        of issuing a token — the client must then call
        loginWithBusiness with the chosen schemaName.

        On success returns both a short-lived access token (1 h) and a
        long-lived refresh token (30 d) that can be exchanged for a
        new access token without re-entering credentials.
        """
        rate_limit_login(info, email)
        email_clean = email.strip().lower()

        matches = await sync_to_async(find_all_employees_by_email)(email_clean)

        if not matches:
            raise GraphQLError("Invalid email or password")

        valid_matches = [
            m for m in matches
            if m["employee"].check_password(password)
        ]

        if not valid_matches:
            raise GraphQLError("Invalid email or password")

        if len(valid_matches) == 1:
            match = valid_matches[0]
            data = await sync_to_async(build_auth_payload)(
                match["employee"], match["schema_name"]
            )
            return LoginPayload(
                token=             data["token"],
                refresh_token=     data["refresh_token"],
                user_id=           data["user_id"],
                name=              data["name"],
                email=             data["email"],
                roles=             data["roles"],
                permissions=       data["permissions"],
                schema_name=       data["schema_name"],
                is_email_verified= match["employee"].is_email_verified,
            )

        # Same email + same password valid in 2+ businesses — ask the
        # user to choose. No token is issued until they pick.
        return LoginChoicePayload(
            message="This email is used in more than one business. Please choose which one to log in to.",
            choices=[
                BusinessChoice(
                    schema_name=m["schema_name"],
                    business_name=m["business_name"],
                )
                for m in valid_matches
            ],
        )

    @strawberry.mutation
    async def login_with_business(
        self,
        info:         Info,
        email:        str,
        password:    str,
        schema_name: str,
    ) -> LoginPayload:
        """
        Second step of the disambiguation flow: the client already
        knows (from a prior LoginChoicePayload) that this email +
        password is valid in this specific schema. Re-validates and
        issues both tokens scoped to that business.
        """
        rate_limit_login(info, email)
        employee = await sync_to_async(find_employee_by_email_in_schema)(
            email.strip().lower(), schema_name.strip()
        )

        if not employee:
            raise GraphQLError("Invalid email or password")

        if not employee.check_password(password):
            raise GraphQLError("Invalid email or password")

        data = await sync_to_async(build_auth_payload)(
            employee, schema_name.strip()
        )

        return LoginPayload(
            token=             data["token"],
            refresh_token=     data["refresh_token"],
            user_id=           data["user_id"],
            name=              data["name"],
            email=             data["email"],
            roles=             data["roles"],
            permissions=       data["permissions"],
            schema_name=       data["schema_name"],
            is_email_verified= employee.is_email_verified,
        )

    @strawberry.mutation
    async def refresh_token(
        self,
        info:          Info,
        refresh_token: str,
    ) -> RefreshTokenPayload:
        """
        Exchange a valid refresh token for a new access token and a
        new refresh token (rotation). The old refresh token is
        immediately invalidated.

        If a revoked refresh token is replayed the entire token family
        is revoked (compromise detection) and an error is returned.
        """
        rate_limit_ip(info, "refreshtoken", limit=30, window_seconds=300)
        try:
            _employee, _schema, new_access, new_refresh = await sync_to_async(
                rotate_refresh_token
            )(refresh_token)
        except ValueError as exc:
            raise GraphQLError(str(exc))

        return RefreshTokenPayload(
            token=         new_access,
            refresh_token= new_refresh,
        )

    @strawberry.mutation
    async def logout(
        self,
        info:          Info,
        refresh_token: str,
    ) -> LogoutPayload:
        """
        Revoke the given refresh token. The access token (which is
        stateless) will continue to work until it expires naturally
        (max 1 h), but no new access tokens can be obtained from this
        refresh token.

        For immediate full logout from all devices use logoutAll.
        """
        await sync_to_async(revoke_refresh_token)(refresh_token)
        return LogoutPayload(message="Logged out successfully.")

    @strawberry.mutation
    async def logout_all(
        self,
        info: Info,
    ) -> LogoutPayload:
        """
        Revoke ALL refresh tokens for the currently authenticated
        employee (log out from every device at once).
        Requires a valid access token (Bearer header).
        """
        user = getattr(info.context, "user", None) or (
            info.context.get("user") if isinstance(info.context, dict) else None
        )
        if not user:
            raise GraphQLError("Authentication required.")

        schema_name = getattr(user, "_jwt_schema_name", None)
        if not schema_name:
            raise GraphQLError("Cannot determine tenant schema.")

        count = await sync_to_async(revoke_all_refresh_tokens)(user, schema_name)
        return LogoutPayload(
            message=f"Logged out from {count} device(s)."
        )

    @strawberry.mutation
    async def request_registration(
        self,
        info: Info,
        email: str,
        business_name: str,
    ) -> RequestRegistrationPayload:

        rate_limit_registration(info, email)

        pin = await sync_to_async(
            create_pending_registration
        )(
            email.strip().lower(),
            business_name.strip(),
        )

        await sync_to_async(send_registration_pin)(
            email=email,
            business_name=business_name,
            pin=pin,
        )

        return RequestRegistrationPayload(
            message="Verification PIN sent. Check your email.",
            email=email,
        )

    @strawberry.mutation
    async def verify_registration(
        self,
        info: Info,
        email: str,
        pin: str,
        name: str,
        password: str,
    ) -> VerifyRegistrationPayload:

        rate_limit_auth_flow(info, "verifyreg", email)
        try:
            pending = await sync_to_async(
                verify_pending_registration
            )(
                email.strip().lower(),
                pin.strip(),
            )

        except ValueError as exc:
            raise GraphQLError(str(exc))

        employee, schema_name = await sync_to_async(
            complete_pending_registration
        )(
            pending,
            name.strip(),
            password,
        )

        data = await sync_to_async(build_auth_payload)(
            employee,
            schema_name,
            is_new_user=True,
        )

        return VerifyRegistrationPayload(
            token=         data["token"],
            refresh_token= data["refresh_token"],
            user_id=       data["user_id"],
            name=          data["name"],
            email=         data["email"],
            roles=         data["roles"],
            permissions=   data["permissions"],
            schema_name=   data["schema_name"],
            is_new_user=   True,
        )

    @strawberry.mutation
    async def request_password_reset(
        self,
        info: Info,
        email: str,
        schema_name: typing.Optional[str] = None,
    ) -> RequestPasswordResetPayload:
        rate_limit_auth_flow(info, "pwresetreq", email)
        email_clean = email.strip().lower()
        try:
            employee, _schema, business_name, pin = await sync_to_async(
                create_password_reset_request
            )(email_clean, schema_name)

            await sync_to_async(send_password_reset_pin)(
                email=email_clean,
                name=employee.name,
                pin=pin,
                business_name=business_name,
            )

        except ValueError:
            pass

        return RequestPasswordResetPayload(
            message="If an account exists for this email, a reset PIN has been sent.",
            email=email_clean,
        )

    @strawberry.mutation
    async def reset_password(
        self,
        info: Info,
        email:        str,
        pin:          str,
        new_password: str,
        schema_name:  typing.Optional[str] = None,
    ) -> ResetPasswordResult:

        rate_limit_auth_flow(info, "pwreset", email)
        try:
            result = await sync_to_async(
                complete_password_reset
            )(
                email.strip().lower(),
                pin.strip(),
                new_password,
                schema_name,
            )
        except ValueError as exc:
            raise GraphQLError(str(exc))

        if "choices" in result:
            return PasswordResetChoicePayload(
                message="This email is used in more than one business. Please choose which one to reset.",
                choices=[
                    BusinessChoice(
                        schema_name=c["schema_name"],
                        business_name=c["business_name"],
                    )
                    for c in result["choices"]
                ],
            )

        data = await sync_to_async(build_auth_payload)(
            result["employee"], result["schema_name"]
        )

        return ResetPasswordPayload(
            token=         data["token"],
            refresh_token= data["refresh_token"],
            user_id=       data["user_id"],
            name=          data["name"],
            email=         data["email"],
            roles=         data["roles"],
            permissions=   data["permissions"],
            schema_name=   data["schema_name"],
        )
