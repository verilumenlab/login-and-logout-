"""
Report workbooks are stored in the database, and Neon connection strings work with asyncpg.
"""

# ruff: noqa: F811  (pytest fixture imported from another test module is used as an argument)

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_auth_phase3 import setup_auth_environment  # noqa: F401  (pytest fixture)

from app.core.config import Settings
from app.models.notification import EmailOutbox
from app.models.reporting import ReportFile, ReportJob, ReportStatus, ReportType
from app.services import email_service as email_service_module
from app.services.email_service import EmailService
from app.services.email_transports import TransportSendResult
from app.services.report_storage import release_expired_report_content

pytestmark = pytest.mark.asyncio

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
WORKBOOK = b"PK\x03\x04 stored-in-database workbook bytes"


async def _stored_report(db: AsyncSession, env: dict, *, expires_in_days: int = 90) -> ReportFile:
    now = datetime.now(UTC)
    job = ReportJob(
        organization_id=env["org"].id,
        requester_id=env["admin_user"].id,
        report_type=ReportType.WEEKLY,
        status=ReportStatus.COMPLETED,
        parameters_json={},
        started_at=now,
        completed_at=now,
    )
    db.add(job)
    await db.flush()
    rep_file = ReportFile(
        report_job_id=job.id,
        file_name="weekly_digest.xlsx",
        storage_path="/nonexistent/wiped-disk/weekly_digest.xlsx",  # the disk copy is gone
        content=WORKBOOK,
        file_size_bytes=len(WORKBOOK),
        mime_type=XLSX_MIME,
        expires_at=now + timedelta(days=expires_in_days),
    )
    db.add(rep_file)
    await db.commit()
    return rep_file


async def test_download_serves_workbook_from_database_after_disk_wipe(
    client: AsyncClient, db_session: AsyncSession, setup_auth_environment: dict
):
    env = setup_auth_environment
    rep_file = await _stored_report(db_session, env)
    login = await client.post("/api/v1/auth/login", json={"email": env["admin_email"], "password": "AdminPass123!"})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    res = await client.get(f"/api/v1/reports/files/{rep_file.id}/download", headers=headers)
    assert res.status_code == 200, res.text
    assert res.content == WORKBOOK


async def test_queued_report_email_attaches_workbook_from_database(
    db_session: AsyncSession, setup_auth_environment: dict, monkeypatch
):
    env = setup_auth_environment
    rep_file = await _stored_report(db_session, env)
    seen: dict[str, object] = {}

    class CapturingTransport:
        async def send(self, **kwargs):
            att = kwargs["attachments"][0]
            seen["filename"] = att["filename"]
            seen["path"] = att["path"]
            with open(att["path"], "rb") as fh:
                seen["bytes"] = fh.read()
            return TransportSendResult(success=True, provider_message_id="test-1")

    monkeypatch.setattr(email_service_module, "get_email_transport", lambda *a, **k: CapturingTransport())

    outbox = await EmailService.notify_attendance_report(
        db=db_session,
        organization_id=env["org"].id,
        recipient_email="hr.reports@example.com",
        recipient_name="HR",
        report_frequency="WEEKLY",
        date_str=f"wk-{rep_file.id}",
        stats={},
        attachment_path=rep_file.storage_path,
        attachment_filename=rep_file.file_name,
        attachment_report_file_id=rep_file.id,
    )
    stored = await db_session.get(EmailOutbox, outbox.id)
    assert stored.attachments and str(rep_file.id) in stored.attachments

    assert seen["bytes"] == WORKBOOK
    assert seen["filename"] == "weekly_digest.xlsx"
    assert not os.path.exists(str(seen["path"]))  # temporary copy cleaned up


async def test_expired_report_content_is_released(db_session: AsyncSession, setup_auth_environment: dict):
    env = setup_auth_environment
    expired = await _stored_report(db_session, env, expires_in_days=-1)
    current = await _stored_report(db_session, env)

    assert await release_expired_report_content(db_session) >= 1

    rows = (
        await db_session.execute(
            select(ReportFile.id, ReportFile.content)
            .where(ReportFile.id.in_([expired.id, current.id]))
        )
    ).all()
    contents = {row.id: row.content for row in rows}
    assert contents[expired.id] is None  # row kept as history, bytes freed
    assert contents[current.id] == WORKBOOK


def test_neon_connection_string_is_translated_for_asyncpg():
    neon = "postgresql://u:p@ep-cool-1.ap-southeast-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    s = Settings(DATABASE_URL=neon, SYNC_DATABASE_URL=None)
    assert s.get_async_database_url() == "postgresql+asyncpg://u:p@ep-cool-1.ap-southeast-1.aws.neon.tech/neondb?ssl=require"
    # Alembic (psycopg2 / libpq) understands the original options.
    assert s.get_sync_database_url() == neon.replace("postgresql://", "postgresql+psycopg2://")

    pooled = Settings(DATABASE_URL=neon.replace("ep-cool-1.", "ep-cool-1-pooler."), SYNC_DATABASE_URL=None)
    assert "prepared_statement_cache_size=0" in pooled.get_async_database_url()
