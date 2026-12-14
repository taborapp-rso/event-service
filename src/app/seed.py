"""Idempotent seed data. Runs after migrations when SEED_DATA=true: `python -m app.seed`."""

import asyncio
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select

from app.core.config import get_settings
from app.domain.models import utcnow
from app.infrastructure.db import get_engine, get_sessionmaker
from app.infrastructure.orm import EventRow

# (title, description, location, days from now, duration hours, capacity, is_public)
EVENTS = [
    ("Jesenski izlet na Goro Oljko", "Celodnevni izlet z orientacijo. S seboj malica in pohodni čevlji.",
     "Gora Oljka", 14, 8, 30, True),
    ("Čistilna akcija ob Savinji", "Pomagamo očistiti bregove Savinje. Rokavice in vreče dobite pri nas.",
     "Celje, Špica", 21, 4, None, True),
    ("Zimovanje v Logarski dolini", "Tridnevno zimovanje za vse veje. Prijave so obvezne.",
     "Logarska dolina", 45, 60, 40, True),
    ("Vodniški tečaj", "Interno izobraževanje za vodnike vodov.", "Taborniški dom", 30, 6, 2, False),
    ("Taborni ogenj ob dnevu tabornikov", "Druženje ob ognju s pesmijo in kitaro.",
     "Taborni prostor ob Savinji", 60, 3, 80, True),
]


async def seed() -> None:
    if not get_settings().seed_data:
        print("SEED_DATA is not enabled, skipping seed")
        return
    async with get_sessionmaker()() as session:
        if await session.scalar(select(func.count()).select_from(EventRow)):
            print("seed data already present")
        else:
            now = utcnow()
            for title, description, location, days, hours, capacity, is_public in EVENTS:
                start = (now + timedelta(days=days)).replace(hour=8, minute=0, second=0, microsecond=0)
                session.add(EventRow(
                    id=uuid4(), title=title, description=description, location=location,
                    starts_at=start, ends_at=start + timedelta(hours=hours),
                    contact_name="Ana Novak", contact_email="dogodki@taborapp.test",
                    capacity=capacity, is_public=is_public, status="SCHEDULED",
                    created_at=now, updated_at=now,
                ))
            await session.commit()
            print(f"seeded {len(EVENTS)} events")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(seed())
