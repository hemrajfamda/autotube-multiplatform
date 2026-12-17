"""Persistent queue storage backed by Google Sheets (with an in-memory store for testing).

Required 'queue' sheet columns (exact order):
  job_id, chat_id, message_id, file_id, file_name, caption, status,
  scheduled_at, platforms, attempts, youtube_status, instagram_status,
  facebook_status, post_urls, error, created_at, completed_at
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

QUEUE_COLUMNS: List[str] = [
    "job_id",
    "chat_id",
    "message_id",
    "file_id",
    "file_name",
    "caption",
    "status",
    "scheduled_at",
    "platforms",
    "attempts",
    "youtube_status",
    "instagram_status",
    "facebook_status",
    "post_urls",
    "error",
    "created_at",
    "completed_at",
]

SETTINGS_COLUMNS: List[str] = ["key", "value"]


class BaseQueueStore(ABC):
    """Abstract storage interface for queue jobs and key-value settings."""

    @abstractmethod
    def get_all_jobs(self) -> List[Dict[str, str]]:
        raise NotImplementedError

    @abstractmethod
    def append_job(self, job: Dict[str, Any]) -> None:
        raise NotImplementedError

    @abstractmethod
    def update_job(self, job_id: str, updates: Dict[str, Any]) -> bool:
        raise NotImplementedError

    @abstractmethod
    def get_setting(self, key: str, default: str = "") -> str:
        raise NotImplementedError

    @abstractmethod
    def set_setting(self, key: str, value: str) -> None:
        raise NotImplementedError


class InMemoryQueueStore(BaseQueueStore):
    """In-memory store used for automated tests and local dry runs."""

    def __init__(self) -> None:
        self._jobs: List[Dict[str, str]] = []
        self._settings: Dict[str, str] = {}

    def get_all_jobs(self) -> List[Dict[str, str]]:
        return [dict(j) for j in self._jobs]

    def append_job(self, job: Dict[str, Any]) -> None:
        normalized = {col: str(job.get(col, "")) for col in QUEUE_COLUMNS}
        self._jobs.append(normalized)

    def update_job(self, job_id: str, updates: Dict[str, Any]) -> bool:
        for row in self._jobs:
            if row.get("job_id") == job_id:
                for k, v in updates.items():
                    if k in QUEUE_COLUMNS:
                        row[k] = str(v)
                return True
        return False

    def get_setting(self, key: str, default: str = "") -> str:
        return self._settings.get(key, default)

    def set_setting(self, key: str, value: str) -> None:
        self._settings[key] = str(value)


class GoogleSheetsQueueStore(BaseQueueStore):
    """Google Sheets persistent queue store using Service Account authentication."""

    def __init__(
        self,
        sheet_id: str,
        service_account_json: str,
        sheet_name: str = "queue",
        settings_sheet_name: str = "settings",
    ) -> None:
        if not sheet_id:
            raise ValueError("GOOGLE_SHEET_ID is required for GoogleSheetsQueueStore.")
        if not service_account_json:
            raise ValueError("GOOGLE_SERVICE_ACCOUNT_JSON is required for GoogleSheetsQueueStore.")

        import gspread
        from google.oauth2.service_account import Credentials

        scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ]

        # Accept either raw JSON string or a path to a JSON file
        raw_val = service_account_json.strip()
        if raw_val.startswith("{"):
            info = json.loads(raw_val)
            creds = Credentials.from_service_account_info(info, scopes=scopes)
        else:
            creds = Credentials.from_service_account_file(raw_val, scopes=scopes)

        self._client = gspread.authorize(creds)
        self._spreadsheet = self._client.open_by_key(sheet_id)
        self._sheet_name = sheet_name
        self._settings_sheet_name = settings_sheet_name

        self._queue_ws = self._ensure_worksheet(sheet_name, QUEUE_COLUMNS)
        self._settings_ws = self._ensure_worksheet(settings_sheet_name, SETTINGS_COLUMNS)

    def _ensure_worksheet(self, title: str, headers: List[str]):
        import gspread

        try:
            ws = self._spreadsheet.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self._spreadsheet.add_worksheet(title=title, rows=1000, cols=len(headers))
            ws.append_row(headers, value_input_option="RAW")
            return ws

        existing_headers = ws.row_values(1)
        if not existing_headers:
            ws.append_row(headers, value_input_option="RAW")
        elif existing_headers[: len(headers)] != headers:
            logger.warning(
                "Worksheet '%s' headers differ from expected schema. Updating header row.",
                title,
            )
            ws.update(range_name=f"A1:{self._col_letter(len(headers))}1", values=[headers])
        return ws

    @staticmethod
    def _col_letter(col_idx: int) -> str:
        result = ""
        while col_idx > 0:
            col_idx, rem = divmod(col_idx - 1, 26)
            result = chr(65 + rem) + result
        return result

    def get_all_jobs(self) -> List[Dict[str, str]]:
        rows = self._queue_ws.get_all_values()
        if len(rows) <= 1:
            return []
        headers = rows[0]
        jobs: List[Dict[str, str]] = []
        for row in rows[1:]:
            if not any(cell.strip() for cell in row):
                continue
            padded = row + [""] * max(0, len(headers) - len(row))
            record = {headers[i]: padded[i] for i in range(len(headers))}
            # Ensure all canonical columns exist
            for col in QUEUE_COLUMNS:
                record.setdefault(col, "")
            jobs.append(record)
        return jobs

    def append_job(self, job: Dict[str, Any]) -> None:
        row_values = [str(job.get(col, "")) for col in QUEUE_COLUMNS]
        self._queue_ws.append_row(row_values, value_input_option="RAW")

    def update_job(self, job_id: str, updates: Dict[str, Any]) -> bool:
        all_rows = self._queue_ws.get_all_values()
        if len(all_rows) <= 1:
            return False
        headers = all_rows[0]
        try:
            job_id_idx = headers.index("job_id")
        except ValueError:
            job_id_idx = 0

        target_row_num = None
        current_row: List[str] = []
        for idx, row in enumerate(all_rows[1:], start=2):
            if len(row) > job_id_idx and row[job_id_idx] == job_id:
                target_row_num = idx
                current_row = row + [""] * max(0, len(QUEUE_COLUMNS) - len(row))
                break

        if target_row_num is None:
            return False

        row_dict = {QUEUE_COLUMNS[i]: current_row[i] for i in range(len(QUEUE_COLUMNS))}
        for key, val in updates.items():
            if key in QUEUE_COLUMNS:
                row_dict[key] = str(val)

        new_values = [row_dict[col] for col in QUEUE_COLUMNS]
        end_col = self._col_letter(len(QUEUE_COLUMNS))
        self._queue_ws.update(
            range_name=f"A{target_row_num}:{end_col}{target_row_num}",
            values=[new_values],
            value_input_option="RAW",
        )
        return True

    def get_setting(self, key: str, default: str = "") -> str:
        rows = self._settings_ws.get_all_values()
        for row in rows[1:]:
            if len(row) >= 2 and row[0] == key:
                return row[1]
        return default

    def set_setting(self, key: str, value: str) -> None:
        rows = self._settings_ws.get_all_values()
        for idx, row in enumerate(rows[1:], start=2):
            if len(row) >= 1 and row[0] == key:
                self._settings_ws.update(
                    range_name=f"B{idx}",
                    values=[[str(value)]],
                    value_input_option="RAW",
                )
                return
        self._settings_ws.append_row([key, str(value)], value_input_option="RAW")
