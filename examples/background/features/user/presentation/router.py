from uuid import UUID

from pydantic import BaseModel

from examples.background.features.user.application.register import RegisterUser
from fastapi_canon import Inject, Router

router = Router()


class Registration(BaseModel):
    email: str


@router.post("/users", status_code=201, operation_id="register_user")
async def register(body: Registration, create: Inject[RegisterUser]) -> UUID:
    return await create(body.email)
