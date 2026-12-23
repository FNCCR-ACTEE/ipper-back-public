"""Load users from YAML configuration with roles assignment.

This module handles user initialization and updates from the users.yaml fixture
file, followed by the untracked users.local.yaml when a developer created one.
Supports two modes:
- init: Clear existing users and roles, then create from scratch
- update: Upsert users and roles (preserve existing data)
"""

import asyncio
import os
from pathlib import Path
import sys

from sqlalchemy import delete, select
import yaml

from app.db.database import close_postgres_connection, connect_to_postgres, db
from app.enums.role import RoleEnum
from app.models.user import User
from app.models.user_role import UserRole
from app.services.organisme_public import get_op_by_name


USERS_YAML_PATH = Path(__file__).parent / "data" / "users.yaml"
# Untracked (.gitignore): each developer's real accounts, loaded after the
# fictitious ones of users.yaml so nobody has to commit a personal address.
USERS_LOCAL_YAML_PATH = Path(__file__).parent / "data" / "users.local.yaml"


def read_users(path: Path) -> list[dict]:
    """Return the ``users`` list of a users YAML file (empty when absent)."""
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("users") or []


def collect_users(
    users_path: Path = USERS_YAML_PATH, local_path: Path = USERS_LOCAL_YAML_PATH
) -> list[dict]:
    """Return the users of users.yaml followed by those of users.local.yaml.

    The local file is optional; its entries come last so that, an e-mail being
    upserted in order, a developer's local definition wins over a tracked one.
    """
    users = read_users(users_path)
    if local_path.exists():
        local_users = read_users(local_path)
        print(f"[INFO] {len(local_users)} user(s) from {local_path.name}")
        users += local_users
    return users


async def clear_users_data(session) -> None:
    """Effacer tous les utilisateurs et les rôles (mode init uniquement).

    Args:
        session: Session de base de données
    """
    print("[INFO] Clearing existing users and roles...")

    # Delete roles first (foreign key constraint)
    await session.execute(delete(UserRole))
    # Then delete users
    await session.execute(delete(User))

    await session.commit()
    print("[INFO] Users and roles cleared successfully")


async def process_user(session, user_data: dict, mode: str) -> bool:
    """Traiter un utilisateur à partir de la configuration YAML.

    Args:
        session: Session de base de données
        user_data: Données de l'utilisateur à partir du fichier YAML
        mode: 'init' ou 'update'

    Returns:
        True si le traitement est réussi, False sinon
    """
    email = user_data["email"]
    personal_info = user_data.get("personal_info", {})
    permissions = user_data.get("permissions", {})
    roles_data = user_data.get("roles", [])

    print(f"[INFO] Processing user: {email}")

    # Check if user already exists
    stmt = select(User).where(User.email == email)
    result = await session.execute(stmt)
    existing_user = result.scalar_one_or_none()

    # Prepare user data
    user_values = {
        "email": email,
        "prenom": personal_info.get("prenom", ""),
        "nom": personal_info.get("nom", ""),
        "proconnect_siret": personal_info.get("siret", ""),
        "is_active": permissions.get("is_active", True),
        "is_pending": permissions.get("is_pending", False),
    }

    if existing_user:
        # Update existing user
        for key, value in user_values.items():
            setattr(existing_user, key, value)
        user = existing_user
    else:
        # Create new user
        user = User(**user_values)
        session.add(user)

    # Flush to get user.id for roles
    await session.flush()

    # Process roles
    success_count = 0
    skipped_count = 0

    for role_data in roles_data:
        op_name = role_data.get("op_name")
        role_name = role_data["role"]

        try:
            role_enum = RoleEnum[role_name]
        except KeyError:
            print(f"[ERROR] Invalid role '{role_name}' for {email}")
            skipped_count += 1
            continue

        # Global role (no OP)
        if op_name is None:
            stmt = select(UserRole).where(
                UserRole.user_id == user.id,
                UserRole.op_id.is_(None),
                UserRole.role == role_enum,
            )
            result = await session.execute(stmt)
            existing_role = result.scalar_one_or_none()

            if not existing_role:
                user_role = UserRole(user_id=user.id, op_id=None, role=role_enum)
                session.add(user_role)
                print(f"[INFO] Assigned global role '{role_name}' to {email}")
            else:
                print(f"[INFO] Global role '{role_name}' already exists for {email}")

            success_count += 1
            continue

        # OP-scoped role
        op = await get_op_by_name(session, op_name)
        if not op:
            print(
                f"[WARNING] Organisme '{op_name}' not found, role skipped for {email}"
            )
            skipped_count += 1
            continue

        stmt = select(UserRole).where(
            UserRole.user_id == user.id, UserRole.op_id == op.id
        )
        result = await session.execute(stmt)
        existing_role = result.scalar_one_or_none()

        if existing_role:
            existing_role.role = role_enum
            print(f"[INFO] Updated role '{role_name}' for '{op_name}' for {email}")
        else:
            user_role = UserRole(user_id=user.id, op_id=op.id, role=role_enum)
            session.add(user_role)
            print(f"[INFO] Assigned role '{role_name}' for '{op_name}' to {email}")

        success_count += 1

    # Summary
    if skipped_count > 0:
        print(f"[WARNING] {skipped_count} role(s) skipped for {email}")

    return True


async def load_users(mode: str = "init") -> None:
    """Charger les utilisateurs à partir de la configuration YAML.

    Args:
        mode: 'init' (effacer et recharger) ou 'update' (mettre à jour)
    """
    if mode not in ["init", "update"]:
        print(f"[ERROR] Invalid mode: {mode}. Use 'init' or 'update'")
        sys.exit(1)

    print(f"[INFO] Starting user import (mode: {mode})")

    if not USERS_YAML_PATH.exists():
        print(f"[ERROR] Users YAML file not found: {USERS_YAML_PATH}")
        sys.exit(1)

    users = collect_users()
    if not users:
        print("[WARNING] No users found in YAML file")
        return

    # Connect to database
    await connect_to_postgres()
    session = db.session_factory()

    try:
        # Clear data in init mode
        if mode == "init":
            await clear_users_data(session)

        # Process each user
        success_count = 0
        for user_data in users:
            try:
                if await process_user(session, user_data, mode):
                    success_count += 1
            except Exception as e:
                print(f"[ERROR] Failed to process user {user_data.get('email')}: {e}")
                await session.rollback()
                continue

        # Commit all changes
        await session.commit()
        print(f"[SUCCESS] Processed {success_count}/{len(users)} users successfully")

    except Exception as e:
        print(f"[ERROR] Fatal error during user import: {e}")
        await session.rollback()
        sys.exit(1)
    finally:
        await session.close()
        await close_postgres_connection()


if __name__ == "__main__":
    # Get mode from command line arguments or environment
    mode = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MODE", "init")

    asyncio.run(load_users(mode))
