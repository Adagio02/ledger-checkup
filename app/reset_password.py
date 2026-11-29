"""Set a new password for a business account (for when someone forgets theirs).

On the server:
    sudo docker compose -f /opt/ledger-checkup/docker-compose.yml exec app \
        python -m app.reset_password person@example.com 'their new password'
"""
import sys

from . import auth, store


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    email, password = sys.argv[1].strip().lower(), sys.argv[2]
    store.init()
    auth.init()
    with store._conn() as c:
        row = c.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not row:
        sys.exit(f"No account for {email}")
    user = auth._user(row)
    rules = auth.PasswordRules.for_role(user.role)
    try:
        rules.check(password, email)
    except auth.HTTPException as e:
        sys.exit(f"{e.detail} Rules for this account: {rules.summary()}")
    auth.set_password(user, password)
    print(f"Password reset for {email}. They can log in with the new password now.")


if __name__ == "__main__":
    main()
