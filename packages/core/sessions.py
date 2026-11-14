"""Sign-in codes and sessions (task J2): the parts that must not be guessable.

Reads and writes here, deliberately not through a command: a sign-in happens *before* anyone
is a known actor, so there is no org and no actor for the bus to carry. Every write is one
statement, and nothing here touches a domain table (rule 2 covers domain state).

The rules worth stating, because each one is a way in if it is missed:

- A code is six digits, so it is guessable. It expires in 10 minutes, works once, and allows
  five wrong guesses before it dies. `attempts` is counted in the database, so two requests
  racing cannot share a budget.
- A code is hashed together with its address, so a code stolen for one person is worthless
  for another.
- Asking for a code never says whether the address is known. A stranger learns nothing about
  who works at a clinic.
- A session token is 32 random bytes, stored only as a hash, in a row we can revoke. Signing
  out ends that one session; removing a person ends all of theirs.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Connection, func, insert, select, update

from packages.db.schema import auth_code, host, staff_session, user_account

CODE_VALID_FOR = timedelta(minutes=10)
SESSION_VALID_FOR = timedelta(days=14)
MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class SignedIn:
    org_id: uuid.UUID
    user_id: uuid.UUID
    role: str
    host_id: uuid.UUID | None


def new_code() -> str:
    """Six digits, uniformly drawn. 000000 is as likely as any other."""
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_code(email: str, code: str) -> str:
    """Bound to the address, so one person's code cannot be replayed on another's."""
    return hashlib.sha256(f"{email.strip().lower()}:{code}".encode()).hexdigest()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_code(conn: Connection, email: str, *, code: str | None = None) -> str:
    """Store a fresh code for this address and return it. Older codes stop working."""
    address, value = email.strip(), code or new_code()
    conn.execute(
        update(auth_code)
        .where(func.lower(auth_code.c.email) == address.lower(), auth_code.c.used_at.is_(None))
        .values(used_at=func.now())  # one live code per address
    )
    conn.execute(
        insert(auth_code).values(
            id=uuid.uuid4(),
            email=address,
            code_hash=hash_code(address, value),
            expires_at=func.now() + CODE_VALID_FOR,
            attempts=0,
            created_at=func.now(),
        )
    )
    return value


def spend_code(conn: Connection, email: str, code: str) -> bool:
    """True if this code is this address's live one. Either way the guess is counted."""
    address = email.strip()
    row = conn.execute(
        select(auth_code.c.id, auth_code.c.code_hash, auth_code.c.attempts, auth_code.c.expires_at)
        .where(
            func.lower(auth_code.c.email) == address.lower(),
            auth_code.c.used_at.is_(None),
            auth_code.c.expires_at > func.now(),
        )
        .order_by(auth_code.c.created_at.desc())
        .limit(1)
        .with_for_update()
    ).first()
    if row is None:
        return False
    if row.attempts >= MAX_ATTEMPTS:
        conn.execute(update(auth_code).where(auth_code.c.id == row.id).values(used_at=func.now()))
        return False
    if not secrets.compare_digest(row.code_hash, hash_code(address, code)):
        conn.execute(
            update(auth_code).where(auth_code.c.id == row.id).values(attempts=row.attempts + 1)
        )
        return False
    conn.execute(update(auth_code).where(auth_code.c.id == row.id).values(used_at=func.now()))
    return True


def person_for(conn: Connection, email: str) -> SignedIn | None:
    """The active person with this address, and their doctor row if they see patients.

    Reads across clinics, like `find_active_key`: an address is how a person is found before
    any clinic is known.

    **Known limit.** 0006 makes an address unique *per clinic*, so the same person may exist
    at two, and this returns the clinic they joined first. For the pilot there is one clinic,
    so nobody can hit it; before the second clinic has staff, signing in has to ask which
    clinic the code is for. The alternative — making an address unique everywhere — would
    stop a doctor working at two clinics, which is common and which we should not forbid by
    accident.
    """
    row = conn.execute(
        select(
            user_account.c.id,
            user_account.c.org_id,
            user_account.c.role,
            host.c.id.label("host_id"),
        )
        .select_from(user_account)
        .join(host, (host.c.user_id == user_account.c.id) & host.c.active, isouter=True)
        .where(func.lower(user_account.c.email) == email.strip().lower(), user_account.c.active)
        .order_by(user_account.c.created_at)
        .limit(1)
    ).first()
    if row is None:
        return None
    return SignedIn(org_id=row.org_id, user_id=row.id, role=row.role, host_id=row.host_id)


def start_session(conn: Connection, who: SignedIn) -> str:
    """A new session row; the returned token goes into the cookie and is never stored."""
    token = secrets.token_urlsafe(32)
    conn.execute(
        insert(staff_session).values(
            id=uuid.uuid4(),
            org_id=who.org_id,
            user_id=who.user_id,
            token_hash=hash_token(token),
            expires_at=func.now() + SESSION_VALID_FOR,
            created_at=func.now(),
        )
    )
    return token


def session_holder(conn: Connection, token: str) -> SignedIn | None:
    """Who this cookie belongs to, if it is live. Records that it was used."""
    row = conn.execute(
        select(
            staff_session.c.id,
            staff_session.c.org_id,
            staff_session.c.user_id,
            user_account.c.role,
            user_account.c.active,
            host.c.id.label("host_id"),
        )
        .select_from(staff_session)
        .join(user_account, user_account.c.id == staff_session.c.user_id)
        .join(host, (host.c.user_id == user_account.c.id) & host.c.active, isouter=True)
        .where(
            staff_session.c.token_hash == hash_token(token),
            staff_session.c.revoked_at.is_(None),
            staff_session.c.expires_at > func.now(),
        )
    ).first()
    if row is None or not row.active:
        return None
    conn.execute(
        update(staff_session).where(staff_session.c.id == row.id).values(last_seen_at=func.now())
    )
    return SignedIn(org_id=row.org_id, user_id=row.user_id, role=row.role, host_id=row.host_id)


def end_session(conn: Connection, token: str) -> None:
    conn.execute(
        update(staff_session)
        .where(
            staff_session.c.token_hash == hash_token(token), staff_session.c.revoked_at.is_(None)
        )
        .values(revoked_at=func.now())
    )


def expires_at(now: datetime) -> datetime:
    return now + SESSION_VALID_FOR
