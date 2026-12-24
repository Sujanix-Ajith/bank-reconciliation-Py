"""Measure the SRS response times: python -m tests.performance

A month of 5,000 lines within 1 minute, screens within 3 seconds for 15 users,
statements within 30 seconds. Uses a disposable database.
"""

import logging
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any

import httpx

from tests.conftest import PASSWORD, World, sbi_csv

LINES, MONTHS, USERS, PORT = 5000, 8, 15, 8011
BASE = f"http://127.0.0.1:{PORT}"


def report(name: str, seconds: float, limit: float) -> bool:
    """Print one measurement."""
    print(f"{'PASS' if seconds <= limit else 'FAIL'}  {name}: {seconds:.2f} s (limit {limit} s)")
    return seconds <= limit


def timed(action: Any) -> tuple[Any, float]:
    """Run and time an action."""
    start = time.perf_counter()
    return action(), time.perf_counter() - start


def prepare() -> tuple[World, list[bool]]:
    """Load the months, timing the upload and matching of the first one."""
    from app.core.database import Base, get_engine, new_session
    from app.core.models import User
    from app.services import auth, recon, rules

    Base.metadata.create_all(get_engine())
    db = new_session()
    user = User(
        login_id="accounts01", name="A", role="accounts", password=auth.hash_password(PASSWORD)
    )
    db.add(user)
    db.commit()
    world, results = World(db, user), []
    for number in range(200):
        tagging = (world.office, world.abc, world.project_a)
        rules.save_rule(db, user, f"NEFT PARTY {chr(65 + number % 26)}{number:03}X", 10, tagging)
    db.commit()
    opening = 1000000
    for index in range(MONTHS):
        month = date(2026, 4 + index, 1)
        entries = [
            (1 + n * 28 // LINES, f"NEFT-PARTY {chr(65 + n % 200 % 26)}{n % 200:03}X-{n}", f"R{n}",
             "10" if n % 2 else "0", "0" if n % 2 else "10")
            for n in range(LINES)
        ]  # fmt: skip
        content = sbi_csv(entries, str(opening), month)

        def load(content: bytes = content, month: date = month) -> Any:
            from app.services import statements

            item = statements.upload_statement(db, user, world.bank, month, "a.csv", content)
            recon.run_matching(db, user, item.id)
            return item

        item, seconds = timed(load)
        if not index:
            results.append(report(f"Upload and match {LINES} lines", seconds, 60))
        recon.complete_recon(db, user, item.id)
    return world, results


def browse(paths: list[str]) -> dict[str, float]:
    """Log in as one user and open each screen."""
    with httpx.Client(base_url=BASE, follow_redirects=True, timeout=60) as client:
        form = {"login_id": "accounts01", "password": PASSWORD}
        assert client.post("/login", data=form).status_code == 200
        times = {}
        for path in paths:
            response, times[path] = timed(lambda path=path: client.get(path))
            assert response.status_code == 200, path
    return times


def main() -> None:
    """Run every measurement and exit with 1 when one misses its limit."""
    world, results = prepare()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    server = subprocess.Popen(  # noqa: S603 - fixed command
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--port",
            str(PORT),
            "--log-level",
            "error",
        ]
    )
    try:
        for _ in range(100):
            try:
                httpx.get(f"{BASE}/health")
                break
            except httpx.TransportError:
                time.sleep(0.2)
        category = f"/reports/category?year=2026-27&level=2&category_id={world.office}"
        screens = [
            "/",
            "/recon",
            "/recon/1",
            "/recon/exceptions",
            "/dashboards/projects?year=2026-27",
            "/dashboards/banks?year=2026-27",
            "/masters/banks",
        ]
        with ThreadPoolExecutor(USERS) as pool:
            runs = list(pool.map(browse, [screens] * USERS))
        for path in screens:
            slowest = max(run[path] for run in runs)
            results.append(report(f"{USERS} users at once, slowest {path}", slowest, 3))
        for path in ("/reports/annual?year=2026-27", category):
            for kind in ("", "&format=xlsx", "&format=pdf"):
                seconds = browse([path + kind])[path + kind]
                name = f"{LINES * MONTHS} rows, {path.split('?')[0]} {kind[8:] or 'screen'}"
                results.append(report(name, seconds, 30))
    finally:
        server.terminate()
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
