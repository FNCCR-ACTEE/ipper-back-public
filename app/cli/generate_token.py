"""Generate token command for E2E test authentication.

This command generates JWT access and refresh tokens for a user,
outputting JSON to stdout for piping to frontend scripts.
"""

import asyncio
import concurrent.futures
import json
import os
import sys

import click

from app.core.settings import get_cryptography_settings
from app.db.database import close_postgres_connection, connect_to_postgres, db
from app.services.user import get_user_by_email
from app.utils.jwt import create_access_token, create_refresh_token


@click.command()
@click.option(
    "--email",
    required=True,
    help="Email de l'utilisateur",
)
@click.option(
    "--duration-hours",
    default=24,
    help="Durée de validité du token en heures",
)
def generate_token(email: str, duration_hours: int) -> None:
    """Generate tokens for a user (E2E tests). Outputs JSON to stdout.

    This command generates JWT access and refresh tokens for E2E testing.
    The output is JSON formatted and written to stdout for piping to
    frontend scripts.

    Security: This command only works in E2E environment (ENVIRONMENT=e2e).
    Tokens are never logged, only the user email is displayed.
    """
    # Security check: only allow in e2e environment
    environment = os.getenv("ENVIRONMENT", "")
    if environment != "e2e":
        click.echo(
            click.style(
                "ERROR: This command can only be run in E2E environment. "
                f"Current ENVIRONMENT={environment}. Set ENVIRONMENT=e2e before running.",
                fg="red",
            ),
            err=True,
        )
        sys.exit(1)

    coro = _run_generate_token(email=email, duration_hours=duration_hours)

    # Check if we're in a running event loop
    try:
        _ = asyncio.get_running_loop()
        # We're in an event loop - use ThreadPoolExecutor

        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(asyncio.run, coro)
            future.result()  # Wait for completion
    except RuntimeError:
        # No event loop running, use asyncio.run()
        asyncio.run(coro)


async def _run_generate_token(email: str, duration_hours: int) -> None:
    """Run the token generation operation asynchronously."""
    try:
        # Connect to database
        await connect_to_postgres()

        # Get async session
        if db.session_factory is None:
            click.echo(
                click.style(
                    "ERROR: Database session factory not initialized", fg="red"
                ),
                err=True,
            )
            sys.exit(1)

        async with db.session_factory() as session:
            # Get user by email using the service layer
            user = await get_user_by_email(email, session)
            if user is None:
                click.echo(
                    click.style(
                        f"ERROR: User with email '{email}' not found", fg="red"
                    ),
                    err=True,
                )
                sys.exit(1)

            # Get cryptography settings
            crypto_settings = get_cryptography_settings()

            # Override token duration if specified
            original_duration = crypto_settings.token_duration
            if duration_hours > 0:
                # Convert hours to minutes for the settings
                crypto_settings.token_duration = duration_hours * 60

            # Generate access token
            access_token = create_access_token(user, crypto_settings)

            # Generate refresh token
            refresh_token = create_refresh_token()

            # Restore original duration
            crypto_settings.token_duration = original_duration

            # Calculate expiration (in seconds)
            expires_in = (
                duration_hours * 3600
                if duration_hours > 0
                else crypto_settings.token_duration * 60
            )

            # Output JSON to stdout (no logging of tokens)
            output = {
                "accessToken": access_token,
                "refreshToken": refresh_token,
                "expiresIn": expires_in,
            }

            # Print JSON to stdout (for piping)
            print(json.dumps(output))

            # Log only the email (not the tokens)
            click.echo(
                click.style(f"✅ Token generated for user: {email}", fg="green"),
                err=True,  # Send to stderr so it doesn't pollute the JSON output
            )

    except Exception as e:
        click.echo(
            click.style(f"ERROR: Failed to generate token: {e}", fg="red"),
            err=True,
        )
        sys.exit(1)
    finally:
        await close_postgres_connection()


if __name__ == "__main__":
    generate_token()
