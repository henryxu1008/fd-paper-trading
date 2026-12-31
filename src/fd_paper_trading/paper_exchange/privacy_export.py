"""A portable, single-owner export. Every projection is an explicit allowlist."""
import json

from sqlalchemy import select

from . import privacy_support
from .access import AdminAudit, SecurityEvent
from .activity_models import Participation
from .community import Contestant
from .discipline import Discipline
from .journal import Journal
from .identity_review import IdentityReview
from .nile_funding import NileAddress, NileClaim, NileCredit
from .nile_withdrawals import Withdrawal
from .real_funding import Account as RealAccount, Entry as RealEntry, Proof as RealProof, Request as RealRequest
from .models import (
    Balance, CopyPlan, Entry, EquityPoint, FillChannel, Following, Holding, Message, MobileQuickPreference,
    NotificationPreference, PriceAlert, ResearchReport, Trade, Wallet,
)
from .social_models import Appeal, Bookmark, Item, Profile, Report


def projections(uid):
    def own(model, names):
        fields = [getattr(model, name) for name in names.split()]
        return select(*fields).where(model.user_id == uid).order_by(*model.__table__.primary_key)

    return {
        "wallet": own(Wallet, "available sequence funding net_flow reset_at"),
        "balances": own(Balance, "asset amount"),
        "holdings": own(Holding, "symbol quantity locked cost_basis avg_price realized_pnl"),
        "equity": own(EquityPoint, "hour at equity pnl"),
        "orders": own(Trade, "id symbol product side status quantity limit_price entry_price exit_price leverage "
                      "strike collateral fee realized_pnl created_at expires_at finished_at"),
        "ledger": own(Entry, "sequence trade_id kind amount balance fee occurred_at"),
        "fill_channels": own(FillChannel, "id product symbol started_at ended_at"),
        "plans": own(CopyPlan, "id leader symbol status budget fixed stop_pct take_pct cash quantity avg_price "
                     "cost_basis realized_pnl fees fills started_at reason").add_columns(
            CopyPlan.spec.op("-")("cursor").op("-")("skip_through").op("-")("links")
            .op("-")("source_size").label("spec")),
        "discipline": own(Discipline, "max_orders max_loss cooldown_until"),
        "journal": own(Journal, "order_id notes tags emotion rating updated_at"),
        "research": own(ResearchReport, "id created_at source settings result"),
        "following": own(Following, "leader"),
        "notifications": own(NotificationPreference, "categories quiet_start quiet_end"),
        "mobile": own(MobileQuickPreference, "symbols amounts"),
        "alerts": own(PriceAlert, "symbol direction target created_at"),
        "messages": own(Message, "kind category occurred_at read_at detail"),
        "profile": own(Profile, "alias"),
        "posts": own(Item, "id post_id text created_at withdrawn hidden"),
        "bookmarks": own(Bookmark, "item_id"),
        "reports": own(Report, "item_id reason created_at status"),
        "appeals": select(Appeal.item_id, Appeal.status, Appeal.reason, Appeal.appealed_at)
        .where(Appeal.item_id.in_(select(Item.id).where(Item.user_id == uid)), Appeal.reason.is_not(None)),
        "activities": own(Participation, "activity_id joined"),
        "contests": own(Contestant, "week nickname joined"),
        "security_events": own(SecurityEvent, "action device time"),
        "identity_review": select(IdentityReview.status, IdentityReview.submitted_at, AdminAudit.reason,
                                  AdminAudit.time.label("reviewed_at"))
        .outerjoin(AdminAudit, AdminAudit.id == IdentityReview.review_id).where(IdentityReview.user_id == uid),
        "nile_address": own(NileAddress, "address contract created_at"),
        "nile_claims": own(NileClaim, "tx_id state updated_at"),
        "nile_credits": own(NileCredit, "tx_id log_index amount_atomic block_number"),
        "nile_withdrawals": own(Withdrawal, "id destination amount_atomic state created_at reviewed_at reason tx_id paid_block"),
        "real_usdt_account": own(RealAccount, "available held"),
        "real_usdt_requests": own(RealRequest, "id kind state amount_atomic ticket_id deposit_address destination created_at reviewed_at reason"),
        "real_usdt_entries": select(RealEntry.request_id, RealEntry.event, RealEntry.available_delta, RealEntry.held_delta,
                                    RealEntry.created_at).join(RealRequest).where(RealRequest.user_id == uid),
        "real_usdt_proofs": select(RealProof.request_id, RealProof.tx_id, RealProof.log_index)
        .join(RealRequest).where(RealRequest.user_id == uid),
    }


def encode(data):
    # Keep Decimal money lossless, including amounts beneath a JS number's precision.
    return json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")


async def write_export(db, user, stream):
    uid = user.id
    await db.scalar(select(Wallet.user_id).where(Wallet.user_id == uid).with_for_update(read=True))
    await stream.write(encode({"version": 1, "user_id": uid, "email": user.email, "created_at": user.created_at})[:-1])
    queries = projections(uid)
    if await privacy_support.installed(db):
        queries.update(privacy_support.projections(uid))
    for name, query in queries.items():
        await stream.write(b"," + encode(name) + b":[")
        rows = await db.stream(query.execution_options(yield_per=100))
        first = True
        async for page in rows.mappings().partitions(100):
            await stream.write((b"" if first else b",") + b",".join(encode(dict(row)) for row in page))
            first = False
        await stream.write(b"]")
    await stream.write(b"}")
    await stream.seek(0)
