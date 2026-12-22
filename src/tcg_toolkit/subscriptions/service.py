"""Manage an account's subscriptions and query interval."""
import json
import time
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from ..catalog.identity import favorite_source
from ..catalog.models import SearchSource
from ..persistence.models import Favorite, Subscription, SubscriptionEmail, User
from .products import fetch_product_snapshot
from .recipients import notification_recipient
from .schedule import scheduled_scan


class VerifiedEmailRequired(Exception):
    """The account needs a verified address for subscription notifications."""


def _record(row):
    return dict(id=row.id, item=json.loads(row.snapshot), created_at=row.created_at,
                checked_at=row.checked_at, last_error=row.last_error,
                next_check_at=row.next_check_at)


def merge_snapshot_metadata(snapshot, saved):
    """Keep catalog metadata when the merchant detail page omits it."""
    return {**snapshot, **{key: saved[key] for key in ('card_number', 'rarity', 'image_url')
                           if not snapshot.get(key) and saved.get(key)}}


def _settings(db, account):
    """The account interval and the scan expected to check its earliest due card."""
    due = db.scalar(select(func.min(Subscription.next_check_at)).where(Subscription.user_id == account.id))
    return {'interval_hours': account.subscription_interval_hours,
            'next_check_at': None if due is None else scheduled_scan(due, time.time())}


def get_settings(database, user_id):
    with database.session() as db:
        return _settings(db, db.get(User, user_id))


def update_interval(database, user_id, interval_hours):
    with database.session() as db:
        account = db.get(User, user_id, with_for_update=True)
        account.subscription_interval_hours = interval_hours
        db.execute(update(Subscription).where(Subscription.user_id == user_id).values(
            next_check_at=Subscription.checked_at + interval_hours * 3600))
        return _settings(db, account)


def list_subscriptions(database, user_id):
    with database.session() as db:
        rows = db.scalars(select(Subscription).where(Subscription.user_id == user_id)
                          .order_by(Subscription.created_at.desc(), Subscription.id))
        return [_record(row) for row in rows]


def _history_point(at, snapshot):
    return dict(at=at, price=snapshot['price'], currency=snapshot['currency'],
                stock_status=snapshot['stock_status'], stock_quantity=snapshot['stock_quantity'])


def subscription_history(database, user_id, subscription_id):
    with database.session() as db:
        row = db.scalar(select(Subscription).where(Subscription.id == subscription_id,
                                                  Subscription.user_id == user_id))
        if row is None:
            return None
        # Each outbox entry can contain multiple cards. Filter batches before decoding.
        batches = db.scalars(select(SubscriptionEmail.changes).where(
            SubscriptionEmail.user_id == user_id, SubscriptionEmail.created_at >= row.created_at,
            SubscriptionEmail.changes.contains(row.id)))
        changes = [change for batch in batches for change in json.loads(batch)
                   if change['subscription_id'] == row.id]
        changes.sort(key=lambda change: change['checked_at'])
        initial = changes[0]['before'] if changes else json.loads(row.snapshot)
        points = [_history_point(row.created_at, initial)]
        points.extend(_history_point(change['checked_at'], change['after']) for change in changes)
        return dict(subscription_id=row.id, points=points)


def subscribe(database, user_id, game, product_url):
    query = select(Subscription).where(Subscription.user_id == user_id, Subscription.game == game.value,
                                       Subscription.product_url == product_url)
    with database.session() as db:
        if not notification_recipient(db.get(User, user_id)):
            raise VerifiedEmailRequired
        row = db.scalar(query)
        if row is not None:
            return _record(row)
    now = int(time.time())
    snapshot = fetch_product_snapshot(game, product_url)
    with database.session() as db:
        # Serialize creation with account-wide interval changes after network I/O.
        account = db.get(User, user_id, with_for_update=True)
        if favorite_source(product_url) != SearchSource.YUYUTEI:
            saved = db.scalar(select(Favorite.snapshot).where(
                Favorite.user_id == user_id, Favorite.game == game.value, Favorite.product_url == product_url))
            if saved:
                snapshot = merge_snapshot_metadata(snapshot, json.loads(saved))
        db.execute(insert(Subscription).values(
            id=str(uuid.uuid4()), user_id=user_id, game=game.value,
            product_url=product_url, snapshot=json.dumps(snapshot),
            created_at=now, checked_at=now,
            next_check_at=now + account.subscription_interval_hours * 3600,
        ).on_conflict_do_nothing(index_elements=['user_id', 'game', 'product_url']))
        return _record(db.scalar(query))


def unsubscribe(database, user_id, subscription_id):
    with database.session() as db:
        row = db.scalar(select(Subscription).where(Subscription.id == subscription_id,
                        Subscription.user_id == user_id).with_for_update())
        if row is None:
            return False
        db.delete(row)
        return True
