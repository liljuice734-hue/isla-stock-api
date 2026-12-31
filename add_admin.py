"""Make the first admin, or give one a new password: python add_admin.py you@example.com

The password is asked for, or read from ADMIN_PASSWORD when there is nobody to ask.
"""

import getpass
import os
import sys

from sqlalchemy import delete, insert, select, update

from app.db import connect, people, sessions
from app.security import hash_password


def main() -> int:
    email = sys.argv[1].strip().lower() if len(sys.argv) == 2 else ""
    if "@" not in email:
        print(__doc__)
        return 2
    password = os.environ.get("ADMIN_PASSWORD") or getpass.getpass("Password, at least 10 characters: ")
    if not 10 <= len(password) <= 200:
        print("The password must be 10 to 200 characters.")
        return 1
    engine = connect(os.environ.get("DATABASE_URL", "sqlite:///stock.db"))
    with engine.begin() as c:
        person = c.execute(select(people.c.id).where(people.c.email == email)).scalar()
        values = {"password": hash_password(password), "role": "admin", "active": True}
        if person:
            c.execute(update(people).where(people.c.id == person).values(values))
            c.execute(delete(sessions).where(sessions.c.person_id == person))
        else:
            c.execute(insert(people).values(email=email, name=email.split("@")[0], **values))
    print(f"{email} is an admin.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
