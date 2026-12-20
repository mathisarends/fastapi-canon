# Send a welcome email after commit

Run `uv run --frozen python -m examples.background.app` from the repository
root. The example registers a user through HTTP and prints the message from
a local mailbox. It uses a temporary SQLite database and sends no external mail.

Follow the [user feature](features/user/feature.py) through one delivery.

1. [RegisterUser](features/user/application/register.py) saves the user
   and records [UserCreated](features/user/domain/events.py) in the same
   request transaction.
2. The [background handler](features/user/presentation/background.py) starts
   with FastAPI. It passes the committed event to
   [SendWelcomeEmail](features/user/application/send_welcome_email.py).
3. The [application outbox](features/user/infrastructure/outbox.py) removes
   the row after the handler's scope closes successfully.

This example has one reader. For multiple processes, implement atomic claims,
recovery and retry delays in your store. The [local mailbox](platform/mail.py)
deduplicates by user ID for this run. Use a durable idempotency key with a
real provider. See [running background handlers](../../docs/13-background.md)
for process configuration.
