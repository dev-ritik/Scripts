import asyncio
import csv
import os
import re
from datetime import date, timezone, datetime
from typing import List, Tuple, Optional, Dict
from zoneinfo import ZoneInfo

import aiofiles

import configs
from init import DATA_DIR
from provider.base_provider import MemoryProvider, MessageType, Message


class ZerodhaProvider(MemoryProvider):
    NAME = "Zerodha"
    DATA_PATH = os.path.join(DATA_DIR, 'zerodha')
    # filepath -> (mtime_ns, size, start_date, end_date)
    _FILE_DATE_RANGES: Dict[
        str, Tuple[int, int, Optional[date], Optional[date]]
    ] = {}
    TIMEZONE = ZoneInfo("Asia/Kolkata")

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

        pattern = re.compile(search_regex) if search_regex else None

        # Get file metadata (cached after the first scan).
        csv_files = []

        for filename in os.listdir(self.DATA_PATH):
            filepath = os.path.join(self.DATA_PATH, filename)

            if os.path.isfile(filepath) and filename.lower().endswith(".csv"):
                csv_files.append(filepath)

        metadata = await asyncio.gather(*[
            self._get_start_end_dates_for_file(filepath)
            for filepath in csv_files
        ])

        # Sort by start date to allow early termination.
        files = sorted(
            [
                (filepath, start, end)
                for filepath, (start, end) in zip(csv_files, metadata)
                if start is not None and end is not None
            ],
            key=lambda x: x[1]
        )

        start_str = start_date.isoformat()
        end_str = end_date.isoformat()

        batches = {}

        for filepath, file_start, file_end in files:

            # Skip files outside the requested date range.
            if file_end < start_date:
                continue

            if file_start > end_date:
                break

            async with aiofiles.open(filepath, "r", encoding="utf-8") as f:

                header = await f.readline()
                if not header:
                    continue

                columns = next(csv.reader([header]))

                try:
                    indices = {
                        col: columns.index(col)
                        for col in (
                            "symbol",
                            "exchange",
                            "segment",
                            "trade_type",
                            "quantity",
                            "price",
                            "order_execution_time"
                        )
                    }
                except ValueError:
                    continue

                async for line in f:

                    if not line.strip():
                        continue

                    try:
                        row = next(csv.reader([line]))

                        execution_time = row[indices["order_execution_time"]]

                        if not execution_time:
                            continue

                        # ISO date comparison without datetime parsing.
                        curr_date = execution_time[:10]

                        if curr_date < start_str:
                            continue

                        # Rows are sorted by execution time.
                        if curr_date > end_str:
                            break

                        dt = datetime.fromisoformat(execution_time)

                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=self.TIMEZONE)

                        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)

                        symbol = row[indices["symbol"]]
                        segment = row[indices["segment"]]
                        trade_type = row[indices["trade_type"]].upper()

                        quantity = float(row[indices["quantity"]])
                        price = float(row[indices["price"]])

                        # Group orders within the same second.
                        timestamp_second = dt.replace(microsecond=0)

                        key = (symbol, segment, trade_type, timestamp_second)

                        if key not in batches:
                            batches[key] = {
                                "quantity": 0,
                                "total_value": 0,
                            }

                        batches[key]["quantity"] += quantity
                        batches[key]["total_value"] += quantity * price

                    except (ValueError, IndexError) as ex:
                        print(f'ERROR: {filepath=} {ex}')
                        continue

        for (symbol, segment, trade_type, dt), batch in batches.items():

            quantity = batch["quantity"]
            avg_price = batch["total_value"] / quantity if quantity else 0

            text = (
                f"{trade_type} {quantity:g} {symbol} "
                f"@ ₹{avg_price:.2f} ({segment})"
            )

            if pattern and not pattern.search(text):
                continue

            results.append(
                Message(
                    _datetime=dt,
                    message=text,
                    message_type=MessageType.SENT,
                    provider=self.NAME,
                    sender=configs.USER
                )
            )

        return results

    @classmethod
    async def _get_start_end_dates_for_file(
            cls, filepath: str
    ) -> Tuple[Optional[date], Optional[date]]:

        stat = os.stat(filepath)
        mtime_ns = stat.st_mtime_ns
        size = stat.st_size

        cached = cls._FILE_DATE_RANGES.get(filepath)

        if cached and cached[:2] == (mtime_ns, size):
            return cached[2], cached[3]

        start_date = None
        end_date = None

        async with aiofiles.open(filepath, "r", encoding="utf-8") as f:

            header = await f.readline()
            if not header:
                return None, None

            columns = next(csv.reader([header]))
            try:
                date_idx = columns.index("order_execution_time")
            except ValueError:
                return None, None

            async for line in f:
                if not line.strip():
                    continue

                try:
                    row = next(csv.reader([line]))
                    execution_time = row[date_idx]

                    if not execution_time:
                        continue

                    curr_date = date.fromisoformat(execution_time[:10])

                    if start_date is None:
                        start_date = curr_date

                    end_date = curr_date

                except (ValueError, IndexError):
                    continue

        cls._FILE_DATE_RANGES[filepath] = (
            mtime_ns, size, start_date, end_date
        )

        return start_date, end_date

    async def _get_start_end_date(self):

        tasks = []

        for filename in os.listdir(self.DATA_PATH):
            filepath = os.path.join(self.DATA_PATH, filename)

            if os.path.isfile(filepath) and filename.lower().endswith(".csv"):
                tasks.append(
                    self._get_start_end_dates_for_file(filepath)
                )

        results = await asyncio.gather(*tasks)

        valid_ranges = [
            (start, end)
            for start, end in results
            if start is not None and end is not None
        ]

        if not valid_ranges:
            return None, None

        start_date = min(start for start, _ in valid_ranges)
        end_date = max(end for _, end in valid_ranges)

        return start_date, end_date
