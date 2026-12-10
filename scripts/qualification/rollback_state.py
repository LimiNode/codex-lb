"""Seed and verify a synthetic SQLite fixture across release images."""

import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.crypto import TokenEncryptor
from app.db.migrate import inspect_migration_state, run_upgrade
from app.db.models import Account, AccountStatus, DashboardSettings, StickySession, StickySessionKind

DATA_DIR = Path("/qualification-state")
DATABASE_URL = f"sqlite:///{DATA_DIR / 'store.db'}"
HEAD = "20260913_000000_add_oidc_provider_flow"
ACCOUNTS = {"fixture-active": AccountStatus.ACTIVE, "fixture-paused": AccountStatus.PAUSED}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("seed", "verify"))
    args = parser.parse_args()
    if DATA_DIR.resolve() != DATA_DIR or not os.path.ismount(DATA_DIR):
        raise SystemExit("Mount a dedicated qualification directory at /qualification-state.")
    if args.phase == "seed" and (DATA_DIR / "store.db").exists():
        raise SystemExit("Start with an empty qualification directory.")

    before = inspect_migration_state(DATABASE_URL)
    run_upgrade(DATABASE_URL, "head", bootstrap_legacy=False)
    after = inspect_migration_state(DATABASE_URL)
    assert after.current_revision == after.head_revision == HEAD
    encryptor = TokenEncryptor(key_file=DATA_DIR / "qualification.key")
    engine = create_engine(DATABASE_URL)
    with Session(engine) as session:
        if args.phase == "seed":
            session.add_all(
                Account(
                    id=account_id,
                    email=f"{account_id}@example.invalid",
                    plan_type="plus",
                    access_token_encrypted=encryptor.encrypt(f"synthetic-{account_id}"),
                    refresh_token_encrypted=encryptor.encrypt("synthetic-refresh"),
                    id_token_encrypted=encryptor.encrypt("synthetic-id"),
                    last_refresh=datetime(2026, 12, 1),
                    status=status,
                )
                for account_id, status in ACCOUNTS.items()
            )
            session.flush()
            session.add(
                StickySession(key="fixture-thread", kind=StickySessionKind.CODEX_SESSION, account_id="fixture-active")
            )
            settings = session.get(DashboardSettings, 1)
            assert settings is not None
            settings.routing_strategy = "single_account"
            settings.single_account_id = "fixture-active"
            settings.proxy_account_stream_limit = 2
            session.commit()

        accounts = session.scalars(select(Account).order_by(Account.id)).all()
        assert {account.id: account.status for account in accounts} == ACCOUNTS
        assert all(
            encryptor.decrypt(account.access_token_encrypted) == f"synthetic-{account.id}"
            and encryptor.decrypt(account.refresh_token_encrypted) == "synthetic-refresh"
            and encryptor.decrypt(account.id_token_encrypted) == "synthetic-id"
            for account in accounts
        )
        sticky = session.get(StickySession, ("fixture-thread", StickySessionKind.CODEX_SESSION))
        assert sticky is not None and sticky.account_id == "fixture-active"
        assert sticky.continuity_abandoned_at is None and sticky.continuity_abandonment_scope is None
        settings = session.get(DashboardSettings, 1)
        assert settings is not None
        assert settings.routing_strategy == "single_account" and settings.single_account_id == "fixture-active"
        assert settings.proxy_account_stream_limit == 2
    engine.dispose()
    print(
        json.dumps(
            {
                "phase": args.phase,
                "head_before": before.current_revision,
                "head_after": after.current_revision,
                "verified_accounts": len(accounts),
                "verified_settings": True,
                "verified_sticky_owner": True,
            }
        )
    )


if __name__ == "__main__":
    main()
