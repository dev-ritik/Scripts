import asyncio
import glob
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Dict, Optional, Tuple, List
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

import configs
from init import DATA_DIR
from provider.base_provider import MemoryProvider, MessageType, Message


class GrowwProvider(MemoryProvider):
    NAME = "Groww"
    DATA_PATH = os.path.join(DATA_DIR, 'groww')
    # filepath -> (mtime_ns, size, start_date, end_date)
    _FILE_DATE_RANGES: Dict[
        str, Tuple[int, int, Optional[date], Optional[date]]
    ] = {}

    TIMEZONE = ZoneInfo("Asia/Kolkata")

    FILE_PATTERN = "Stocks_Order_History_*.xlsx"

    @staticmethod
    def _parse_execution_datetime(value) -> Optional[datetime]:
        """Parse Groww execution date/time into a timezone-aware datetime."""

        if isinstance(value, datetime):
            dt = value

        elif isinstance(value, date):
            dt = datetime.combine(value, datetime.min.time())

        elif isinstance(value, str):
            value = value.strip()

            if not value:
                return None

            dt = None

            for fmt in (
                    "%d-%m-%Y %I:%M %p",
                    "%d-%m-%Y %I:%M:%S %p",
                    "%d-%m-%Y %H:%M:%S",
                    "%d-%m-%Y %H:%M",
            ):
                try:
                    dt = datetime.strptime(value, fmt)
                    break
                except ValueError:
                    continue

            if dt is None:
                try:
                    dt = datetime.fromisoformat(value)
                except ValueError:
                    return None

        else:
            return None

        # Groww export timestamps are in IST.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=GrowwProvider.TIMEZONE)

        return dt

    @staticmethod
    def _get_file_path(data_path: str) -> Optional[str]:
        """Find the Groww XLSX file."""

        files = glob.glob(
            os.path.join(data_path, GrowwProvider.FILE_PATTERN)
        )

        if not files:
            return None

        # Normally there is only one file.
        # If multiple exports exist, use the most recently modified one.
        return max(files, key=os.path.getmtime)

    @staticmethod
    def _find_header(ws):
        """
        Find the actual transaction header row.

        Groww has metadata rows before the transaction table.
        """

        for row_num, row in enumerate(
                ws.iter_rows(min_row=1, max_row=30, values_only=True),
                start=1
        ):
            columns = {
                str(value).strip().strip("*").lower(): idx
                for idx, value in enumerate(row)
                if value is not None
            }

            if all(
                    key in columns
                    for key in ("symbol", "type", "execution date and time")
            ):
                return row_num, columns

        return None, {}

    @staticmethod
    def _to_decimal(value) -> Decimal:
        if value is None or value == "":
            return Decimal(0)

        try:
            return Decimal(str(value).replace(",", "").strip())
        except (InvalidOperation, ValueError):
            return Decimal(0)

    @classmethod
    def _get_start_end_dates_for_file_sync(
            cls,
            filepath: str
    ) -> Tuple[Optional[date], Optional[date]]:

        stat = os.stat(filepath)
        mtime_ns = stat.st_mtime_ns
        size = stat.st_size

        cached = cls._FILE_DATE_RANGES.get(filepath)

        if cached and cached[:2] == (mtime_ns, size):
            return cached[2], cached[3]

        start_date = None
        end_date = None

        wb = load_workbook(
            filepath,
            read_only=True,
            data_only=True
        )

        try:
            ws = wb.worksheets[0]

            header_row, columns = cls._find_header(ws)

            if header_row is None:
                return None, None

            date_idx = columns["execution date and time"]

            for row in ws.iter_rows(
                    min_row=header_row + 1,
                    values_only=True
            ):
                if date_idx >= len(row):
                    continue

                dt = cls._parse_execution_datetime(row[date_idx])

                if dt is None:
                    continue

                curr_date = dt.date()

                if start_date is None:
                    start_date = curr_date

                # Rows are sorted ascending.
                end_date = curr_date

        finally:
            wb.close()

        cls._FILE_DATE_RANGES[filepath] = (
            mtime_ns,
            size,
            start_date,
            end_date
        )

        return start_date, end_date

    @classmethod
    async def _get_start_end_dates_for_file(
            cls,
            filepath: str
    ) -> Tuple[Optional[date], Optional[date]]:

        return await asyncio.to_thread(
            cls._get_start_end_dates_for_file_sync,
            filepath
        )

    def _fetch_sync(
            self,
            filepath: str,
            start_date: date,
            end_date: date,
            pattern=None,
    ) -> List[Message]:

        results: List[Message] = []

        start_str = start_date.isoformat()
        end_str = end_date.isoformat()

        wb = load_workbook(
            filepath,
            read_only=True,
            data_only=True
        )

        try:
            ws = wb.worksheets[0]

            header_row, columns = self._find_header(ws)

            if header_row is None:
                return results

            # Required columns
            required = (
                "symbol",
                "type",
                "quantity",
                "value",
                "exchange",
                "execution date and time",
            )

            if not all(col in columns for col in required):
                return results

            # Optional column
            status_idx = columns.get("order status")

            def get_value(row, column):
                idx = columns[column]
                return row[idx] if idx < len(row) else None

            for row in ws.iter_rows(
                    min_row=header_row + 1,
                    values_only=True
            ):

                execution_time = get_value(
                    row, "execution date and time"
                )

                if execution_time is None:
                    continue

                dt = self._parse_execution_datetime(execution_time)

                if dt is None:
                    continue

                # Compare dates before creating Message objects.
                curr_date = dt.date().isoformat()

                if curr_date < start_str:
                    continue

                # Rows are sorted ascending.
                if curr_date > end_str:
                    break

                # Only executed orders represent actual transactions.
                if status_idx is not None:
                    status = (
                        str(row[status_idx]).strip().lower()
                        if status_idx < len(row) and row[status_idx]
                        else ""
                    )

                    if status != "executed":
                        continue

                symbol = get_value(row, "symbol")
                trade_type = get_value(row, "type")
                quantity = self._to_decimal(
                    get_value(row, "quantity")
                )
                value = self._to_decimal(
                    get_value(row, "value")
                )

                if not symbol or not trade_type:
                    continue

                # Groww's Value is the total transaction value.
                # Calculate average execution price per share.
                price = value / quantity if quantity else Decimal(0)

                trade_type = str(trade_type).strip().upper()
                symbol = str(symbol).strip()

                text = (
                    f"{trade_type} {float(quantity):g} {symbol} "
                    f"@ ₹{price:.2f}"
                )

                if pattern and not pattern.search(text):
                    continue

                # Convert IST to UTC, keeping the existing Message convention.
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)

                results.append(
                    Message(
                        _datetime=dt,
                        message=text,
                        message_type=MessageType.SENT,
                        provider=self.NAME,
                        sender=configs.USER
                    )
                )

        finally:
            wb.close()

        return results

    async def _fetch(
            self,
            start_date: date,
            end_date: date,
            ignore_groups: bool = False,
            exclude_system_messages: bool = True,
            senders: List[str] = None,
            search_regex: str = None,
            hide_personal_entry: bool = False
    ) -> List[Message]:

        results: List[Message] = []

        if senders:
            if len(senders) != 1 or senders[0].lower() != configs.USER.lower():
                return results

        filepath = self._get_file_path(self.DATA_PATH)

        if not filepath:
            print("No Groww order history file found")
            return results

        # Use cached file metadata to skip unnecessary workbook reads.
        file_start, file_end = await self._get_start_end_dates_for_file(
            filepath
        )

        if file_start is None or file_end is None:
            return results

        if file_end < start_date or file_start > end_date:
            return results

        pattern = re.compile(search_regex) if search_regex else None

        return await asyncio.to_thread(
            self._fetch_sync,
            filepath,
            start_date,
            end_date,
            pattern
        )

    async def _get_start_end_date(self):

        filepath = self._get_file_path(self.DATA_PATH)

        if not filepath:
            return None, None

        return await self._get_start_end_dates_for_file(filepath)
