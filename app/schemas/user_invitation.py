"""Schemas for user invitation functionality."""

from pydantic import ConfigDict, EmailStr, Field

from app.schemas.base import APIModel


class UserInvitationCreate(APIModel):
    """
    Schema for inviting a user to the platform.

    Invitation is sent via email only - no database persistence.
    """

    email: EmailStr

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "email": "m.dupont@fnccr.asso.fr",
                }
            ]
        }
    )


class UserInvitationBatchCreate(APIModel):
    """
    Schema for batch user invitations.

    Allows sending multiple invitations in a single request.
    Simple list of email addresses.
    """

    emails: list[EmailStr]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "emails": [
                        "user1@example.com",
                        "user2@example.com",
                    ]
                }
            ]
        }
    )


class UserInvitationResponse(APIModel):
    """
    Response schema for a single user invitation.

    A 202 carrying this body means the email is queued on the Procrastinate
    worker, NOT that Brevo sent or delivered it. A queue that accepted nothing
    is a 503, so no ``queued`` flag is needed here.
    """

    email: str

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "email": "user@example.com",
                },
            ]
        }
    )


class UserInvitationBatchResponse(APIModel):
    """
    Response schema for batch invitation results.

    The emails leave through the Procrastinate worker: ``queued`` counts the
    jobs accepted by the queue, NOT the emails sent or delivered by Brevo.
    ``queued < total`` means the worker connector refused some jobs (logged
    server-side); ``failed_emails`` lists those addresses so the caller can
    retry them alone.
    """

    total: int
    queued: int = Field(
        description="Emails mis en file pour le worker (pas un statut d'envoi)"
    )
    failed_emails: list[str] = Field(
        default_factory=list,
        description="Adresses dont la mise en file a échoué, à réessayer",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "total": 3,
                    "queued": 2,
                    "failed_emails": ["user3@example.com"],
                }
            ]
        }
    )
