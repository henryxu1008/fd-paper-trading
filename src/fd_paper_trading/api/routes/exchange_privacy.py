"""Trial self-service. Require a live session and step up before releasing or erasing data."""
from tempfile import SpooledTemporaryFile

from anyio import wrap_file
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field

from ...paper_exchange import access, authenticator, privacy_export, trial_privacy
from ..errors import APIError
from .exchange_security import DB, Owner, Verify, private
from .exchange_workspace import export_slot

router = APIRouter(prefix="/exchange/privacy", tags=["trial privacy"], dependencies=[Depends(private)])


class Confirm(Verify):
    factor: str | None = Field(None, max_length=64, repr=False)


class Close(Confirm):
    confirm_email: str = Field(min_length=1, max_length=320, repr=False)


@router.get("")
async def status(db: DB, user: Owner) -> dict:
    factor = await db.get(authenticator.Authenticator, user.id)
    return {"user_id": user.id, "retention_days": trial_privacy.RETENTION_DAYS,
            "factor_required": bool(factor and factor.enabled), "blockers": await trial_privacy.blockers(db, user)}


async def verify(db, request, user, data):
    await access.confirm(request, user, data.current_password)
    await authenticator.login(db, request, user, data.factor)


@router.post("/export", dependencies=[Depends(export_slot)])
async def export(db: DB, request: Request, user: Owner, data: Confirm):
    await verify(db, request, user, data)
    # Bound RAM without holding the account lock while a slow client downloads.
    file = SpooledTemporaryFile(max_size=1024 * 1024)
    try:
        stream = wrap_file(file)
        await privacy_export.write_export(db, user, stream)
        access.record(db, user, request, "privacy_export")
        await db.commit()
    except BaseException:
        file.close()
        raise

    async def chunks():
        try:
            while chunk := await stream.read(65536):
                yield chunk
        finally:
            file.close()

    return StreamingResponse(chunks(), media_type="application/json", headers={
        "Content-Disposition": 'attachment; filename="fd-paper-personal-data.json"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Export-Owner": str(user.id),
    })


@router.post("/close", status_code=204)
async def close(db: DB, request: Request, user: Owner, data: Close):
    await verify(db, request, user, data)
    if user.email != data.confirm_email.strip().lower():
        raise APIError("privacy_email_mismatch", "Confirm your current sign-in email", 409)
    await trial_privacy.retire(db, user)
    await db.commit()
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
