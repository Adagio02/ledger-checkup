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
    if len(password) < auth.MIN_PASSWORD:
        sys.exit(f"Use at least {auth.MIN_PASSWORD} characters.")
    store.init()
    auth.init()
    with store._conn() as c:
        row = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if not row:
            sys.exit(f"No account for {email}")
        c.execute("UPDATE users SET password = ? WHERE id = ?", (auth.hash_password(password), row["id"]))
        c.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
    print(f"Password reset for {email}. They can log in with the new password now.")


if __name__ == "__main__":
    main()
