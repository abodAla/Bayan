"""Interactive, local-only owner provisioning for compose.institution-test.yml."""
import os
from getpass import getpass

from app.services.auth.bootstrap_owner import provision_first_owner
from app.services.auth.passwords import hash_password, validate_password_policy
from app.services.auth.repository import PostgresAuthRepository


def main():
    dsn = "postgresql://bayan@/bayan_ui_test?host=/var/run/postgresql"
    if os.environ.get("DATABASE_URL") != dsn:
        raise SystemExit("Use the isolated institution-test Compose project.")
    repo = PostgresAuthRepository(database_url=dsn)
    email = "owner@bayan.test"
    tenant = "university-demo"
    account = repo.find_user_by_email(email)
    if account and account["tenant_id"] == tenant and account["roles"] == ["owner"]:
        print("The local test owner already exists. Sign in with the password you chose.")
        return
    if account:
        raise SystemExit("Existing account requires manual review.")
    password = getpass("Choose a test password (8+ characters, a letter and a digit): ")
    validate_password_policy(password)
    account = repo.create_user(email=email, display_name="مالك مؤسسة التجربة", tenant_id=tenant,
                               password_hash=hash_password(password))
    provision_first_owner(repo, tenant_id=tenant, user_id=account["user_id"])
    print("Test owner ready:", email)


if __name__ == "__main__":
    main()
