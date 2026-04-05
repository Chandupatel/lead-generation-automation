#!/usr/bin/env python3
"""
scripts/init_db.py
Initialize the database and create the first admin user.
Run once after deployment: python scripts/init_db.py
"""
import asyncio
import sys
import os

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.security import hash_password
from app.db.models import User, UserRoleEnum
from app.db.session import AsyncSessionLocal, async_engine
from app.db.models import Base


async def init_db():
    print("Creating database tables...")
    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print("✅ Tables created")

    # Create admin user
    admin_email = input("Admin email [admin@fbip.co]: ").strip() or "admin@fbip.co"
    admin_password = input("Admin password: ").strip()
    if not admin_password:
        print("❌ Password cannot be empty")
        return

    async with AsyncSessionLocal() as db:
        from sqlalchemy import select
        existing = await db.scalar(select(User).where(User.email == admin_email))
        if existing:
            print(f"ℹ️  User {admin_email} already exists — skipping creation")
        else:
            user = User(
                email=admin_email,
                hashed_password=hash_password(admin_password),
                full_name="FBIP Admin",
                role=UserRoleEnum.ADMIN,
                is_active=True,
            )
            db.add(user)
            await db.commit()
            print(f"✅ Admin user created: {admin_email}")

    print("\n✅ Database initialization complete!")
    print("You can now start the application with: docker-compose up")


if __name__ == "__main__":
    asyncio.run(init_db())
