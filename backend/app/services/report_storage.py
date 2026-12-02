"""
Report workbooks are stored in the database (report_files.content), not only on disk:
the hosting disk is temporary and is wiped on every restart or deploy.
"""

from __future__ import annotations

import logging
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.reporting import ReportFile

logger = logging.getLogger(__name__)


def read_workbook(path: str | os.PathLike[str]) -> bytes | None:
    """Bytes of a workbook the generator just wrote, or None if it is missing."""
    try:
        return Path(path).read_bytes()
    except OSError:
        logger.warning("Report workbook not readable: %s", path)
        return None


async def load_report_content(db: AsyncSession, report_file_id: uuid.UUID) -> tuple[str, bytes] | None:
    """(file name, bytes) of a stored report, or None if it has no stored content."""
    row = (
        await db.execute(
            select(ReportFile.file_name, ReportFile.content).where(ReportFile.id == report_file_id)
        )
    ).first()
    if row is None or not row.content:
        return None
    return row.file_name, row.content


async def materialize_report_attachments(db: AsyncSession, attachments: list[dict]) -> list[str]:
    """
    For queued emails that reference a stored report (report_file_id) whose disk copy is gone,
    write the bytes from the database to a temporary file the mail transport can attach.
    Returns the temporary paths so the caller can delete them after sending.
    """
    temp_paths: list[str] = []
    for att in attachments:
        file_id = att.get("report_file_id")
        if not file_id or (att.get("path") and os.path.isfile(att["path"])):
            continue
        try:
            stored = await load_report_content(db, uuid.UUID(str(file_id)))
        except ValueError:
            stored = None
        if stored is None:
            logger.warning("Email attachment skipped - report %s has no stored content", file_id)
            continue
        file_name, content = stored
        fd, temp_path = tempfile.mkstemp(suffix=Path(file_name).suffix or ".xlsx")
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        att["path"] = temp_path
        att.setdefault("filename", file_name)
        temp_paths.append(temp_path)
    return temp_paths


async def release_expired_report_content(db: AsyncSession, now: datetime | None = None) -> int:
    """Free database space: drop the stored bytes of expired reports (the rows stay as history)."""
    result = await db.execute(
        update(ReportFile)
        .where(ReportFile.expires_at < (now or datetime.now(UTC)), ReportFile.content.is_not(None))
        .values(content=None)
    )
    await db.commit()
    return result.rowcount or 0
