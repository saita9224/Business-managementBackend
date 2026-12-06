# backend/extensions.py

"""
GraphQL query depth limiting.

Rejects operations whose selection nesting exceeds GRAPHQL_MAX_DEPTH
(default 12). Prevents abusive deeply-nested queries that amplify
DB load through dataloaders/joins.
"""

import logging
import time

from asgiref.sync import sync_to_async
from django.conf import settings
from graphql import GraphQLError, OperationDefinitionNode
from strawberry.extensions import SchemaExtension

from backend.logging_context import reset_log_context, set_log_context

logger = logging.getLogger(__name__)

MAX_DEPTH = getattr(settings, "GRAPHQL_MAX_DEPTH", 12)


def _selection_depth(selection_set, level: int) -> int:
    """Return the deepest field level reachable from a selection set."""
    deepest = level
    for selection in selection_set.selections:
        if getattr(selection, "selection_set", None):
            deepest = max(
                deepest,
                _selection_depth(selection.selection_set, level + 1),
            )
        else:
            deepest = max(deepest, level + 1)
    return deepest


class DepthLimitExtension(SchemaExtension):
    """Schema extension that rejects operations deeper than MAX_DEPTH."""

    async def on_validate(self):
        # on_operation runs before parsing, so graphql_document is
        # still None there. on_validate runs after the document is
        # parsed and before validation/execution.
        document = self.execution_context.graphql_document
        operation_name = self.execution_context.operation_name

        for definition in document.definitions:
            if not isinstance(definition, OperationDefinitionNode):
                continue
            if operation_name is not None:
                op_name = definition.name.value if definition.name else None
                if op_name != operation_name:
                    continue

            depth = _selection_depth(definition.selection_set, 0)
            if depth > MAX_DEPTH:
                logger.warning(
                    "Rejected GraphQL operation exceeding depth %s (got %s)",
                    MAX_DEPTH,
                    depth,
                )
                raise GraphQLError(
                    f"Query is too deeply nested (max depth {MAX_DEPTH})."
                )

        yield


def _get_current_schema_name() -> str | None:
    from django.db import connection as conn
    return getattr(conn, "schema_name", None)


def _get_context_user(context):
    if context is None:
        return None
    if isinstance(context, dict):
        return context.get("user")
    return getattr(context, "user", None)


def _capture_to_sentry(exc: BaseException, op_name: str, op_type: str) -> None:
    """Report unexpected GraphQL errors to Sentry if configured."""
    try:
        import sentry_sdk
    except ImportError:
        return
    try:
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("graphql_operation", op_name)
            scope.set_tag("graphql_type", op_type)
            sentry_sdk.capture_exception(exc)
    except Exception:
        pass


def _get_operation_type(execution_context) -> str:
    document = getattr(execution_context, "graphql_document", None)
    if not document:
        return "unknown"
    op_name = getattr(execution_context, "operation_name", None)
    for definition in document.definitions:
        if not isinstance(definition, OperationDefinitionNode):
            continue
        if op_name is not None:
            def_name = definition.name.value if definition.name else None
            if def_name != op_name:
                continue
        return definition.operation.value
    return "unknown"


class GraphQLLoggingExtension(SchemaExtension):
    """
    Logs GraphQL operation name, type, duration, and errors without
    exposing request variables (passwords, PINs, tokens).

    Place after JWTMiddleware in schema extensions so user and
    tenant schema are already resolved before resolvers execute.
    """

    async def on_operation(self):
        user = _get_context_user(self.execution_context.context)
        schema_name = await sync_to_async(_get_current_schema_name)()
        tokens = set_log_context(
            tenant_schema=schema_name or "public",
            user_id=getattr(user, "id", None) if user else None,
        )

        start = time.perf_counter()
        try:
            yield
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            op_name = self.execution_context.operation_name or "<anonymous>"
            op_type = _get_operation_type(self.execution_context)
            result = getattr(self.execution_context, "result", None)
            errors = getattr(result, "errors", None) or []

            extra = {
                "graphql_operation": op_name,
                "graphql_type": op_type,
                "duration_ms": duration_ms,
                "error_count": len(errors),
            }

            if errors:
                unexpected = [
                    err for err in errors
                    if getattr(err, "original_error", None) is not None
                    and not isinstance(err.original_error, GraphQLError)
                ]
                error_messages = [str(err.message) for err in errors]
                extra["errors"] = error_messages
                extra["error_types"] = [
                    type(err.original_error).__name__
                    if getattr(err, "original_error", None) is not None
                    else "GraphQLError"
                    for err in errors
                ]

                if unexpected:
                    # Unexpected exception — operation failed
                    extra["outcome"] = "failed"
                    extra["graphql_success"] = False
                    _capture_to_sentry(unexpected[0].original_error, op_name, op_type)
                    logger.error(
                        "GraphQL %s %s failed in %.2fms (%d error(s)): %s",
                        op_type,
                        op_name,
                        duration_ms,
                        len(errors),
                        "; ".join(error_messages),
                        exc_info=unexpected[0].original_error,
                        extra=extra,
                    )
                else:
                    # Expected GraphQLError — business-level rejection
                    # (validation, insufficient stock, auth, etc.)
                    extra["outcome"] = "rejected"
                    extra["graphql_success"] = False
                    logger.warning(
                        "GraphQL %s %s rejected in %.2fms: %s",
                        op_type,
                        op_name,
                        duration_ms,
                        "; ".join(error_messages),
                        extra=extra,
                    )
            else:
                extra["outcome"] = "success"
                extra["graphql_success"] = True
                logger.info(
                    "GraphQL %s %s completed in %.2fms",
                    op_type,
                    op_name,
                    duration_ms,
                    extra=extra,
                )

            reset_log_context(tokens)
