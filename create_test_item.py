from datetime import datetime, timedelta, UTC
import uuid
from store.db import SyncDB
from models.item import Item, ItemKind, Category, RiskLevel, Confidence, Status

db = SyncDB('sync.db')
past = (datetime.now(UTC) - timedelta(days=2)).date().isoformat()
now = datetime.now(UTC).isoformat()
item = Item(
    id=str(uuid.uuid4()),
    kind=ItemKind.COMMITMENT,
    category=Category.CUSTOMER_COMMITMENT,
    source_channel_id='C0BBCQECUTZ',
    source_message_ts='1781900000.000000',
    source_permalink='',
    author_user_id='U0BBQSP0X45',
    owner_user_id='U0BBQSP0X45',
    text_excerpt='TEST escalation item',
    subject_tags=['test-escalation'],
    due_date=past,
    due_date_raw='2 days ago',
    risk_level=RiskLevel.HIGH,
    risk_types=[],
    confidence=Confidence.EXPLICIT,
    status=Status.DETECTED,
    created_at=now,
    updated_at=now,
)
db.create_item(item)
print('created test item id=', item.id)
