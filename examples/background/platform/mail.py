from email.message import EmailMessage
from uuid import UUID


class LocalMailbox:
    def __init__(self) -> None:
        self.messages: dict[UUID, EmailMessage] = {}

    async def send(self, recipient: str, body: str, *, key: UUID) -> None:
        message = EmailMessage()
        message["To"] = recipient
        message["Subject"] = "Welcome"
        message.set_content(body)
        self.messages.setdefault(key, message)
