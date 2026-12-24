# authentication/tasks.py

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def send_employee_verification_email_task(
    self,
    email: str,
    employee_name: str,
    business_name: str,
    pin: str,
    temporary_password: str | None = None,
) -> None:
    """
    Send the employee welcome/verification email in the background.

    Retries up to 3 times with 30s delay on failure.
    """
    from authentication.email_service import send_employee_verification_pin

    try:
        send_employee_verification_pin(
            email=email,
            employee_name=employee_name,
            business_name=business_name,
            pin=pin,
            temporary_password=temporary_password,
        )
    except Exception as exc:
        logger.error(
            "Celery task send_employee_verification_email_task failed "
            "for %s (attempt %s): %s",
            email, self.request.retries + 1, exc,
        )
        raise self.retry(exc=exc)
