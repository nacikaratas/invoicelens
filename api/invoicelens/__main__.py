from __future__ import annotations

import argparse

import uvicorn

from invoicelens.application.service import InvoiceService
from invoicelens.composition import SAMPLES_DIR, build_service
from invoicelens.config import Settings
from invoicelens.demo import load_samples, seed_vendors
from invoicelens.infrastructure.migrate import migrate
from invoicelens.interface.api import create_app


def seed_and_load(service: InvoiceService, dsn: str) -> int:
    seed_vendors(dsn)
    return load_samples(service, SAMPLES_DIR)


def main() -> None:
    parser = argparse.ArgumentParser(prog="invoicelens")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run migrations and start the API")
    serve.add_argument("--port", type=int, default=8000)
    sub.add_parser("migrate", help="apply pending SQL migrations")
    sub.add_parser("seed", help="load vendors and sample invoices")
    args = parser.parse_args()
    settings = Settings()

    applied = migrate(settings.database_url)
    if args.cmd == "migrate":
        print("applied:", ", ".join(applied) or "nothing (up to date)")
        return
    service, repo = build_service(settings)
    if args.cmd == "seed" or settings.demo_seed:
        seed_vendors(settings.database_url)
        print("loaded sample invoices:", load_samples(service, SAMPLES_DIR))
        if args.cmd == "seed":
            return
    app = create_app(
        service,
        repo,
        [o.strip() for o in settings.cors_origins.split(",")],
        settings.review_lease_seconds,
        seeder=lambda: seed_and_load(service, settings.database_url),
    )
    uvicorn.run(app, host="0.0.0.0", port=args.port)


if __name__ == "__main__":
    main()
