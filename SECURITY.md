# Security policy

This library schedules appointments. A clinic running it holds patients' names, phone
numbers and visit times, so a bug here can expose real people. Reports are treated as
urgent.

## Reporting a vulnerability

**Do not open a public issue.**

Use GitHub's private vulnerability reporting on this repository: **Security → Report a
vulnerability**. It creates a private thread visible only to the maintainers.

<!-- TODO before this repository goes public: add a monitored email address as a second
     route, for people who will not use GitHub. Do not use a personal address. -->

Please include what you can:

- what an attacker can do, in one sentence
- the affected version or commit
- steps to reproduce, or a failing test
- whether you have told anyone else

## What to expect

| | |
| --- | --- |
| First reply | within 3 working days |
| Assessment and a plan | within 10 working days |
| Fix for anything exploitable against real data | as fast as we can, ahead of other work |

We will tell you what we found, what we are doing, and when it is released. If we disagree
that it is a vulnerability we will say so and explain why, rather than letting the thread
go quiet.

Please give us 90 days before disclosing publicly, or less if a fix is already out. If you
tell us a date, we will work to it.

## Scope

In scope: anything in this repository — the command bus, slot search, the booking
commands, the database schema and its constraints.

Particularly interesting, because they are the guarantees the rest relies on:

- **Double-booking.** Two bookings for one doctor at overlapping times, buffer included,
  should be impossible. It is enforced by a Postgres exclusion constraint, not by
  application code. A way around it is a serious bug.
- **Tenant isolation.** Every tenant table carries `org_id` and row-level security. One
  clinic reading or writing another clinic's rows is a serious bug.
- **Permissions.** Every write goes through a named command with an actor check. A caller
  reaching a command it should not is a serious bug.
- **Logs.** Patient names, phone numbers and message text must never reach application
  logs. Finding one there is a bug worth reporting.

Out of scope: anything you deploy around the library — your own database configuration,
hosting, reverse proxy or secrets handling.

## Supported versions

While this is pre-1.0, only the latest release gets fixes.

## Credit

We will credit you in the advisory unless you would rather we did not. Tell us which.
