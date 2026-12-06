# backend/health.py

"""
Health check endpoints for uptime monitoring and load balancers.

- /health/live/  — liveness: process is up. No dependency checks.
- /health/ready/ — readiness: process can serve requests (DB reachable).

Both return minimal JSON — no internals, credentials, or stack traces.
"""

import logging

from django.db import connection
from django.http import JsonResponse

logger = logging.getLogger(__name__)


def liveness(request):
    return JsonResponse({"status": "ok"})


def readiness(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception as exc:
        logger.error("Readiness check failed: %s", exc)
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})
