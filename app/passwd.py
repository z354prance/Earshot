"""Reset the Earshot login from the Unraid terminal.

    docker exec -it -u 99:100 Earshot python -m app.passwd

Sets a new password and signs out every device.
"""
import getpass
import sys

from . import auth, db


def main() -> int:
    db.init()
    auth.init()
    u = auth.user()
    print(f"Resetting the password for: {u['username'] if u else 'admin (new login)'}")
    while True:
        pw = getpass.getpass("New password: ")
        problem = auth.password_problem(pw)
        if problem:
            print(problem)
            continue
        if getpass.getpass("Type it again: ") != pw:
            print("Those didn't match. Try again.")
            continue
        break
    auth.set_password(pw)
    auth.end_all_sessions()
    print("Done. Every device has been signed out; sign in with the new password.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
